"""Le programme de démarrage du service XM : ses étapes, ses refus, ce qu'il rend et ce qu'il dit (ADR 0058, § 7, 10).

L'ordre se lit dans le vrai programme, jamais dans une liste donnée par l'essai.

Vrais : le programme, la portée, la connexion, l'assemblage, le service, l'arrêt d'urgence, le signe de vie, la voie
d'alerte et le courtier factice. **Fictifs : la base et les deux verrous du poste.** Résultat ``SIMULATED``.
"""

from __future__ import annotations

import ast
import types
import typing
from collections.abc import Callable, Mapping, Sequence
from dataclasses import MISSING, dataclass, field, fields, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Final, NoReturn, cast

import pytest
from structlog.testing import capture_logs

from tests.control_path_support import MAGIC, RING
from tests.simulation_support import SESSION, session_account
from tests.unit.test_xm_assembly import Service, SessionJournal, SessionLease, SessionWorld, unforeseen
from tests.unit.test_xm_connection import ACCOUNT, POLICY, NoJitter
from traderia.config.accounts import SimulatedAccountConfig
from traderia.control import exit_issuance
from traderia.control.keys import HmacKeyRing
from traderia.control.kill_switch import KillSwitch
from traderia.control.xm_development import XmDevelopmentError
from traderia.control_service.xm_declaration import DeclarationRefusedError, DeclaredHour, XmDeclaration
from traderia.control_service.xm_loop import Ended, EndKind
from traderia.control_service.xm_start import StartStep, Taking, take_in_order
from traderia.control_service.xm_start_refusal import KNOWN_OPEN, LOOK, refusal_words
from traderia.core.ports import BrokerRequest, BrokerTradeResult, Clock, SecretValue
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.account_reads import AccountReads
from traderia.mt5.errors import AccountVerificationError, AttestationError
from traderia.mt5.exit_reads import NothingCounted
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.guardian_bridge import GuardianFiles, HeartbeatWriter
from traderia.mt5.read_lock import READ_LOCK_HELD, ReadLockRefusedError
from traderia.mt5.session import ReconnectPendingError
from traderia.mt5.timestamps import LiveTickEvidence, TimestampConvention, TimestampNormalizer, measure_offset
from traderia.runtime import xm_service, xm_start_program
from traderia.runtime.xm_assembly import Awaited, ControlSide, ExecutionSide, World, XmRules
from traderia.runtime.xm_checks import EntryCheck
from traderia.runtime.xm_scope import CONTROL_ROLE, EXECUTION_ROLE
from traderia.runtime.xm_service import Pacing, XmService
from traderia.runtime.xm_start_program import StartParts, start_xm
from traderia.runtime.xm_stores import LeasedSide
from traderia.storage.db.budget import LeaseError
from traderia.storage.db.disposable import DisposableFacts
from traderia.storage.db.simulation import SimulationDatabaseRefusedError

pytestmark = pytest.mark.unit

SOURCE: Final = Path(__file__).resolve().parents[2] / "src" / "traderia"
AHEAD: Final = 3 * 3600  # le serveur factice, à trois heures de l'UTC (ADR 0058, § 6)
OTHER: Final = "sim-s02"
MANY_PASSES: Final = 200

BASES: Final = ["base du contrôle lue", "base de l'exécution lue"]
CHECKED: Final = ["contrôle vérifié", "exécution vérifiée", "limites du connecteur vérifiées"]
LEASED: Final = ["compte reconnu", "bail pris"]
EVERYTHING: Final = [*BASES, "lectures prises", *CHECKED, "terminal pris", *LEASED, "terminal connecté"]
GIVEN_BACK: Final = ["terminal déconnecté", "bail rendu", "lectures rendues", "terminal rendu"]


class ClosedError(RuntimeError):
    """Le terminal est fermé, ou accompagné."""


class UnknownAccountError(RuntimeError):
    """La base ne reconnaît pas ce compte."""


class StuckError(RuntimeError):
    """Ce qui a été pris ne se rend pas."""


class LeaseToGiveBack(SessionLease):
    def __init__(self, desk: Desk) -> None:
        super().__init__(desk.world)
        self._desk = desk

    def acquire(self) -> int:
        self._desk.does("bail pris")
        return super().acquire()

    def release(self) -> None:
        self._desk.does("bail rendu")
        self._desk.world.lease = None


@dataclass
class LockDouble:
    """Un verrou du poste, libre. ``take`` lève ce que l'essai a prévu, sans rien prendre."""

    desk: Desk
    taken: str
    given_back: str

    def take(self) -> None:
        self.desk.does(self.taken)

    def give_back(self) -> None:
        self.desk.does(self.given_back)


@dataclass
class ControlDouble:
    desk: Desk
    known: DisposableFacts | None = field(
        default_factory=lambda: DisposableFacts("traderia_test_a", CONTROL_ROLE, EnvironmentKind.SIMULATION)
    )
    open_known: bool = False
    asked: int = 0
    given: dict[str, Any] = field(default_factory=dict)

    def facts(self) -> DisposableFacts | None:
        self.desk.does("base du contrôle lue")
        return self.known

    def require(self) -> None:
        self.desk.does("contrôle vérifié")

    def side(
        self,
        *,
        account: SimulatedAccountConfig,
        magic: int,
        keyring: HmacKeyRing,
        kill_switch: KillSwitch,
        clock: Clock,
    ) -> ControlSide:
        self.given = {"account": account, "magic": magic, "keyring": keyring, "kill_switch": kill_switch}
        return self.desk.supplier._control()

    def knows_open(self, account_ref: str) -> bool:
        assert account_ref == SESSION
        self.asked += 1
        self.desk.fails("positions connues")
        return self.open_known


@dataclass
class ExecutionDouble:
    desk: Desk
    known: DisposableFacts | None = field(
        default_factory=lambda: DisposableFacts("traderia_test_a", EXECUTION_ROLE, EnvironmentKind.SIMULATION)
    )

    def facts(self) -> DisposableFacts | None:
        self.desk.does("base de l'exécution lue")
        return self.known

    def require(self) -> None:
        self.desk.does("exécution vérifiée")

    def side(self, *, account_ref: str, clock: Clock) -> LeasedSide:
        assert account_ref == SESSION
        lease, seen = self.desk.lease, self.desk.world
        return LeasedSide(
            side=ExecutionSide(
                lease=lease,
                journal=cast(Any, SessionJournal(seen, lease)),
                recorded=lambda _ref, _numbers: frozenset(),
                snapshots=seen.photographs,
            ),
            release=lease.release,
        )


class Desk:
    """Un poste où tout est permis, sauf ce que l'essai change. ``done`` : tout ce qui arrive, dans l'ordre."""

    def __init__(self, seen: SessionWorld, *, offset: int = AHEAD, without: EntryCheck | None = None) -> None:
        self.world = seen
        self.done: list[str] = []
        self.refuses: dict[str, BaseException] = {}  # ce qui échoue, au lieu d'arriver
        self.shown: list[tuple[str, ...]] = []
        self.closed: list[int | None] = []  # positions visées par chaque demande partie vers le courtier
        self.passes = 0
        self.supplier = Service(seen)
        self.lease = LeaseToGiveBack(self)
        self.control, self.execution = ControlDouble(self), ExecutionDouble(self)
        self.declared = XmDeclaration(account=ACCOUNT, hour=DeclaredHour.SERVER_LOCAL, magic=MAGIC)
        self.parts = StartParts(
            broker=seen.broker,
            readings=LockDouble(self, "lectures prises", "lectures rendues"),
            terminal=LockDouble(self, "terminal pris", "terminal rendu"),
            control=self.control,
            execution=self.execution,
            connector_limits=lambda: self.does("limites du connecteur vérifiées"),
            recognise=self.recognised,
            policy=POLICY,
            rng=NoJitter(),
            keyring=RING,
            kill_switch=seen.kill_switch,
            writer=HeartbeatWriter(seen.files, seen.clock),
            alerts_file=seen.files.directory / "alertes.json",  # absent : entrées fermées, jamais les sorties
            rules=self.supplier._rules(True),
            world=World(
                clock=seen.clock,
                monotonic=self.supplier.monotonic,
                limiter=self.supplier.place,
                patience=self.supplier.patience,
                exit_reads=NothingCounted(),
            ),
            awaited=replace(
                self.supplier.awaited(without),
                normalizer=measured(seen.clock.now(), offset),
                server_offset=lambda: offset,
            ),
            pacing=Pacing(between_passes=timedelta(seconds=2), pulse_stop_wait=timedelta(seconds=5)),
            sleep=self.sleeps,
            screen=self.shown.append,
        )

    def fails(self, what: str) -> None:
        if what in self.refuses:
            raise self.refuses[what]

    def does(self, what: str) -> None:
        self.fails(what)
        self.done.append(what)

    def recognised(self, account_ref: str) -> None:
        assert account_ref == SESSION
        self.does("compte reconnu")

    def sleeps(self, seconds: float) -> None:
        """Entre deux passages seulement : un démarrage qui attend le terminal passerait par ici, et échouerait."""
        self.passes += 1
        if self.passes > MANY_PASSES:
            pytest.fail("le service ne finit pas")
        self.world.clock.advance(seconds)
        self.world.quote()

    def start(self) -> XmService:
        return start_xm(self.declared, self.parts)

    def changes(self, **over: Any) -> None:
        self.parts = replace(self.parts, **over)


def measured(now: datetime, offset: int) -> TimestampNormalizer:
    """Deux mesures concordantes : l'heure du serveur est connue autour de maintenant."""
    clock = TimestampNormalizer(SESSION, TimestampConvention.SERVER_LOCAL)
    for before in (90, 0):
        seen = now - timedelta(seconds=before)
        found = measure_offset(
            LiveTickEvidence(
                raw_msc=round((seen.timestamp() + offset) * 1000),
                not_before_utc=seen - timedelta(seconds=1),
                seen_at_utc=seen + timedelta(seconds=1),
            )
        )
        assert found is not None
        clock.assess(found)
    assert [change.offset_seconds for change in clock.history] == [offset]
    return clock


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SessionWorld:
    built = SessionWorld(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    return built


@pytest.fixture
def desk(world: SessionWorld, monkeypatch: pytest.MonkeyPatch) -> Desk:
    made = Desk(world)
    noted(made, monkeypatch)
    return made


def noted(made: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """La connexion et sa fin prennent leur place dans la suite. Rendre une session déjà close ne se note pas."""
    connect, disconnect, send = FakeBroker.connect, FakeBroker.disconnect, FakeBroker.send

    def connected(broker: FakeBroker, login: int, server: str, password: SecretValue) -> None:
        connect(broker, login, server, password)
        made.done.append("terminal connecté")

    def disconnected(broker: FakeBroker) -> None:
        if broker._session_open:
            made.done.append("terminal déconnecté")
        disconnect(broker)

    monkeypatch.setattr(FakeBroker, "connect", connected)

    def requested(broker: FakeBroker, request: BrokerRequest) -> BrokerTradeResult:
        made.closed.append(request.position_ticket)
        return send(broker, request)

    monkeypatch.setattr(FakeBroker, "disconnect", disconnected)
    monkeypatch.setattr(FakeBroker, "send", requested)


def refusals(logs: Sequence[Mapping[str, Any]]) -> list[list[str]]:
    return [line["reasons"] for line in logs if line["event"] == "xm_service.start_refused"]


# --- l'ordre ----------------------------------------------------------------------------------------------------------


def test_the_eight_steps_follow_the_order_of_the_text(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    steps: list[StartStep] = []

    def read(takings: Sequence[Taking], *, account_ref: str) -> Any:
        steps.extend(one.step for one in takings)
        return take_in_order(takings, account_ref=account_ref)

    monkeypatch.setattr(xm_service, "take_in_order", read)
    desk.start()
    assert steps == [
        StartStep.SCOPE,
        StartStep.READ_LOCK,
        StartStep.DECLARATION,
        StartStep.DATABASE,
        StartStep.TERMINAL,
        StartStep.LEASE,
        StartStep.CONNECTION,
        StartStep.ASSEMBLY,
    ]
    assert desk.done == EVERYTHING and desk.shown == []


# --- chaque refus -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Refusal:
    step: StartStep
    breaks: Callable[[Desk], object]
    error: type[BaseException]
    taken: Sequence[str]
    given_back: Sequence[str] = ()


def refusing(what: str, error: BaseException) -> Callable[[Desk], object]:
    return lambda made: made.refuses.update({what: error})


def declares(**over: Any) -> Callable[[Desk], object]:
    def change(made: Desk) -> None:
        made.declared = replace(made.declared, **over)

    return change


def opens_another_base(made: Desk) -> None:
    made.control.known = DisposableFacts("autre_base", CONTROL_ROLE, EnvironmentKind.SIMULATION)


def cannot_read_its_base(made: Desk) -> None:
    made.execution.known = None


def shows_a_real_account(made: Desk) -> None:
    made.world.broker._account = replace(made.world.broker._account, trade_mode_raw=2)


def forgets_a_check(made: Desk) -> None:
    checks: dict[EntryCheck, Callable[[], tuple[str, ...]]] = {
        one: ask for one, ask in made.parts.awaited.checks.items() if one is not EntryCheck.GATE
    }
    made.changes(awaited=replace(made.parts.awaited, checks=checks))


READ: Final = [*BASES, "lectures prises"]
UP_TO_THE_LEASE: Final = EVERYTHING[:-1]
REFUSALS: Final = {
    "base-etrangere": Refusal(StartStep.SCOPE, opens_another_base, XmDevelopmentError, BASES),
    "base-muette": Refusal(StartStep.SCOPE, cannot_read_its_base, XmDevelopmentError, BASES),
    "autre-lecture": Refusal(
        StartStep.READ_LOCK,
        refusing("lectures prises", ReadLockRefusedError(READ_LOCK_HELD)),
        ReadLockRefusedError,
        BASES,
    ),
    "heure-non-declaree": Refusal(
        StartStep.DECLARATION, declares(hour=None), DeclarationRefusedError, READ, ["lectures rendues"]
    ),
    "heure-utc": Refusal(
        StartStep.DECLARATION, declares(hour=DeclaredHour.UTC), DeclarationRefusedError, READ, ["lectures rendues"]
    ),
    "numero-zero": Refusal(
        StartStep.DECLARATION, declares(magic=0), DeclarationRefusedError, READ, ["lectures rendues"]
    ),
    "version": Refusal(
        StartStep.DATABASE,
        refusing("contrôle vérifié", SimulationDatabaseRefusedError(("version",))),
        SimulationDatabaseRefusedError,
        READ,
        ["lectures rendues"],
    ),
    "limite-de-l-execution": Refusal(
        StartStep.DATABASE,
        refusing("exécution vérifiée", SimulationDatabaseRefusedError(("limite",))),
        SimulationDatabaseRefusedError,
        [*READ, *CHECKED[:1]],
        ["lectures rendues"],
    ),
    "limite-du-connecteur": Refusal(
        StartStep.DATABASE,
        refusing("limites du connecteur vérifiées", ValueError("limite")),
        ValueError,
        [*READ, *CHECKED[:2]],
        ["lectures rendues"],
    ),
    "terminal-ferme": Refusal(
        StartStep.TERMINAL,
        refusing("terminal pris", ClosedError()),
        ClosedError,
        [*READ, *CHECKED],
        ["lectures rendues"],
    ),
    "compte-inconnu": Refusal(
        StartStep.LEASE,
        refusing("compte reconnu", UnknownAccountError()),
        UnknownAccountError,
        [*READ, *CHECKED, "terminal pris"],
        ["lectures rendues", "terminal rendu"],
    ),
    "bail-tenu": Refusal(
        StartStep.LEASE,
        refusing("bail pris", LeaseError("tenu par un autre programme")),
        LeaseError,
        [*READ, *CHECKED, "terminal pris", "compte reconnu"],
        ["lectures rendues", "terminal rendu"],
    ),
    "terminal-injoignable": Refusal(
        StartStep.CONNECTION,
        lambda made: made.world.broker.refuse_connections(),
        ReconnectPendingError,
        UP_TO_THE_LEASE,
        GIVEN_BACK[1:],
    ),
    "compte-reel": Refusal(
        StartStep.CONNECTION, shows_a_real_account, AccountVerificationError, EVERYTHING, GIVEN_BACK
    ),
    "controle-oublie": Refusal(StartStep.ASSEMBLY, forgets_a_check, ValueError, EVERYTHING, GIVEN_BACK),
}


@pytest.mark.parametrize("name", REFUSALS)
def test_a_refusal_gives_back_what_was_taken_and_goes_no_further(desk: Desk, name: str) -> None:
    """``desk.done`` est complet : rien d'autre n'a été lu, pris, ni demandé au terminal."""
    case = REFUSALS[name]
    case.breaks(desk)
    with capture_logs() as logs, pytest.raises(case.error):
        desk.start()
    assert desk.done == [*case.taken, *case.given_back]
    assert refusals(logs) == [[case.step.value]]
    assert desk.passes == 0  # un seul essai de connexion, sans attente
    if "bail pris" not in case.taken:
        assert desk.world.lease is None  # la base n'a pas changé
    assert desk.shown == [refusal_words(case.step, known_open=False)]


def test_every_step_has_its_refusal() -> None:
    assert {case.step for case in REFUSALS.values()} == set(StartStep)


def test_a_connection_that_proves_nothing_is_closed(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le terminal s'est ouvert, puis la preuve du compte échoue pour une autre raison qu'un autre compte."""

    def unproven(_reads: AccountReads, _epoch: int) -> NoReturn:
        raise AttestationError("session perdue")

    monkeypatch.setattr(AccountReads, "attest", unproven)
    with pytest.raises(AttestationError):
        desk.start()
    assert desk.done == [*EVERYTHING, *GIVEN_BACK]


def test_readings_that_cannot_be_given_back_never_keep_the_terminal(desk: Desk) -> None:
    desk.refuses = {"compte reconnu": UnknownAccountError(), "lectures rendues": StuckError()}
    with pytest.raises(StuckError):
        desk.start()
    assert desk.done[-1] == "terminal rendu"
    assert desk.shown == [refusal_words(StartStep.LEASE, known_open=False)]


# --- une seule déclaration --------------------------------------------------------------------------------------------


def test_the_side_that_signs_receives_the_declared_account_and_number(desk: Desk) -> None:
    desk.start()
    assert desk.control.given == {
        "account": ACCOUNT,
        "magic": MAGIC,
        "keyring": RING,
        "kill_switch": desk.world.kill_switch,
    }


def another_number(made: Desk) -> None:
    made.changes(rules=replace(made.parts.rules, magic=MAGIC + 1))


def another_hour(made: Desk) -> None:
    normalizer = TimestampNormalizer(SESSION, TimestampConvention.UTC)
    made.changes(awaited=replace(made.parts.awaited, normalizer=normalizer))


def the_hour_of_another(made: Desk) -> None:
    normalizer = TimestampNormalizer(OTHER, TimestampConvention.SERVER_LOCAL)
    made.changes(awaited=replace(made.parts.awaited, normalizer=normalizer))


def the_sign_of_another(made: Desk) -> None:
    """Son gardien croirait vivant un service arrêté ; le nôtre ne lirait rien."""
    files = GuardianFiles(made.world.files.directory, session_account(OTHER).login)
    made.changes(writer=HeartbeatWriter(files, made.world.clock))


@pytest.mark.parametrize(
    ("breaks", "said"),
    [
        (another_number, "numéro du programme"),
        (another_hour, "convention d'heure"),
        (the_hour_of_another, "heure d'un autre compte"),
        (the_sign_of_another, "signe de vie d'un autre compte"),
    ],
    ids=["numero", "convention", "heure", "signe-de-vie"],
)
def test_a_piece_that_speaks_of_another_account_or_number_refuses(
    desk: Desk, breaks: Callable[[Desk], None], said: str
) -> None:
    """Avec deux numéros, une position du programme passerait pour étrangère : personne ne la fermerait."""
    breaks(desk)
    with capture_logs() as logs, pytest.raises(ValueError, match=said):
        desk.start()
    assert refusals(logs) == [["ASSEMBLY"]]
    assert desk.done == [*EVERYTHING, *GIVEN_BACK]


# --- aucune pièce n'est facultative -----------------------------------------------------------------------------------

OPTIONAL: Final = {(XmRules, "stop_move_interval")}  # ``None`` y dit : aucun intervalle entre deux déplacements


def admits_none(hint: Any) -> bool:
    """La valeur elle-même. Une fonction qui peut rendre ``None`` est une pièce présente."""
    united = typing.get_origin(hint) in {types.UnionType, typing.Union}
    return hint is None or (united and types.NoneType in typing.get_args(hint))


@pytest.mark.parametrize("piece", [StartParts, ControlSide, ExecutionSide, XmRules, World, Awaited, Pacing])
def test_no_piece_can_be_left_out_in_silence(piece: type[Any]) -> None:
    """ADR 0058, § 8 : le service refuse de démarrer s'il manque une protection, facultative en simulation. Ici, rien
    n'a de valeur par défaut, et ``None`` n'est jamais permis : la vérification des types le dit avant l'essai."""
    hints = typing.get_type_hints(piece)
    for one in fields(piece):
        assert one.default is MISSING and one.default_factory is MISSING, one.name
        if (piece, one.name) not in OPTIONAL:
            assert not admits_none(hints[one.name]), one.name


def test_the_reading_of_the_pieces_sees_an_optional_one() -> None:
    assert admits_none(int | None) and admits_none(None)
    assert (
        not admits_none(int) and not admits_none(Callable[[float], None]) and not admits_none(Callable[[], int | None])
    )


# --- l'écran ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["autre-lecture", "bail-tenu", "terminal-injoignable", "controle-oublie"])
def test_a_position_known_by_the_base_is_said_on_the_screen(desk: Desk, name: str) -> None:
    desk.control.open_known = True
    REFUSALS[name].breaks(desk)
    with pytest.raises(REFUSALS[name].error):
        desk.start()
    [said] = desk.shown
    assert KNOWN_OPEN in said and LOOK in said


@pytest.mark.parametrize("name", ["base-etrangere", "base-muette"])
def test_a_base_that_was_refused_is_never_asked(desk: Desk, name: str) -> None:
    """Ce n'est peut-être pas la nôtre, ou elle peut ne jamais répondre."""
    desk.control.open_known = True
    REFUSALS[name].breaks(desk)
    with pytest.raises(XmDevelopmentError):
        desk.start()
    assert desk.control.asked == 0 and KNOWN_OPEN not in desk.shown[0] and LOOK in desk.shown[0]


def test_a_reading_that_breaks_never_silences_the_screen(desk: Desk) -> None:
    desk.refuses = {"bail pris": LeaseError("tenu"), "positions connues": StuckError()}
    with pytest.raises(StuckError):
        desk.start()
    assert desk.shown == [refusal_words(StartStep.LEASE, known_open=False)]


def test_a_brutal_stop_while_starting_gives_everything_back_and_says_it(desk: Desk) -> None:
    desk.refuses = {"bail pris": KeyboardInterrupt()}
    with pytest.raises(KeyboardInterrupt):
        desk.start()
    assert desk.done[-2:] == ["lectures rendues", "terminal rendu"]
    assert LOOK in desk.shown[0]


# --- marcher, puis s'arrêter ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("offset", [0, AHEAD], ids=["serveur-a-l-heure-utc", "serveur-en-avance"])
def test_the_service_closes_what_is_due_then_gives_back_the_terminal_last(
    world: SessionWorld, monkeypatch: pytest.MonkeyPatch, offset: int
) -> None:
    """Le bout en bout : position sans stop, donc à fermer ; arrêt demandé ; compte à plat ; tout est rendu. Un serveur
    vraiment à l'heure UTC se déclare comme les autres : sa mesure donne un écart nul, et il est accepté."""
    world.broker = FakeBroker(
        clock=world.clock,
        account=world.broker._account,
        symbols=tuple(world.broker._symbols.values()),
        server_offset_seconds=offset,
    )
    world.quote()
    ticket = world.opens(stop_loss=None)
    made = Desk(world, offset=offset)
    noted(made, monkeypatch)
    service = made.start()
    service.request_stop()
    with capture_logs() as logs:
        assert service.run() == Ended(kind=EndKind.FLAT)
    assert unforeseen(logs) == set()
    assert made.closed == [ticket]
    assert made.done == [*EVERYTHING, *GIVEN_BACK] and made.shown == []
    assert [line["event"] for line in logs if line["event"].startswith("xm_service.")] == [
        "xm_service.started",
        "xm_service.stopped",
    ]


# --- rien vers XM -----------------------------------------------------------------------------------------------------


def test_the_program_cannot_be_launched_and_reads_no_account_file() -> None:
    """ADR 0058, § 3, barrière 5. Le coffre et l'adaptateur réel sont tenus hors de portée par ``import-linter``."""
    for path in (Path(xm_start_program.__file__), SOURCE / "runtime" / "xm_bases.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        used |= {alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) for alias in node.names}
        assert not {"load_demo_accounts", "DemoAccountConfig"} & used, path.name
        assert "__main__" not in {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)}, path.name
    users = [
        path.relative_to(SOURCE).as_posix()
        for path in SOURCE.rglob("*.py")
        if "xm_start_program" in path.read_text(encoding="utf-8")
    ]
    assert users == []
