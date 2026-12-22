"""Point d'entrée ``traderia-runtime`` : une session de DEV-SIM, et rien d'autre (ADR 0044, § 3).

Les commandes passent par leur vraie interface ; la base est en mémoire (``tests.simulated_service_support``), et le
temps avance à chaque attente de la boucle.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import click
import pytest
import typer
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from typer.testing import CliRunner, Result

from tests import simulated_service_support
from tests.command_journal_support import JournalBase
from tests.dispatch_support import entry
from tests.factories import NOW
from tests.simulated_service_support import PASS, ROOT, Bench
from tests.simulation_support import SESSION
from traderia.config.simulation_market import SimulationMarket
from traderia.config.simulation_service import declared_sessions
from traderia.control.exit_book import ExitStoreError
from traderia.control.simulation import SimulationScopeError
from traderia.control.stop_request import StopRequest
from traderia.control_service.simulated_session import EndKind
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import Clock, FixedClock
from traderia.mt5.simulation_gate import GUARDIAN_NOT_ASKED
from traderia.runtime import entry_point
from traderia.runtime.entry_point import load_settings, normal_stop, opened_service, runtime_app
from traderia.runtime.simulated_service import RunningSession, SimulatedService, SimulatedSettings, SimulatedWorld
from traderia.storage.db.budget import LeaseError
from traderia.storage.db.command_journal import CommandJournalError, CommandJournalIntegrityError, PgCommandStates
from traderia.storage.db.service_states import BeatStatus
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.simulation import DEV_SIM, SimulationDatabaseRefusedError
from traderia.storage.simulated_quotes import QuoteSourceError

pytestmark = pytest.mark.unit

COMMANDS = ("start", "stop", "constate")
FILE = f"config/ops/sessions/{SESSION}.yaml"
SECOND = "sim-s02"


def invoke(command: str, file: str = FILE, answer: str | None = None) -> Result:
    """``answer`` : ce que la personne tape si la commande demande une confirmation ; sinon, le nom demandé."""
    typed = f"{Path(file).stem}\n" if answer is None else answer
    return CliRunner().invoke(runtime_app, [command, "--session", file], input=typed)


# --- ce que l'interface permet ----------------------------------------------------------------------------------------


def test_each_command_takes_the_session_file_and_nothing_else() -> None:
    """Aucune option ne nomme une base, un courtier ou un type de compte."""
    group = cast(click.Group, typer.main.get_command(runtime_app))
    assert set(group.commands) == set(COMMANDS)
    assert [option.name for option in group.params] == []
    for command in group.commands.values():
        (option,) = command.params
        assert (option.name, option.opts, option.required) == ("session", ["--session"], True)


@pytest.fixture
def openings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """Un dépôt vide, où toute ouverture de la base se note puis s'arrête."""
    (tmp_path / "config/ops/sessions").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(entry_point, "configure_logging", lambda **_: None)
    seen: list[str] = []

    def opened(clock: Clock) -> object:
        del clock
        seen.append("ouverte")
        raise SimulationDatabaseRefusedError(("arrêt de l'essai",))

    monkeypatch.setattr(entry_point, "opened_service", opened)
    return seen


def session_file(name: str, folder: str = "config/ops/sessions", *, says: str | None = None) -> str:
    path = Path(folder) / f"{name}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"account_ref: {says or name}\n", encoding="utf-8")
    return path.as_posix()


@pytest.mark.parametrize("command", COMMANDS)
def test_a_declared_session_reaches_the_base(openings: list[str], command: str) -> None:
    result = invoke(command, session_file(SECOND))
    assert (result.exit_code, openings) == (1, ["ouverte"])


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize(
    "write",
    [
        pytest.param(lambda: session_file("sim-s00"), id="rank-zero"),
        pytest.param(lambda: session_file("sim-s100"), id="rank-too-high"),
        pytest.param(lambda: session_file("sim-fake"), id="producer-account"),
        pytest.param(lambda: session_file("xm-demo-a"), id="xm-account"),
        pytest.param(lambda: session_file("sim-s02", says="sim-s03"), id="another-name"),
        pytest.param(lambda: session_file("sim-s02", "ailleurs"), id="another-folder"),
        pytest.param(lambda: "config/ops/sessions/sim-s04.yaml", id="missing"),
    ],
)
def test_any_other_file_opens_nothing(openings: list[str], command: str, write: Callable[[], str]) -> None:
    result = invoke(command, write())
    assert (result.exit_code, openings) == (1, [])
    assert result.stderr.startswith("Refus : ")


def test_a_session_file_cannot_carry_another_setting(openings: list[str]) -> None:
    file = session_file(SECOND)
    with Path(file).open("a", encoding="utf-8") as stream:
        stream.write("database: traderia\n")
    assert (invoke("start", file).exit_code, openings) == (1, [])


# --- base et marché ---------------------------------------------------------------------------------------------------


class FakeEngine:
    def __init__(self, role: str, log: list[str]) -> None:
        self.role, self.log = role, log

    def dispose(self) -> None:
        self.log.append(f"dispose {self.role}")


@pytest.fixture
def repository(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)


def test_the_shipped_files_name_the_simulation_base_only(repository: None) -> None:
    settings, database = load_settings()
    assert (database.host, database.port, database.database) == (DEV_SIM.host, DEV_SIM.port, DEV_SIM.database)
    assert settings.directory == Path("state/simulation")
    assert settings.calendar_path == Path("state/simulation/calendar.yaml")
    assert settings.market.account_ref == "sim-fake"
    assert settings.sessions == declared_sessions() != ()


@pytest.mark.parametrize("failing", [None, "tia_exec"])
def test_both_roles_are_opened_and_always_given_back(repository: None, failing: str | None) -> None:
    log: list[str] = []

    def open_engine(settings: DatabaseSettings, role: str) -> Engine:
        assert settings.database == DEV_SIM.database
        if role == failing:
            raise SimulationDatabaseRefusedError(("rôle refusé",))
        log.append(f"open {role}")
        return cast(Engine, FakeEngine(role, log))

    def no_market(market: SimulationMarket, clock: Clock) -> SimulatedWorld:
        raise AssertionError("le marché ne s'ouvre qu'au démarrage d'une session")

    def use() -> None:
        with opened_service(FixedClock(NOW), open_engine=open_engine, open_market=no_market) as (service, _):
            assert isinstance(service, SimulatedService)
            log.append("used")

    if failing is None:
        use()
        assert log == ["open tia_control", "open tia_exec", "used", "dispose tia_exec", "dispose tia_control"]
    else:
        with pytest.raises(SimulationDatabaseRefusedError):
            use()
        assert log == ["open tia_control", "dispose tia_control"]


def test_an_unreachable_base_is_a_refusal_without_its_address(
    monkeypatch: pytest.MonkeyPatch, repository: None
) -> None:
    @contextmanager
    def lost(clock: Clock) -> Iterator[Any]:
        raise OperationalError("SELECT 1", {}, Exception("connexion refusée à 127.0.0.1"))
        yield

    monkeypatch.setattr(entry_point, "configure_logging", lambda **_: None)
    monkeypatch.setattr(entry_point, "opened_service", lost)
    result = invoke("constate")
    assert result.exit_code == 1
    assert result.stderr.startswith("Refus : base de simulation indisponible (OperationalError)")
    assert "127.0.0.1" not in result.output


# --- une session, par ses commandes -----------------------------------------------------------------------------------


class Desk:
    """Le banc en mémoire derrière les commandes. ``at`` : ce qui arrive pendant l'attente numéro ``n``."""

    def __init__(self, bench: Bench) -> None:
        self.bench = bench
        self.waits = 0
        self.on_exit: Exception | None = None  # la base se perd en rendant les deux rôles
        self.at: dict[int, Callable[[], object]] = {}

    @contextmanager
    def opened(self, clock: Clock) -> Iterator[tuple[SimulatedService, SimulatedSettings]]:
        del clock
        yield self.bench.service(), self.bench.settings
        if self.on_exit is not None:
            raise self.on_exit

    def sleep(self, seconds: float) -> None:
        assert seconds == self.bench.settings.loop.pass_delay_seconds
        self.waits += 1
        assert self.waits < 1000, "la session ne finit pas"
        self.bench.clock.advance(PASS)
        self.at.get(self.waits, lambda: None)()


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, repository: None) -> Desk:
    made = Desk(Bench(monkeypatch, tmp_path))
    monkeypatch.setattr(entry_point, "configure_logging", lambda **_: None)
    monkeypatch.setattr(entry_point, "opened_service", made.opened)
    monkeypatch.setattr(entry_point, "time", SimpleNamespace(sleep=made.sleep))
    return made


def said(result: Result) -> list[str]:
    """Ce que dit la commande, sans les journaux techniques."""
    return [line for line in result.stdout.splitlines() if line.startswith(("Arrêt normal", "Session "))]


def free(desk: Desk) -> bool:
    return desk.bench.base.locked_by is None and desk.bench.base.leases == set()


def test_a_session_started_and_stopped_by_its_commands_ends_with_code_zero(desk: Desk) -> None:
    desk.bench.sign(SESSION)
    asked: list[Result] = []
    desk.at = {2: lambda: desk.bench.publish(SESSION), 6: lambda: asked.append(invoke("stop"))}
    result = invoke("start")
    assert result.exit_code == 0, result.output
    (stop,) = asked
    assert stop.exit_code == 0 and "sous 300 secondes" in stop.stdout
    first, second, last = said(result)
    assert first == normal_stop(Path(FILE))
    assert f"traderia-runtime stop --session {FILE}" in first and "Jamais Ctrl+C" in first
    folder = f"Dossier de l'arrêt d'urgence et des demandes d'arrêt : {desk.bench.directory.resolve()}\n"
    assert folder in result.stdout and folder in stop.stdout  # deux fenêtres, une seule copie du dépôt
    assert second == f"Session {SESSION} commencée. {GUARDIAN_NOT_ASKED}."
    assert last == f"Session {SESSION} : session finie. Reste : positions 0, ordres 0, issues inconnues 0."
    assert free(desk)


@pytest.mark.parametrize("answer", ["", "\n", "oui\n", "y\n", f"{SECOND}\n", "SIM-S01\n"])
def test_a_stop_that_is_not_confirmed_writes_nothing(desk: Desk, answer: str) -> None:
    desk.bench.sign(SESSION)
    asked: list[Result] = []
    desk.at = {2: lambda: asked.append(invoke("stop", answer=answer)), 6: lambda: asked.append(invoke("stop"))}
    seen: list[bool] = []
    desk.at[4] = lambda: seen.append(StopRequest(desk.bench.directory, SESSION).asked())
    assert invoke("start").exit_code == 0
    refused, confirmed = asked
    assert refused.exit_code == 1
    assert "Refus : arrêt non confirmé : aucune demande n'est écrite" in refused.output
    assert "Arrêt demandé" not in refused.output
    assert seen == [False]  # la session continue
    assert confirmed.exit_code == 0
    assert "définitif" in confirmed.output and f"tapez {SESSION}" in confirmed.output


def test_a_session_that_cannot_close_ends_with_code_two(desk: Desk) -> None:
    desk.bench.sign(SESSION)

    def close_market() -> None:
        desk.bench.market.is_closed = True
        assert invoke("stop").exit_code == 0

    desk.at = {2: lambda: desk.bench.publish(SESSION), 6: close_market}
    result = invoke("start")
    assert result.exit_code == 2
    (_, _, last) = said(result)
    assert "fin non constatée" in last and "positions 1" in last
    assert free(desk)
    assert invoke("constate").exit_code == 1  # sa fin est déjà écrite


def test_ctrl_c_is_a_cut_that_must_be_constated(desk: Desk) -> None:
    desk.bench.sign(SESSION)

    def interrupt() -> None:
        raise KeyboardInterrupt

    desk.at = {3: interrupt}
    cut = invoke("start")
    assert cut.exit_code == 2 and "coupée" in cut.stderr
    assert free(desk)
    assert desk.bench.sessions()[0].end is None

    constated = invoke("constate")
    assert constated.exit_code == 0 and SESSION in constated.stdout
    (session,) = desk.bench.sessions()
    assert session.end is not None and session.end.kind is EndKind.NOT_CONSTATED
    again = invoke("start")
    assert again.exit_code == 1 and again.stderr.startswith("Refus : ")


def test_a_lost_lock_is_said_and_ends_with_code_two(desk: Desk) -> None:
    desk.bench.sign(SESSION)

    def steal() -> None:
        desk.bench.base.locked_by = object()

    desk.at = {3: steal}
    result = invoke("start")
    assert result.exit_code == 2 and "verrou perdu" in result.stderr
    assert desk.bench.sessions()[0].end is None
    assert BeatStatus.STOPPED not in desk.bench.base.beats and desk.bench.base.leases == set()


def test_a_refused_start_says_every_reason_and_starts_nothing(desk: Desk) -> None:
    result = invoke("start")
    assert (result.exit_code, result.stdout) == (1, "")
    assert "mandat" in result.stderr
    assert desk.bench.sessions() == () and free(desk)


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("error_type", [CommandJournalError, ExitStoreError])
def test_a_base_lost_before_anything_never_shows_its_address(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, command: str, error_type: type[Exception]
) -> None:
    """L'erreur enveloppe celle du pilote, dont le texte cite l'adresse : une trace la montrerait."""

    def lost() -> object:
        raise error_type("lecture impossible") from base_lost()

    monkeypatch.setattr(desk.bench.audit, "events", lost)
    result = invoke(command)
    assert type(result.exception) is SystemExit and result.exit_code == 1
    assert result.stderr.startswith(f"Refus : base de simulation indisponible ({error_type.__name__}). ")
    assert "127.0.0.1" not in result.output
    assert free(desk)


def test_a_journal_without_the_base_behind_it_is_a_refusal_too(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desk.bench.audit, "events", raising(CommandJournalError("suite de la commande abîmée")))
    result = invoke("constate")
    assert result.exit_code == 1
    assert result.stderr.startswith("Refus : base de simulation indisponible (CommandJournalError). ")


DAMAGED = "journal des commandes abîmé : 1 suite(s)"


def damaged_journal() -> CommandJournalIntegrityError:
    """L'erreur du vrai lecteur sur une suite abîmée. Son texte compte les suites et ne cite rien d'une ligne."""
    command = entry()
    base = JournalBase({command.command_id: CommandStatus.SENDING})
    base.commands, base.damaged = {command.command_id: command}, {command.command_id}
    with pytest.raises(CommandJournalIntegrityError) as found:
        PgCommandStates(base.engine).commands(command.account_ref)
    assert str(found.value) == DAMAGED
    return found.value


@pytest.mark.parametrize("command", COMMANDS)
def test_a_damaged_journal_is_its_own_refusal(desk: Desk, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    """Relancer la base n'y changerait rien : le message ne la met pas en cause."""

    def broken() -> object:
        raise damaged_journal() from base_lost()

    monkeypatch.setattr(desk.bench.audit, "events", broken)
    result = invoke(command)
    assert type(result.exception) is SystemExit and result.exit_code == 1
    assert result.stderr == f"Refus : {DAMAGED}\n"
    assert "127.0.0.1" not in result.output
    assert free(desk)


def test_a_refused_scope_is_a_refusal_with_its_reasons(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.bench.sign(SESSION)
    monkeypatch.setattr(
        simulated_service_support, "memory_scope", raising(SimulationScopeError("cible autre que DEV-SIM"))
    )
    result = invoke("start")
    assert result.exit_code == 1
    assert result.stderr.startswith("Refus : portée de simulation refusée : cible autre que DEV-SIM")
    assert desk.bench.sessions() == () and free(desk)


def test_there_is_nothing_to_stop_without_a_session(desk: Desk) -> None:
    result = invoke("stop")
    assert result.exit_code == 1 and "aucune session en cours" in result.stderr
    assert not (desk.bench.directory / f"{SESSION}.stop").exists()


def test_a_session_lasts_until_its_stop_is_asked(desk: Desk) -> None:
    desk.bench.sign(SESSION)
    began = desk.bench.clock.now()
    desk.at = {200: lambda: invoke("stop")}
    assert invoke("start").exit_code == 0
    assert desk.bench.clock.now() - began >= timedelta(seconds=200 * PASS)


# --- une erreur après le début : jamais un refus ----------------------------------------------------------------------

ADDRESS = "postgresql://tia_control@127.0.0.1:5436/traderia_sim"


def base_lost() -> OperationalError:
    return OperationalError("SELECT 1", {}, Exception(f"connection failed: {ADDRESS}"))


def raising(error: BaseException) -> Callable[..., object]:
    def fail(*_: object, **__: object) -> object:
        raise error

    return fail


def says_cut(result: Result) -> bool:
    """Coupée, à constater par une commande nommée, puis un nouveau mandat ; jamais un refus, jamais une adresse."""
    assert result.exit_code == 2, result.output
    assert "Refus" not in result.output
    for secret in ("127.0.0.1", "5436", "postgresql", "tia_control"):
        assert secret not in result.output
    wanted = ("coupée", f"traderia-runtime constate --session {FILE}", "nouveau mandat")
    return all(words in result.stderr for words in wanted)


@pytest.mark.parametrize(
    ("error", "named"),
    [
        pytest.param(base_lost(), "OperationalError", id="base"),
        pytest.param(LeaseError("bail du terminal perdu"), "bail du terminal perdu", id="lease"),
        pytest.param(QuoteSourceError("trou dans le jeu"), "trou dans le jeu", id="quotes"),
        pytest.param(ValueError(ADDRESS), "ValueError", id="unexpected"),
        pytest.param(OSError(5, "disque", ADDRESS), "OSError", id="disk"),
        pytest.param(KeyboardInterrupt(), "Ctrl+C", id="ctrl-c"),
    ],
)
def test_an_error_after_the_start_is_a_cut_not_a_refusal(desk: Desk, error: BaseException, named: str) -> None:
    desk.bench.sign(SESSION)
    desk.at = {3: raising(error)}
    result = invoke("start")
    assert says_cut(result) and named in result.stderr
    assert free(desk) and desk.bench.sessions()[0].end is None
    assert invoke("constate").exit_code == 0


def test_a_journal_damaged_after_the_start_is_a_cut_that_names_it(desk: Desk) -> None:
    desk.bench.sign(SESSION)
    desk.at = {3: raising(damaged_journal())}
    result = invoke("start")
    assert says_cut(result) and f"Erreur : {DAMAGED}." in result.stderr
    assert "indisponible" not in result.output


def test_a_failed_closing_does_not_hide_the_first_error(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    desk.bench.sign(SESSION)
    desk.at = {3: raising(QuoteSourceError("trou dans le jeu"))}
    monkeypatch.setattr(RunningSession, "close", raising(base_lost()))
    result = invoke("start")
    assert says_cut(result) and "trou dans le jeu" in result.stderr


@pytest.mark.parametrize("where", ["close", "exit"])
def test_an_error_after_a_written_end_asks_for_nothing(desk: Desk, monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    """La fin est au journal : annoncer une coupure à constater serait faux."""
    desk.bench.sign(SESSION)
    desk.at = {3: lambda: invoke_stop(desk, where)}
    if where == "close":
        monkeypatch.setattr(RunningSession, "close", raising(base_lost()))
    result = invoke("start")
    assert result.exit_code == 2 and "Refus" not in result.output and "127.0.0.1" not in result.output
    assert "session finie" in said(result)[-1]
    assert "déjà écrite" in result.stderr and "constate" not in result.stderr
    (session,) = desk.bench.sessions()
    assert session.end is not None and session.end.kind is EndKind.ORDINARY


def invoke_stop(desk: Desk, where: str) -> None:
    assert invoke("stop").exit_code == 0
    if where == "exit":
        desk.on_exit = base_lost()


def test_an_error_while_the_roles_are_given_back_after_a_cut_is_still_a_cut(desk: Desk) -> None:
    desk.bench.sign(SESSION)
    desk.on_exit = base_lost()

    def steal() -> None:
        desk.bench.base.locked_by = object()

    desk.at = {3: steal}
    assert says_cut(invoke("start"))


# --- l'arrêt est-il enregistré ? --------------------------------------------------------------------------------------


def stop_file(desk: Desk) -> Path:
    return desk.bench.directory / f"{SESSION}.stop"


def test_a_stop_written_before_an_error_is_said_written(desk: Desk) -> None:
    desk.bench.sign(SESSION)
    running = desk.bench.service().start(SESSION)
    desk.on_exit = base_lost()
    result = invoke("stop")
    assert stop_file(desk).exists()
    assert result.exit_code == 2 and "Refus" not in result.output and "127.0.0.1" not in result.output
    assert "Arrêt demandé" in result.output and "enregistrée" in result.output
    running.close()


@pytest.mark.parametrize("failure", ["base", "file"])
def test_a_stop_that_was_not_written_is_said_not_written(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    desk.bench.sign(SESSION)
    running = desk.bench.service().start(SESSION)
    if failure == "base":
        monkeypatch.setattr(desk.bench.audit, "events", raising(base_lost()))
    else:
        monkeypatch.setattr(StopRequest, "ask", raising(PermissionError(13, "refusé", "chemin/prive")))
    result = invoke("stop")
    assert not stop_file(desk).exists()
    assert result.exit_code == 1 and result.stderr.startswith("Refus : ")
    assert "Aucun arrêt n'est enregistré" in result.stderr
    assert "127.0.0.1" not in result.output and "chemin/prive" not in result.output
    running.close()


def test_an_interrupted_constat_says_how_to_know(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(desk.bench.audit, "events", raising(base_lost()))
    result = invoke("constate")
    assert result.exit_code == 1 and "Relancez" in result.stderr
