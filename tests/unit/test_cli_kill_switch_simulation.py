"""``traderia kill-switch --simulation`` : son propre journal, ses propres verrous, et rien de commun avec le poste."""

from __future__ import annotations

import base64
from datetime import timedelta
from itertools import product
from pathlib import Path

import pytest
import typer
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from typer.testing import CliRunner

from tests.factories import NOW
from traderia.cli import app as cli
from traderia.cli import kill_switch as command
from traderia.core.contracts import RearmDocument
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.ports import FixedClock
from traderia.core.signing import seal
from traderia.mt5.simulation_stop import SIMULATION_STATE, simulation_kill_switch, simulation_stops

pytestmark = pytest.mark.unit

FIRST, SECOND = "sim-s01", "sim-s02"
OWNER = Ed25519PrivateKey.generate()
SIMULATION, COMPUTER = "[SIMULATION] ", "[ce poste, comptes de démo XM] "
ALL_COMMANDS = ("init", "engage", "status", "sync", "draft", "rearm")
runner = CliRunner()


def contents(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


class Desk:
    """Un poste avec ses deux arrêts d'urgence : celui des comptes de démo et celui de la simulation."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.clock = FixedClock(NOW)
        self.state = root / SIMULATION_STATE
        self.sessions = root / "config/ops/sessions"
        self.sessions.mkdir(parents=True)
        for ref in (FIRST, SECOND):
            (self.sessions / f"{ref}.yaml").write_text(f"account_ref: {ref}\n", encoding="utf-8")
        self.keys = root / "config/keys"
        self.keys.mkdir(parents=True)
        public = OWNER.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        (self.keys / "owner-2026.pub").write_text(base64.b64encode(public).decode("ascii"), encoding="ascii")
        self.common = root / "common"
        self.common.mkdir()
        self.accounts = root / "config/demo/accounts.yaml"
        self.accounts.parent.mkdir(parents=True)
        entry = {
            "account_ref": "xm-demo-a",
            "mode": "DEMO",
            "approach": "DETERMINISTIC",
            "login": 51234567,
            "server": "Fictif-Demo",
            "terminal_path": "C:\\t\\terminal64.exe",
            "account_type": "STANDARD",
            "expected_currency": "USD",
            "expected_leverage": 1000,
            "secret_ref": "xm-demo-a.password",
        }
        self.accounts.write_text(yaml.safe_dump({"accounts": [entry]}), encoding="utf-8")

    def run(self, name: str, *args: str | Path) -> tuple[int, str]:
        result = runner.invoke(cli.app, ["kill-switch", name, *(str(a) for a in args)])
        return result.exit_code, result.output

    def simulated(self, name: str, *args: str | Path) -> tuple[int, str]:
        return self.run(name, "--simulation", *args)

    def level(self, account_ref: str) -> KillSwitchLevel | None:
        state = simulation_kill_switch(self.state, (FIRST, SECOND), {}, self.clock).state(account_ref)
        return None if state is None else state.level


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    monkeypatch.chdir(tmp_path)
    desk = Desk(tmp_path)
    monkeypatch.setattr(command, "_clock", lambda: desk.clock)
    return desk


def test_a_stop_names_every_declared_session_and_a_signed_document_lifts_it(desk: Desk) -> None:
    assert desk.simulated("init")[0] == 0
    code, out = desk.simulated("engage", "--level", "pause", "--reason", "motif")
    assert code == 0, out
    assert (desk.level(FIRST), desk.level(SECOND)) == (KillSwitchLevel.PAUSE_ENTRIES,) * 2
    recorded = simulation_stops(desk.state)
    assert recorded is not None
    (stop,) = recorded
    assert (stop.command.account_refs, stop.command.reason, stop.lifted) == ((FIRST, SECOND), "motif", frozenset())

    assert desk.simulated("draft", "--out-dir", desk.root / "drafts")[0] == 0
    (draft,) = (desk.root / "drafts").iterdir()
    document = RearmDocument.model_validate(yaml.safe_load(draft.read_text(encoding="utf-8")))
    desk.clock.advance(1)
    envelope = desk.root / "signed.json"
    envelope.write_text(seal(document, OWNER, "owner-2026", desk.clock.now()).model_dump_json(), encoding="utf-8")
    code, out = desk.simulated("rearm", "--in", envelope)
    assert code == 0, out
    assert (desk.level(FIRST), desk.level(SECOND)) == (KillSwitchLevel.NONE,) * 2


def test_one_session_can_be_stopped_alone(desk: Desk) -> None:
    desk.simulated("init")
    assert desk.simulated("engage", "--level", "pause", "--account", SECOND)[0] == 0
    assert (desk.level(FIRST), desk.level(SECOND)) == (KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ENTRIES)
    code, out = desk.simulated("engage", "--level", "pause", "--account", "xm-demo-a")
    assert (code, "xm-demo-a" in out) == (1, True)


def test_each_stop_leaves_the_files_of_the_other_untouched(desk: Desk) -> None:
    computer = ("--common", desk.common, "--accounts", desk.accounts)
    assert desk.run("init")[0] == 0
    assert desk.simulated("init")[0] == 0
    own = {"journal": contents(desk.root / "state"), "locks": contents(desk.common)}
    simulated_files = {name: data for name, data in own["journal"].items() if name.startswith("simulation")}
    computer_files = {name: data for name, data in own["journal"].items() if not name.startswith("simulation")}
    assert simulated_files and computer_files

    assert desk.simulated("engage", "--level", "close-all")[0] == 0
    now = contents(desk.root / "state")
    assert {name: data for name, data in now.items() if not name.startswith("simulation")} == computer_files
    assert contents(desk.common) == own["locks"]

    after_simulation = contents(desk.state)
    assert after_simulation != {Path(name).name: data for name, data in simulated_files.items()}
    assert desk.run("engage", "--level", "pause", *computer)[0] == 0
    assert contents(desk.state) == after_simulation
    assert contents(desk.common) != own["locks"]


@pytest.mark.parametrize("name", ALL_COMMANDS)
def test_every_line_says_which_stop_is_acted_on(desk: Desk, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """Lignes écrites par la commande ; le journal technique, lui, ne passe pas par elle."""
    written: list[str] = []
    monkeypatch.setattr(typer, "echo", lambda message, err=False: written.extend(message.splitlines()))
    envelope = desk.root / "none.json"
    envelope.write_text("{}", encoding="utf-8")
    extra: dict[str, tuple[str | Path, ...]] = {
        "engage": ("--level", "close-all"),
        "draft": ("--out-dir", desk.root / "drafts"),
        "rearm": ("--in", envelope),
    }
    computer = () if name == "init" else ("--common", desk.common, "--accounts", desk.accounts)
    for prepared in (False, True):  # avant puis après l'initialisation : refus et succès
        if prepared:
            desk.run("init")
            desk.simulated("init")
            written.clear()
        for run, prefix, where in ((desk.simulated, SIMULATION, ()), (desk.run, COMPUTER, computer)):
            run(name, *where, *extra.get(name, ()))
            assert written and all(line.startswith(prefix) for line in written), written
            written.clear()


@pytest.mark.parametrize("name", ALL_COMMANDS)
def test_the_simulation_says_its_folder_in_full_even_for_a_refusal(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """Lancée depuis une autre copie du dépôt, la commande viserait d'autres fichiers : le chemin entier le montre."""
    extra: dict[str, tuple[str | Path, ...]] = {
        "engage": ("--level", "pause"),
        "draft": ("--out-dir", desk.root / "drafts"),
        "rearm": ("--in", desk.root / "none.json"),
    }
    copy = desk.root / "another copy"
    copy.mkdir()
    for root in (desk.root, copy):
        monkeypatch.chdir(root)
        _, out = desk.simulated(name, *extra.get(name, ()))
        assert f"{SIMULATION}Dossier : {root / SIMULATION_STATE}\n" in out
    computer = () if name == "init" else ("--common", desk.common, "--accounts", desk.accounts)
    assert "Dossier" not in desk.run(name, *computer, *extra.get(name, ()))[1]


def test_a_lock_without_its_stop_in_the_journal_is_adopted_by_sync_then_lifted_by_a_signed_document(
    desk: Desk,
) -> None:
    """Journal perdu puis refait, verrou resté : la marche du runbook, d'un bout à l'autre."""
    desk.simulated("init")
    desk.simulated("engage", "--level", "pause", "--account", FIRST)
    for path in list(desk.state.glob("kill_switch.jsonl*")):
        path.rename(path.with_name(f"perdu-{path.name}"))
    desk.simulated("init")
    drafts = desk.root / "drafts"
    assert "PAUSE_ENTRIES" in desk.simulated("status")[1]
    assert "0 brouillon(s)" in desk.simulated("draft", "--out-dir", drafts)[1]  # rien à lever, selon le journal seul

    desk.clock.advance(1)
    assert desk.simulated("sync")[0] == 0
    assert "1 brouillon(s)" in desk.simulated("draft", "--out-dir", drafts)[1]
    (draft,) = drafts.iterdir()
    document = RearmDocument.model_validate(yaml.safe_load(draft.read_text(encoding="utf-8")))
    desk.clock.advance(1)
    envelope = desk.root / "signed.json"
    envelope.write_text(seal(document, OWNER, "owner-2026", desk.clock.now()).model_dump_json(), encoding="utf-8")
    assert desk.simulated("rearm", "--in", envelope)[0] == 0
    assert desk.level(FIRST) is KillSwitchLevel.NONE
    recorded = simulation_stops(desk.state)
    assert recorded is not None
    assert [(stop.command.issued_at, stop.lifted) for stop in recorded] == [
        (NOW + timedelta(seconds=1), frozenset({FIRST}))  # daté de la reprise : le mandat suivant se signe après elle
    ]


@pytest.mark.parametrize(
    ("name", "option"),
    [("init", "--journal"), *product(ALL_COMMANDS[1:], ("--common", "--accounts", "--journal"))],
)
def test_the_simulation_refuses_every_option_of_the_computer(desk: Desk, name: str, option: str) -> None:
    extra: dict[str, tuple[str | Path, ...]] = {
        "engage": ("--level", "pause"),
        "draft": ("--out-dir", desk.root / "drafts"),
        "rearm": ("--in", desk.root / "none.json"),
    }
    before = contents(desk.root)
    code, out = desk.simulated(name, option, desk.root / "other", *extra.get(name, ()))
    assert (code, option in out, "ne se combine pas" in out) == (1, True, True)
    assert contents(desk.root) == before


def test_the_computer_still_needs_its_folder(desk: Desk) -> None:
    desk.run("init")
    before = contents(desk.root)
    code, _ = desk.run("engage", "--level", "pause", "--accounts", desk.accounts)
    assert code == 2
    assert contents(desk.root) == before


def test_no_declared_session_is_refused(desk: Desk) -> None:
    desk.simulated("init")
    for path in desk.sessions.iterdir():
        path.rename(path.with_suffix(".txt"))
    code, out = desk.simulated("engage", "--level", "pause")
    assert (code, "aucune session déclarée" in out) == (1, True)


def test_a_damaged_session_file_does_not_prevent_a_stop(desk: Desk) -> None:
    desk.simulated("init")
    (desk.sessions / f"{SECOND}.yaml").write_text("illisible: [", encoding="utf-8")
    (desk.sessions / "note.yaml").write_text("", encoding="utf-8")
    assert desk.simulated("engage", "--level", "pause")[0] == 0
    assert desk.level(FIRST) is KillSwitchLevel.PAUSE_ENTRIES


def test_close_all_says_that_it_closes_nothing(desk: Desk) -> None:
    desk.simulated("init")
    assert "ne ferme aucune position" in desk.simulated("engage", "--level", "close-all")[1]
    assert "ne ferme aucune position" not in desk.simulated("engage", "--level", "pause")[1]


def test_nothing_is_created_without_an_explicit_init(desk: Desk) -> None:
    for name, extra in (("engage", ("--level", "pause")), ("status", ()), ("sync", ())):
        assert desk.simulated(name, *extra)[0] == 1
    assert not desk.state.exists()
    assert desk.simulated("init")[0] == 0
    code, out = desk.simulated("init")
    assert (code, "déjà" in out) == (1, True)


def test_the_stop_survives_a_later_reading(desk: Desk) -> None:
    desk.simulated("init")
    desk.simulated("engage", "--level", "pause")
    desk.clock.advance(timedelta(days=2).total_seconds())
    code, out = desk.simulated("status")
    assert code == 0
    assert out.count("PAUSE_ENTRIES") == 4  # deux sessions : le niveau, puis l'arrêt à lever
