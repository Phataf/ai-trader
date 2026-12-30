"""Dernier compte du terminal désigné : refus avant tout appel à MetaTrader 5 si ce n'est pas le compte déclaré.

Aucun terminal, aucune connexion : fichiers de réglages fabriqués dans un dossier temporaire, module simulé. Le fichier
d'un vrai terminal n'est jamais ouvert ici. Que MetaTrader 5 y écrive bien le dernier compte, et quand, reste à
constater (H-LAST-ACCOUNT-KEY, H-LAST-ACCOUNT-WRITE).
"""

from __future__ import annotations

import codecs
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final, NamedTuple

import pytest

from tests.fake_broker_support import LOGIN, SERVER, START
from tests.unit.test_mt5_d12_launch import Launch as D12Launch
from tests.unit.test_mt5_histo_launch import Launch as HistoLaunch
from tests.unit.test_mt5_observation import EXE, Bench, Machine, config_a
from tests.unit.test_mt5_observation_accounts import REPORT_A, AccountLaunch, config
from traderia.core.ports import FixedClock
from traderia.mt5 import last_account
from traderia.mt5.host import LocalMachine
from traderia.mt5.last_account import MAX_BYTES, holds_account
from traderia.mt5.observation import Observation, ObservationStoppedError

pytestmark = pytest.mark.unit

OTHER_LOGIN: Final = 987_654_321
OTHER_SERVER: Final = "Temoin-Serveur"
REFUSALS: Final = [
    pytest.param(False, "LAST_ACCOUNT_MISMATCH", id="mismatch"),
    pytest.param(None, "LAST_ACCOUNT_UNREADABLE", id="unreadable"),
]


def settings(login: object = LOGIN, server: str = SERVER, *, extra: str = "") -> str:
    """Forme supposée du fichier (H-LAST-ACCOUNT-KEY), d'autres sections et d'autres lignes autour."""
    common = ["[Common]", f"Login={login}", "ProxyEnable=0", f"Server={server}"]
    return "\r\n".join([*common, "[Experts]", "Enabled=0", "Api=1", extra]) + "\r\n"


def encoded(text: str) -> bytes:
    return codecs.BOM_UTF16_LE + text.encode("utf-16-le")


class Installed:
    """Un terminal dédié fabriqué : son exécutable n'existe pas, seul son fichier de réglages compte."""

    def __init__(self, root: Path, ref: str = "xm-demo-a") -> None:
        self.exe = str(root / ref / "terminal64.exe")
        self.file = root / ref / "Config" / "common.ini"
        self.file.parent.mkdir(parents=True)

    def write(self, raw: bytes) -> None:
        self.file.write_bytes(raw)

    def held(self, login: int = LOGIN, server: str = SERVER) -> bool | None:
        return holds_account(self.exe, login, server)


@pytest.fixture
def terminal(tmp_path: Path) -> Installed:
    return Installed(tmp_path)


# --- lecture du fichier ----------------------------------------------------------------------------------------------


def test_the_declared_account_is_recognised(terminal: Installed) -> None:
    terminal.write(encoded(settings()))
    assert terminal.held() is True


@pytest.mark.parametrize(
    ("login", "server"),
    [
        pytest.param(OTHER_LOGIN, SERVER, id="number"),
        pytest.param(LOGIN, OTHER_SERVER, id="server"),
        pytest.param(OTHER_LOGIN, OTHER_SERVER, id="both"),
        pytest.param(0, SERVER, id="zero"),
    ],
)
def test_another_number_or_server_is_another_account(terminal: Installed, login: int, server: str) -> None:
    terminal.write(encoded(settings(login, server)))
    assert terminal.held() is False


def test_the_server_is_compared_to_the_letter(terminal: Installed) -> None:
    """Comme ``check_account`` : une autre casse est un autre serveur."""
    terminal.write(encoded(settings(server=SERVER.swapcase())))
    assert terminal.held() is False


def test_keys_of_another_section_are_ignored(terminal: Installed) -> None:
    other = f"[Autre]\r\nLogin={OTHER_LOGIN}\r\nServer={OTHER_SERVER}"
    terminal.write(encoded(settings(extra=other)))
    assert terminal.held() is True


def _without(line: str) -> str:
    kept = [found for found in settings().split("\r\n") if not found.startswith(line)]
    assert len(kept) == len(settings().split("\r\n")) - 1
    return "\r\n".join(kept)


UNREADABLE: Final = [
    pytest.param(b"", id="empty"),
    pytest.param(codecs.BOM_UTF16_LE, id="mark-only"),
    pytest.param(settings().encode("utf-8"), id="utf-8"),
    pytest.param(codecs.BOM_UTF8 + settings().encode("utf-8"), id="utf-8-mark"),
    pytest.param(settings().encode("utf-16-le"), id="no-mark"),
    pytest.param(codecs.BOM_UTF16_BE + settings().encode("utf-16-be"), id="big-endian"),
    pytest.param(encoded(settings())[:-1], id="cut-inside-a-character"),
    pytest.param(encoded(settings()) + b"\x00\xd8", id="lone-surrogate"),
    pytest.param(encoded(f"[Common]\r\nLogin={LOGIN}\r\nServer={SERVER}"), id="cut-inside-the-server"),
    pytest.param(encoded(f"[Common]\r\nServer={SERVER}\r\nLogin={LOGIN}"), id="cut-inside-the-number"),
    pytest.param(encoded(_without("[Common]")), id="no-section"),
    pytest.param(encoded(_without("Login=")), id="no-number"),
    pytest.param(encoded(_without("Server=")), id="no-server"),
    pytest.param(encoded(settings(login="")), id="empty-number"),
    pytest.param(encoded(settings(server="")), id="empty-server"),
    pytest.param(encoded(settings(server="  ")), id="blank-server"),
    pytest.param(encoded(settings(login="12a")), id="number-with-a-letter"),
    pytest.param(encoded(settings(login="-5")), id="negative-number"),
    pytest.param(encoded(settings(login="\u00b2")), id="digit-of-another-kind"),
    pytest.param(encoded(settings(login="9" * 5000)), id="endless-number"),
    pytest.param(encoded(settings(extra="[Common]\r\nLogin=1")), id="section-twice"),
    pytest.param(encoded(settings().replace("ProxyEnable=0", f"Login={LOGIN}")), id="number-twice"),
    pytest.param(encoded(settings().replace("ProxyEnable=0", f"SERVER={SERVER}")), id="server-twice-another-case"),
    pytest.param(encoded(settings()) + encoded("x" * MAX_BYTES), id="too-long"),
]


@pytest.mark.parametrize("raw", UNREADABLE)
def test_a_file_that_cannot_tell_is_never_a_match_nor_another_account(terminal: Installed, raw: bytes) -> None:
    terminal.write(raw)
    assert terminal.held() is None


def test_a_missing_file_a_folder_or_a_relative_path_cannot_tell(terminal: Installed) -> None:
    assert terminal.held() is None
    terminal.file.mkdir()
    assert terminal.held() is None
    assert holds_account("terminal64.exe", LOGIN, SERVER) is None
    assert holds_account(terminal.exe.replace("xm-demo-a", "\0"), LOGIN, SERVER) is None


def test_one_file_only_is_opened_for_reading_and_left_as_it_was(
    terminal: Installed, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le fichier du compte déclaré, une fois, en lecture ; aucun dossier listé ; ni contenu ni date modifiés."""
    raw = encoded(settings())
    terminal.write(raw)
    os.utime(terminal.file, ns=(10**18, 10**18))
    opened: list[tuple[Path, str]] = []
    original = Path.open

    def noted(self: Path, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
        opened.append((self, mode))
        return original(self, mode, *args, **kwargs)

    def listed(*_args: object) -> Any:
        raise AssertionError("dossier listé")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", noted)
        patch.setattr(os, "listdir", listed)
        patch.setattr(os, "scandir", listed)
        assert terminal.held() is True
    assert opened == [(terminal.file, "rb")]
    assert terminal.file.read_bytes() == raw and terminal.file.stat().st_mtime_ns == 10**18


def test_the_module_names_no_folder_no_environment_and_no_writing() -> None:
    source = Path(last_account.__file__).read_text("utf-8")
    code = source.split('"""', 2)[2]
    for forbidden in ("Program Files", "AppData", "environ", "expanduser", "glob", "iterdir", "write", "structlog"):
        assert forbidden not in code
    assert "MetaTrader5" not in source and "traderia.vault" not in source


# --- le poste local --------------------------------------------------------------------------------------------------


def test_the_local_machine_reads_the_file_of_the_named_terminal(terminal: Installed) -> None:
    terminal.write(encoded(settings()))
    assert LocalMachine().holds_account(terminal.exe, LOGIN, SERVER) is True
    assert LocalMachine().holds_account(terminal.exe, OTHER_LOGIN, SERVER) is False


# --- l'observation : aucun appel avant ce contrôle -------------------------------------------------------------------


class Asked(Machine):
    """Le poste, dont chaque question sur le dernier compte est notée dans la séquence des appels."""

    questions: list[tuple[str, int, str]]

    def holds_account(self, terminal_path: str, login: int, server: str) -> bool | None:
        assert self.log is not None
        self.log.append("last_account")
        self.questions.append((terminal_path, login, server))
        return super().holds_account(terminal_path, login, server)


def _observed(held: bool | None, **over: Any) -> tuple[Bench, Asked]:
    bench = Bench()
    machine = Asked(log=bench.module.calls, held=held)
    machine.questions = []
    bench.machine = machine
    bench.observation = Observation(
        bench.spy, config_a(**over), bench.limiter, machine=machine, clock=FixedClock(START), history_baseline=False
    )
    return bench, machine


def test_the_account_is_asked_once_between_the_machine_and_the_attachment() -> None:
    bench, machine = _observed(held=True)
    bench.observation.open()
    bench.observation.close()
    assert bench.module.calls[:4] == ["machine", "last_account", "initialize", "machine"]
    assert bench.module.calls.count("last_account") == 1
    assert machine.questions == [(EXE, LOGIN, SERVER)]


@pytest.mark.parametrize(("held", "reason"), REFUSALS)
def test_another_or_unknown_account_stops_before_any_call(held: bool | None, reason: str) -> None:
    bench, _ = _observed(held=held)
    with pytest.raises(ObservationStoppedError) as stopped:
        bench.observation.open()
    assert (stopped.value.reasons, stopped.value.tier) == ((reason,), "poste")
    assert stopped.value.__cause__ is None and stopped.value.__context__ is None
    assert not stopped.value.initialize_failed and not bench.observation.called
    assert bench.module.calls == ["machine", "last_account"]
    with pytest.raises(ObservationStoppedError, match="ALREADY_STOPPED"):
        bench.observation.open()


def test_a_closed_terminal_is_said_before_its_file_is_read() -> None:
    bench, machine = _observed(held=None)
    machine.terminals = ()
    with pytest.raises(ObservationStoppedError) as stopped:
        bench.observation.open()
    assert stopped.value.reasons == ("TERMINAL_NOT_RUNNING",)
    assert machine.questions == []


def test_the_controls_of_the_account_after_the_attachment_remain() -> None:
    """Le fichier dit le bon compte, le terminal en tient un autre : le palier compte refuse encore."""
    bench, _ = _observed(held=True)
    bench.module.account_override.update({"login": OTHER_LOGIN})
    with pytest.raises(ObservationStoppedError) as stopped:
        bench.observation.open()
    assert stopped.value.reasons == ("ACCOUNT_LOGIN_MISMATCH",) and stopped.value.tier == "compte"


# --- tous les points d'entrée ----------------------------------------------------------------------------------------


class Place(NamedTuple):
    """Ce que demande chaque banc d'essai des lanceurs."""

    tmp_path: Path
    patch: pytest.MonkeyPatch
    capsys: pytest.CaptureFixture[str]


@pytest.fixture
def place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Place:
    return Place(tmp_path, monkeypatch, capsys)


type Prepared = tuple[Machine, Any, Callable[[], tuple[int, dict[str, Any]]]]
"""Le poste simulé, le module simulé et la lecture à lancer."""


def _a(place: Place) -> Prepared:
    launch = AccountLaunch(*place)
    return launch.bench.machine, launch.bench.module, lambda: launch.run()[:2]


def _other(ref: str) -> Callable[[Place], Prepared]:
    def prepare(place: Place) -> Prepared:
        launch = AccountLaunch(*place)
        launch.write(config(ref))
        launch.open(ref)
        return launch.bench.machine, launch.bench.module, lambda: launch.read(ref)

    return prepare


def _d12(place: Place) -> Prepared:
    launch = D12Launch(*place)
    return launch.machine, launch.module, lambda: launch.run()[:2]


def _histo(place: Place) -> Prepared:
    launch = HistoLaunch(*place)
    return launch.machine, launch.module, lambda: (1, launch.refused())  # vérifie aussi : ni fichier ni dossier


@pytest.mark.parametrize(("held", "reason"), REFUSALS)
@pytest.mark.parametrize(
    "prepare",
    [
        pytest.param(_a, id="a"),
        pytest.param(_other("xm-demo-b"), id="b"),
        pytest.param(_other("xm-demo-c"), id="c"),
        pytest.param(_d12, id="d12"),
        pytest.param(_histo, id="histo"),
    ],
)
def test_every_entry_point_refuses_before_any_call(
    place: Place, prepare: Callable[[Place], Prepared], held: bool | None, reason: str
) -> None:
    machine, module, run = prepare(place)
    machine.held = held
    code, report = run()
    assert (code, report["result"], report["palier"], report["reasons"]) == (1, "refus", "poste", [reason])
    assert report["attached"] is False and report["account_checked"] is False
    assert report.get("mt5_called", False) is False and "attach_error_code" not in report
    assert module.calls == []


def test_the_report_of_a_is_unchanged_to_the_byte_when_the_account_is_the_declared_one(place: Place) -> None:
    launch = AccountLaunch(*place)
    assert launch.bench.machine.held is True
    assert launch.ask() == (0, REPORT_A)


# --- rien de ce qui est lu ne sort -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        pytest.param(encoded(settings(OTHER_LOGIN, OTHER_SERVER)), "LAST_ACCOUNT_MISMATCH", id="mismatch"),
        pytest.param(encoded(settings(OTHER_LOGIN, OTHER_SERVER))[:-1], "LAST_ACCOUNT_UNREADABLE", id="cut"),
        pytest.param(encoded(settings(f"{OTHER_LOGIN}x", OTHER_SERVER)), "LAST_ACCOUNT_UNREADABLE", id="not-a-number"),
    ],
)
def test_no_value_of_the_file_reaches_the_report_the_logs_or_the_error(place: Place, raw: bytes, reason: str) -> None:
    """Vrai fichier fabriqué, vraie lecture : le numéro et le serveur témoins n'apparaissent nulle part."""
    terminal = Installed(place.tmp_path)
    terminal.write(raw)
    launch = AccountLaunch(*place)
    launch.write(config_a(terminal_path=terminal.exe))
    launch.bench.machine.terminals = (terminal.exe,)
    place.patch.setattr(launch.bench.machine, "holds_account", holds_account)
    code, report, output = launch.run()
    assert (code, report["reasons"]) == (1, [reason])
    text = output + repr(launch.logs)
    for value in (str(OTHER_LOGIN), OTHER_SERVER, "common.ini", str(place.tmp_path)):
        assert value not in text
    assert launch.bench.module.calls == []
