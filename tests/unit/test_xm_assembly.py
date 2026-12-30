"""Le service XM assemblé, sur le courtier factice : chaque pièce est branchée là où elle doit l'être (ADR 0058).

Appeler une pièce soi-même ne prouve pas que le service l'appelle. Ici, seule la boucle assemblée agit.

Vrais : tout ce que ``assemble`` branche, le compte de session, sa connexion, l'arrêt d'urgence et ses fichiers, et le
courtier factice. **Fictifs : la base**, tenue en mémoire avec les refus de ``tia.move_command``, et les pièces que
l'assemblage attend encore (``Awaited``). Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from contextlib import suppress
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from pathlib import Path as FsPath
from typing import Any, NoReturn, cast
from uuid import UUID

import pytest
from sqlalchemy import Engine
from structlog.testing import capture_logs

from tests.control_path_support import MAGIC, PREPARATION, RING
from tests.control_service_support import A
from tests.fake_broker_support import FX, fx_symbol
from tests.mt5_support import AuditTrail
from tests.simulation_support import KEYS, SESSION, session_mandate
from tests.unit.test_runtime_xm_exits import Cancels
from tests.unit.test_xm_connection import ACCOUNT, FAKE, POLICY, NoJitter, ground
from tests.unit.test_xm_recovery_fake_broker import CommandsInBase, Lease, SigningTransactions, World
from tests.unit.test_xm_snapshots import Store
from traderia.control import exit_issuance
from traderia.control.commands import AccountBinding, CommandSettings
from traderia.control.exit_issuance import ExitIssuer
from traderia.control.exits import ReadCommand
from traderia.control.kill_switch import KillSwitch, initialise_journal
from traderia.control.position_identity import PositionNumbers
from traderia.control.registry import LastSigned
from traderia.control.risk.rules import RiskSettings
from traderia.control_service.emergency_exits import EmergencyExits
from traderia.control_service.loop import Intake
from traderia.control_service.xm_loop import Halt, XmLoopSettings, XmState
from traderia.control_service.xm_pulse import XmPulse
from traderia.core.contracts import (
    ExecutionReport,
    HoldingRules,
    KillSwitchCommand,
    KillSwitchState,
    Mandate,
    TradingMode,
)
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel, KillSwitchOrigin, RequestCategory, Side
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import (
    BrokerDisconnectedError,
    BrokerError,
    BrokerRequest,
    BrokerSymbolError,
    BrokerTradeResult,
    TradeRetcode,
)
from traderia.mt5.exit_reads import READS_OF_A_CLOSE, NothingCounted
from traderia.mt5.fake_broker import FakeBroker, ForceRetcode
from traderia.mt5.guardian_bridge import GuardianFileError, GuardianFiles, HeartbeatWriter
from traderia.mt5.guardian_locks import GuardianLocks
from traderia.mt5.guardian_loop import GuardianLoop
from traderia.mt5.prepare import prepare_request
from traderia.mt5.quota_patience import QuotaPatience
from traderia.mt5.reconcile import OutstandingBook
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer
from traderia.mt5.undated_prices import PriceSource
from traderia.runtime import xm_assembly
from traderia.runtime.exit_sending import BookNoter
from traderia.runtime.xm_assembly import Awaited, ControlSide, EntryWay, ExecutionSide, XmRules, assemble
from traderia.runtime.xm_assembly import World as Hours
from traderia.runtime.xm_checks import EntryCheck
from traderia.runtime.xm_connection import DevelopmentSession, XmConnection
from traderia.runtime.xm_steps import XmAccountSteps
from traderia.runtime.xm_watched_account import WatchedAccount
from traderia.storage.audit import AuditLog
from traderia.storage.db.command_journal import CommandState
from traderia.storage.db.records import DamagedClose, RecordError
from traderia.storage.db.signed_entries import SignedEntryRecord
from traderia.storage.db.streams import ChainBusyError

pytestmark = pytest.mark.unit

S = CommandStatus
PASS = 2  # secondes
ENOUGH = 60  # passages : une fermeture, sa réponse, puis l'absence prouvée deux fois
SLOW = 60  # secondes entre deux passages, pour les longues attentes
WEEKEND_HOURS = 49
STOP = Decimal("1.05000")
OURS = {EntryCheck.ALERT_PATH, EntryCheck.PULSE, EntryCheck.SNAPSHOT}


class SessionWorld(World):
    """Ce qui survit au programme, pour un compte de session."""

    def __init__(self, tmp_path: FsPath) -> None:
        super().__init__(tmp_path)
        self.broker = FakeBroker(clock=self.clock, account=replace(FAKE, balance=Decimal(1000)), symbols=(fx_symbol(),))
        self.quote()
        self.known: list[SignedEntryRecord] = []
        self.mandate = session_mandate()
        self.photographs = Store()
        journal = tmp_path / "state" / "stop.jsonl"
        initialise_journal(journal, self.clock)
        common = tmp_path / "common"
        common.mkdir()
        self.files = GuardianFiles(common, ACCOUNT.login)
        self.kill_switch = KillSwitch(journal, GuardianLocks({SESSION: self.files}, KEYS), self.clock)

    def quote(self) -> None:
        self.broker.push_tick(FX, Decimal("1.10000"), Decimal("1.10010"))

    def opens(self, stop_loss: Decimal | None = STOP) -> int:
        """Une position du programme, avec son entrée signée et exécutée."""
        command_id = uuid7()
        ticket = self.broker.inject_position(
            FX, Side.BUY, Decimal("0.01"), stop_loss=stop_loss, magic=MAGIC, comment=order_comment(command_id)
        )
        self.known.append(
            SignedEntryRecord(
                command_id=command_id,
                symbol=FX,
                side=Side.BUY,
                volume_lots=Decimal("0.01"),
                stop_loss=STOP,
                order_tickets=frozenset({ticket}),  # à l'ouverture, le courtier factice les fait égaux
            )
        )
        return ticket


def of_the_session(account_ref: str) -> None:
    """``pytest.fail``, pas ``assert`` : la passerelle et la boucle rattrapent toute ``Exception``, et l'avaleraient."""
    if account_ref != SESSION:
        pytest.fail(f"autre compte demandé : {account_ref}")


def unforeseen(logs: Iterable[Mapping[str, Any]]) -> set[str]:
    """Les pannes imprévues que la boucle ou le signe de vie ont rattrapées, par leur type."""
    named = {"xm_loop.entries_locked": "error", "xm_pulse.broken": "error_type"}
    return {str(line[named[line["event"]]]) for line in logs if line["event"] in named}


class Commands:
    """Double de ``PgCommandStates``, sur ce que la base garde."""

    def __init__(self, world: SessionWorld) -> None:
        self._world = world

    def entries(self, account_ref: str) -> tuple[CommandState, ...]:
        of_the_session(account_ref)
        self._world.ask()
        now = self._world.clock.now()
        return tuple(self._state(one.command_id, "order", S.FILLED, now, now) for one in self._world.known)

    def commands(self, account_ref: str) -> tuple[CommandState, ...]:
        return (*self.entries(account_ref), *self.states_of(self._world.moves).values())

    def states_of(self, command_ids: Iterable[UUID], *, connection: Any = None) -> Mapping[UUID, CommandState]:
        self._world.ask()
        moves, commands = self._world.moves, self._world.commands
        return {
            one: replace(
                self._state(one, "management", moves[one].status, commands[one].created_at, commands[one].expires_at),
                noted_at=moves[one].at,
                reason=moves[one].reason,
            )
            for one in command_ids
            if one in moves
        }

    @staticmethod
    def _state(one: UUID, kind: str, status: CommandStatus, created: datetime, expires: datetime) -> CommandState:
        return CommandState(
            command_id=one,
            kind=kind,
            account_ref=SESSION,
            created_at=created,
            expires_at=expires,
            seq=1,
            status=status,
            reason=None,
            noted_at=created,
            clock_stepped_back=False,
        )


class SessionLease(Lease):
    def excluded(self) -> bool:
        return self.taken


class SessionJournal(CommandsInBase):
    """Le même journal, pour ce compte ; aucune entrée ne part dans ces essais."""

    def unsettled(self, account_ref: str) -> dict[UUID, CommandStatus | None]:
        of_the_session(account_ref)
        return super().unsettled(A)

    def expire_overdue(self, account_ref: str, now: datetime) -> tuple[UUID, ...]:
        of_the_session(account_ref)
        return super().expire_overdue(A, now)

    def numbers_before(self, command_ids: Iterable[UUID]) -> Mapping[UUID, frozenset[int] | None]:
        self._world.ask()
        return {}

    def executed_without_number(self) -> tuple[Any, ...]:
        self._world.ask()
        return ()

    def attach_number(self, report: ExecutionReport) -> bool:
        pytest.fail("aucun numéro à attacher")

    def start_entry(self, command_id: UUID, reason: str, numbers_before: frozenset[int]) -> None:
        pytest.fail("aucune entrée ne part")

    def move_entry(self, *args: Any, **kwargs: Any) -> NoReturn:
        pytest.fail("aucune entrée ne part")

    def last_stop_move(self, account_ref: str, position_ticket: int, excluding: UUID) -> datetime | None:
        return None


class StopCopies:
    """La copie de l'arrêt d'urgence en base. ``failing`` : son écriture échoue, sa relecture non."""

    def __init__(self, world: SessionWorld) -> None:
        self._world = world
        self.failing = False
        self.copies = 0

    def copy(self) -> tuple[str, ...]:
        self.copies += 1
        return ("copie non écrite",) if self.failing else ()

    def confirmed(self, account_ref: str) -> KillSwitchCommand | None:
        closing = [
            stop
            for stop in self._world.kill_switch.active_stops(account_ref)
            if stop.level is KillSwitchLevel.CLOSE_ALL_AND_LOCK
        ]
        return closing[0] if closing else None


class Mandates:
    def __init__(self, mandate: Mandate) -> None:
        self._mandate = mandate

    def last_signed_entries(self, now: datetime) -> list[LastSigned[Mandate]]:
        return [LastSigned(self._mandate, expired=False)]


class NoIntent:
    """La file des intentions. La lire, c'est permettre une entrée."""

    def __init__(self) -> None:
        self.asked = 0
        self.way: EntryWay | None = None

    def __call__(self, way: EntryWay) -> NoIntent:
        self.way, self.risk_settings = way, way.risk
        return self

    def take(self) -> Intake:
        self.asked += 1
        return Intake.EMPTY


class Place:
    """Le limiteur de débit du terminal : ``wait`` est l'attente qu'il annonce à une demande. Ses lectures ne sont pas
    comptées ici : ``test_xm_exit_reserve_fake_broker.py`` les compte."""

    journal_unread = False

    def __init__(self) -> None:
        self.wait = 0.0

    def minute_places(self, category: RequestCategory, *, for_exit: bool = False) -> int:
        return READS_OF_A_CLOSE

    def least_seconds(self, category: RequestCategory, requests: int, *, for_exit: bool = False) -> float:
        return 0.0

    def wait_seconds(self, category: RequestCategory, symbol: str | None = None, *, for_exit: bool = False) -> float:
        return self.wait


class Service:
    """Un lancement. Chaque attribut public est un fait que l'essai peut changer en route."""

    def __init__(self, world: SessionWorld, *, guardian_qualified: bool = True, **over: Any) -> None:
        self.world = world
        self.lease = SessionLease(world)
        self.refusing: dict[EntryCheck, tuple[str, ...]] = {}
        self.alert_doubts: tuple[str, ...] = ()
        self.alerts_asked = 0
        self.guardian_reads = True
        self.closed: set[str] = set()  # symboles fermés à coup sûr
        self.defects: set[str] = set()  # pannes imprévues que l'essai provoque lui-même, par leur type
        self.lines: list[tuple[float, Mapping[str, Any]]] = []  # tout ce qui s'écrit au journal, et quand
        self.snapshot_written = 0
        self.intents, self.copies = NoIntent(), StopCopies(world)
        self.place, self.patience = Place(), QuotaPatience(never)
        session = DevelopmentSession(world.broker, account=ACCOUNT)
        base = ground(world.broker, session)
        connection = XmConnection(base, session, policy=POLICY, monotonic=self.monotonic, sleep=never, rng=NoJitter())
        parts: dict[str, Any] = {
            "session": session,
            "connection": connection,
            "control": self._control(),
            "execution": ExecutionSide(
                lease=self.lease,
                journal=cast(Any, SessionJournal(world, self.lease)),
                recorded=lambda _ref, _numbers: frozenset(),
                snapshots=world.photographs,
            ),
            "keyring": RING,
            "kill_switch": world.kill_switch,
            "alerts": self,
            "rules": self._rules(guardian_qualified),
            "world": Hours(
                clock=world.clock,
                monotonic=self.monotonic,
                limiter=self.place,
                patience=self.patience,
                exit_reads=NothingCounted(),
            ),
            "awaited": self.awaited(),
        }
        self.made = assemble(base, **(parts | over))
        self.signs = GuardianLoop(
            switch=world.kill_switch,
            writers={SESSION: HeartbeatWriter(world.files, world.clock)},
            connector_state=self.made.pulse.connector_state,
            clock=world.clock,
        )

    # --- montage

    def _control(self) -> ControlSide:
        world = self.world
        binding = AccountBinding(
            account_ref=SESSION,
            mode=TradingMode.DEMO,
            expected_login=ACCOUNT.login,
            expected_server=ACCOUNT.server,
            magic=MAGIC,
        )

        def issuer(book: BookNoter, read: ReadCommand) -> ExitIssuer:
            return ExitIssuer(
                cast(Engine, SigningTransactions(world)),
                audit=world.audit,
                book=book,
                read=read,
                keyring=RING,
                binding=binding,
                settings=CommandSettings(),
            )

        return ControlSide(
            exits=world.book,
            mandates=Mandates(world.mandate),
            signed=self._signed,
            origins=self._signed,
            states=Commands(world),
            command=self._command,
            issuer=issuer,
            outstanding=OutstandingBook(AuditTrail()),
            stop_copy=self.copies,
            damaged_closes=self._damaged_closes,
            lost_closes=self._lost_closes,
        )

    def _damaged_closes(self, account_ref: str) -> tuple[DamagedClose, ...]:
        of_the_session(account_ref)
        self.world.ask()
        return ()

    def _lost_closes(self, command_id: UUID) -> None:
        self.world.ask()

    def _signed(self, account_ref: str) -> tuple[SignedEntryRecord, ...]:
        self.world.ask()
        return tuple(self.world.known)

    def _command(self, command_id: UUID) -> Any:
        self.world.ask()
        return self.world.commands.get(command_id)

    @staticmethod
    def _rules(guardian_qualified: bool) -> XmRules:
        return XmRules(
            magic=MAGIC,
            preparation=PREPARATION,
            loop=XmLoopSettings(
                sweep_period=timedelta(seconds=30),
                set_aside_retry=timedelta(seconds=60),
                integrity_period=timedelta(seconds=300),
                max_intents_per_pass=1,
            ),
            risk=RiskSettings(),
            stop_move_interval=timedelta(seconds=60),
            guardian_qualified=guardian_qualified,
            close_by_ticket_proven=True,
        )

    def awaited(self, without: EntryCheck | None = None) -> Awaited:
        def check(one: EntryCheck) -> Callable[[], tuple[str, ...]]:
            return lambda: self.refusing.get(one, ())

        return Awaited(
            cancels=Cancels(),
            register=self.done,
            market=self._probe,
            integrity=self.done,
            normalizer=TimestampNormalizer(SESSION, TimestampConvention.UTC),
            server_offset=lambda: 0,
            market_closed=lambda symbol: symbol in self.closed,
            markets_closed=lambda: bool(self.closed),
            weekend_ahead=lambda: False,
            guardian_read_since=lambda _since: self.guardian_reads,
            checks={one: check(one) for one in set(EntryCheck) - OURS - {without}},
            beat=lambda _state: True,
            intents=self.intents,
        )

    @staticmethod
    def _probe(prices: PriceSource) -> Callable[[], bool]:
        """La sonde de l'heure lit un prix à chaque passage ; un symbole sans prix n'est pas une panne."""

        def read() -> bool:
            with suppress(BrokerSymbolError):
                prices.last_tick(FX)
            return True

        return read

    @staticmethod
    def done() -> bool:
        return True

    def doubts(self) -> tuple[str, ...]:
        self.alerts_asked += 1
        return self.alert_doubts

    def monotonic(self) -> float:
        return self.world.clock.now().timestamp()

    # --- les gestes

    def passes(self, count: int, *, quoted: bool = True, every: int = PASS) -> dict[str, list[int]]:
        """Les lignes critiques, avec le numéro du passage qui les écrit. Le signe de vie fait son tour après."""
        said: dict[str, list[int]] = {}
        for number in range(1, count + 1):
            self.world.clock.advance(every)
            if quoted:
                with suppress(BrokerDisconnectedError):
                    self.world.quote()
            with capture_logs() as logs:
                self.made.loop.run_once()
                self.made.pulse.safe_turn(self.signs, self.world.kill_switch)
            self.lines += [(self.monotonic(), line) for line in logs]
            found = unforeseen(logs)
            assert found <= self.defects, f"panne rattrapée par le service : {found}"
            for line in logs:
                if line["log_level"] == "critical":
                    said.setdefault(str(line["event"]), []).append(number)
        return said

    @property
    def state(self) -> XmState:
        return self.made.loop.view.state


def never(seconds: float) -> NoReturn:
    """``pytest.fail``, pas ``AssertionError`` : la boucle rattrape toute ``Exception`` d'une étape, et l'avalerait."""
    pytest.fail(f"la boucle dort {seconds} s")


def unpriced(broker: FakeBroker, symbol: str) -> NoReturn:
    raise BrokerSymbolError("aucun prix")


class Sent:
    """Les demandes parties vers le courtier."""

    def __init__(self) -> None:
        self.requests: list[BrokerRequest] = []

    def closes(self) -> Counter[int | None]:
        return Counter(one.position_ticket for one in self.requests)


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Sent:
    noted, real = Sent(), FakeBroker.send

    def send(broker: FakeBroker, request: BrokerRequest) -> BrokerTradeResult:
        noted.requests.append(request)
        return real(broker, request)

    monkeypatch.setattr(FakeBroker, "send", send)
    return noted


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> SessionWorld:
    built = SessionWorld(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    return built


# --- la garde de ces essais -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("owner", "name"), [(XmAccountSteps, "write_snapshot"), (XmPulse, "turn")])
def test_a_failure_that_the_service_catches_still_fails_its_test(
    world: SessionWorld, monkeypatch: pytest.MonkeyPatch, owner: type, name: str
) -> None:
    def broken(*_asked: Any, **_named: Any) -> NoReturn:
        raise LookupError("panne")

    monkeypatch.setattr(owner, name, broken)
    with pytest.raises(AssertionError, match="LookupError"):
        Service(world).passes(ENOUGH)


# --- marche normale ---------------------------------------------------------------------------------------------------


def test_a_quiet_account_opens_the_entries_without_any_alert(world: SessionWorld, sent: Sent) -> None:
    world.opens()
    service = Service(world)
    assert service.passes(ENOUGH) == {}
    assert service.state is XmState.OPEN and service.intents.asked > 0
    assert sent.requests == [] and world.photographs.written


def test_a_position_without_a_stop_is_closed_once_by_its_number(world: SessionWorld, sent: Sent) -> None:
    ticket = world.opens(stop_loss=None)
    service = Service(world)
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1} and world.broker.positions() == ()
    assert service.state is XmState.OPEN


def test_without_a_place_in_the_quota_a_due_close_signs_nothing_and_waits(world: SessionWorld, sent: Sent) -> None:
    ticket = world.opens(stop_loss=None)
    service = Service(world)
    service.place.wait = 30.0
    service.passes(ENOUGH)
    assert sent.requests == []  # personne n'a dormi : ``never`` l'aurait dit
    service.place.wait = 0.0
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1}


def test_a_place_found_too_far_while_preparing_never_puts_the_loop_to_sleep(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = world.opens(stop_loss=None)
    service = Service(world)
    far = [10.0]

    def counted(*args: Any, **kwargs: Any) -> BrokerRequest:
        if far:
            service.patience(far[0])
        return prepare_request(*args, **kwargs)

    monkeypatch.setattr(xm_assembly, "prepare_request", counted)
    service.passes(10)
    assert sent.requests == []
    far.clear()
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1}


def test_a_preparation_cut_short_leaves_every_price_reading_brief(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Une préparation ouvre un seul bloc bref, prix compris. Interrompue, elle rend les prix à leur propre bloc : une
    place trop lointaine fait alors rendre la main à la lecture, jamais dormir la boucle."""
    ticket = world.opens(stop_loss=None)
    real_info, real_tick = FakeBroker.symbol_info, FakeBroker.last_tick
    cut: list[str] = []
    far: list[float] = []

    def info(broker: FakeBroker, symbol: str) -> Any:
        if world.commands and not cut:  # la fermeture est signée : c'est sa préparation qui lit
            cut.append(symbol)
            far.append(10.0)
            service.place.wait = 30.0  # aucune autre préparation ne vient remettre les choses en ordre
            raise BrokerDisconnectedError("terminal perdu")
        return real_info(broker, symbol)

    def tick(broker: FakeBroker, symbol: str) -> Any:
        if far:
            service.patience(far[0])
        return real_tick(broker, symbol)

    monkeypatch.setattr(FakeBroker, "symbol_info", info)
    monkeypatch.setattr(FakeBroker, "last_tick", tick)
    service = Service(world)
    service.passes(ENOUGH)
    assert cut and sent.requests == []  # personne n'a dormi : ``never`` l'aurait dit
    far.clear()
    service.place.wait = 0.0
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1}


# --- ce qui ferme les entrées, jamais les sorties ---------------------------------------------------------------------


def _alerts_mute(service: Service) -> None:
    service.alert_doubts = ("voie muette",)


def _guardian_absent(service: Service) -> None:
    service.refusing[EntryCheck.GATE] = ("gardien absent",)


def _sign_not_read(service: Service) -> None:
    service.guardian_reads = False


@pytest.mark.parametrize("fault", [_alerts_mute, _guardian_absent, _sign_not_read])
def test_a_mute_protection_starts_and_closes_the_entries_only(
    world: SessionWorld, sent: Sent, fault: Callable[[Service], None]
) -> None:
    ticket = world.opens(stop_loss=None)
    service = Service(world)
    fault(service)
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1}
    assert service.state is XmState.EXITS_ONLY and service.intents.asked == 0


@pytest.mark.parametrize("missing", sorted(set(EntryCheck) - OURS))
def test_a_missing_check_refuses_the_assembly(world: SessionWorld, missing: EntryCheck) -> None:
    whole = Service(world)
    with pytest.raises(ValueError, match=missing.value):
        Service(world, awaited=whole.awaited(without=missing))


def test_a_close_leaves_without_any_price_of_the_symbol(world: SessionWorld, sent: Sent) -> None:
    """Le prix du symbole reste figé depuis des minutes : la fermeture part au dernier prix connu."""
    service = Service(world)
    service.passes(10)
    ticket = world.opens(stop_loss=None)
    service.passes(ENOUGH, quoted=False)
    assert sent.closes() == {ticket: 1}


# --- juste avant l'envoi ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("read", ["account_info", "positions"])
def test_nothing_leaves_when_the_last_reading_fails(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    """La passerelle relit le compte, puis les positions, une fois la fermeture signée."""
    world.opens(stop_loss=None)
    real = getattr(FakeBroker, read)

    def lost(broker: FakeBroker, **asked: Any) -> Any:
        if world.commands:
            raise BrokerDisconnectedError("terminal perdu")
        return real(broker, **asked)

    monkeypatch.setattr(FakeBroker, read, lost)  # avant l'assemblage : les lectures y retiennent leur méthode
    service = Service(world)
    service.passes(5)
    assert world.commands and sent.requests == []


def test_a_close_leaves_while_the_orders_list_cannot_be_read(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La passerelle, fermée au lancement, se rouvre sur les positions seules. Les entrées, elles, exigent la liste."""
    ticket = world.opens(stop_loss=None)

    def unread(broker: FakeBroker, **_asked: Any) -> NoReturn:
        raise BrokerError("liste des ordres illisible")

    monkeypatch.setattr(FakeBroker, "open_orders", unread)
    service = Service(world)
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1}
    assert service.intents.asked == 0


def test_a_close_never_waits_for_its_audit(world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le numéro suivant de l'audit est toujours pris par un autre programme : l'audit manque, la fermeture part."""
    ticket = world.opens(stop_loss=None)

    def taken(audit: AuditLog, *_asked: Any, **_named: Any) -> NoReturn:
        raise ChainBusyError("numéro toujours pris")

    monkeypatch.setattr(AuditLog, "record", taken)
    service = Service(world)
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1}


def test_another_account_stops_everything_before_any_close(world: SessionWorld, sent: Sent) -> None:
    service = Service(world)
    service.passes(10)
    world.opens(stop_loss=None)
    world.broker._account = replace(world.broker._account, login=ACCOUNT.login + 1)
    said = service.passes(2)  # une lecture le voit et interrompt le passage ; la preuve du compte, au suivant, arrête
    ended = service.made.loop.view.ended
    assert ended is not None and ended.halt is Halt.OTHER_ACCOUNT
    assert "xm_loop.halted" in said and sent.requests == []


# --- pannes longues : la bonne alerte, par la boucle entière ----------------------------------------------------------


def test_the_alert_path_is_judged_at_every_pass_even_without_base_or_terminal(world: SessionWorld) -> None:
    service = Service(world)
    service.passes(5)
    world.base_lost = True
    before = service.alerts_asked
    service.passes(5)
    assert service.alerts_asked >= before + 5
    world.base_lost = False
    world.broker.lose_terminal()
    world.broker.refuse_connections()
    before = service.alerts_asked
    service.passes(5)
    assert service.alerts_asked >= before + 5


def test_a_lost_link_is_said_after_two_minutes(world: SessionWorld) -> None:
    service = Service(world)
    service.passes(10)
    world.broker.lose_terminal()
    world.broker.refuse_connections()
    said = service.passes(70)
    assert len(said["xm_connection.unproven"]) == 1


def test_a_photograph_never_written_is_said_and_closes_the_entries_only(world: SessionWorld, sent: Sent) -> None:
    service = Service(world)
    service.passes(ENOUGH)
    assert service.intents.asked > 0
    world.photographs.error = RecordError("photographie")
    ticket = world.opens(stop_loss=None)
    said = service.passes(150)
    assert "xm_snapshots.late" in said and sent.closes() == {ticket: 1}
    asked = service.intents.asked
    service.passes(10)
    assert service.intents.asked == asked and service.state is XmState.EXITS_ONLY


def _calm(world: SessionWorld) -> None:
    """Rien ne se passe."""


def _base_cut(world: SessionWorld) -> None:
    world.base_lost = True


def _terminal_lost(world: SessionWorld) -> None:
    world.broker.lose_terminal()
    world.broker.refuse_connections()


@pytest.mark.parametrize("fault", [_calm, _base_cut, _terminal_lost])
def test_the_line_that_proves_the_exits_are_watched_never_stops(
    world: SessionWorld, fault: Callable[[SessionWorld], None]
) -> None:
    """Trois minutes sans elle : le lecteur du journal alerte le propriétaire."""
    service = Service(world)
    service.passes(10)
    fault(world)
    service.passes(10 * 60 // PASS)
    told = [(at, line) for at, line in service.lines if line["event"] == "exit_alert.watching"]
    assert len(told) >= 9 and all(after - before < 180 for (before, _), (after, _) in pairwise(told))
    if fault is _calm:
        assert all(line["book_read"] and line["exits_decided"] for _, line in told)


@pytest.mark.parametrize("broken", ["sorties", "alertes", "liaison"])
def test_a_broken_watch_never_stops_the_two_others(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    called: Counter[str] = Counter()

    def noted(name: str, real: Callable[..., Any]) -> Callable[..., Any]:
        def run(*asked: Any, **named: Any) -> Any:
            called[name] += 1
            if name == broken:
                raise RuntimeError("panne")
            return real(*asked, **named)

        return run

    monkeypatch.setattr(XmAccountSteps, "watch_exits", noted("sorties", XmAccountSteps.watch_exits))
    monkeypatch.setattr(Service, "doubts", noted("alertes", Service.doubts))
    monkeypatch.setattr(WatchedAccount, "watch", noted("liaison", WatchedAccount.watch))
    ticket = world.opens(stop_loss=None)
    service = Service(world)
    service.defects = {"RuntimeError"}
    service.passes(ENOUGH)
    assert called["sorties"] == called["liaison"] == ENOUGH and called["alertes"] >= ENOUGH
    assert sent.closes() == {ticket: 1}
    assert service.state is XmState.ENTRIES_LOCKED and service.intents.asked == 0


def test_a_price_missing_for_ten_minutes_is_said_while_its_close_is_refused(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La fermeture part sans prix ; le courtier la refuse, et elle repart. Le prix qui manque a sa propre ligne."""
    ticket = world.opens(stop_loss=None)
    monkeypatch.setattr(FakeBroker, "last_tick", unpriced)
    for _ in range(ENOUGH):
        world.broker.script_send(ForceRetcode(TradeRetcode.REJECT))
    service = Service(world)
    said = service.passes(14 * 60 // PASS)
    assert sent.closes()[ticket] > 5
    assert said["xm_prices.lasting"][0] >= 10 * 60 // PASS


def test_a_sign_of_life_never_written_is_said_and_closes_the_entries_only(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = Service(world)
    service.passes(10)

    def refused(writer: HeartbeatWriter, *_asked: Any) -> NoReturn:
        raise GuardianFileError("écriture refusée")

    monkeypatch.setattr(HeartbeatWriter, "beat", refused)
    ticket = world.opens(stop_loss=None)
    said = service.passes(ENOUGH)
    assert len(said["xm_pulse.failing"]) == 1 and said["xm_pulse.failing"][0] >= 30 // PASS
    assert sent.closes() == {ticket: 1}
    asked = service.intents.asked
    service.passes(10)
    assert service.intents.asked == asked


@pytest.mark.parametrize("restarted", [False, True], ids=["deja-lance", "relance-sans-aucun-prix"])
def test_a_whole_weekend_says_nothing(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch, restarted: bool
) -> None:
    """Marché fermé à coup sûr, liaison tenue, position protégée et permise : rien n'appelle le propriétaire."""
    world.mandate = session_mandate(holding=HoldingRules(weekend_positions_allowed=True))
    ticket = world.opens()
    service = Service(world)
    service.passes(10)
    if restarted:
        monkeypatch.setattr(FakeBroker, "last_tick", unpriced)
        service = Service(world)
    service.closed.add(FX)
    assert service.passes(WEEKEND_HOURS * 3600 // SLOW, quoted=False, every=SLOW) == {}
    assert sent.requests == [] and [one.ticket for one in world.broker.positions()] == [ticket]


@pytest.mark.parametrize("qualified", [True, False], ids=["gardien-qualifie", "gardien-non-qualifie"])
def test_a_long_outage_locks_this_account_only_with_a_qualified_guardian(world: SessionWorld, qualified: bool) -> None:
    """Quinze minutes sans base, position ouverte. Sans gardien qualifié, l'alerte seule : le propriétaire ferme."""
    world.opens()
    service = Service(world, guardian_qualified=qualified)
    service.passes(10)
    world.base_lost = True
    said = service.passes(16 * 60 // PASS)
    assert "base_outage.limit_reached" in said
    stops = world.kill_switch.active_stops(SESSION)
    assert [stop.level for stop in stops] == ([KillSwitchLevel.CLOSE_ALL_AND_LOCK] if qualified else [])
    assert all(stop.account_refs == (SESSION,) for stop in stops)


# --- arrêt d'urgence --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("copy_fails", [False, True], ids=["copie-ecrite", "copie-refusee-mais-confirmee"])
def test_an_emergency_stop_closes_once_its_copy_is_confirmed(world: SessionWorld, sent: Sent, copy_fails: bool) -> None:
    ticket = world.opens()
    service = Service(world)
    service.passes(10)
    assert sent.requests == []
    service.copies.failing = copy_fails
    world.kill_switch.trigger(
        origin=KillSwitchOrigin.CONNECTOR,
        cause="TEST_CAUSE",
        level=KillSwitchLevel.CLOSE_ALL_AND_LOCK,
        account_refs=(SESSION,),
    )
    asked = service.intents.asked
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1} and service.copies.copies > 0
    assert service.state is XmState.EXITS_ONLY and service.intents.asked == asked


@pytest.mark.parametrize("decisions_read_it", [False, True], ids=["partout", "par-ce-controle-seul"])
def test_an_unread_emergency_stop_closes_the_entries_only(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch, decisions_read_it: bool
) -> None:
    """Partout, les sorties refusent déjà les entrées. Lu par elles seules, c'est le contrôle d'entrée qui refuse."""
    unread: list[bool] = []
    deciding: list[bool] = []
    real_state, real_decide = KillSwitch.state, EmergencyExits.decide

    def state(switch: KillSwitch, account_ref: str) -> KillSwitchState | None:
        return None if unread and not deciding else real_state(switch, account_ref)

    def decide(exits: EmergencyExits, read: Iterable[PositionNumbers], *, hedging: bool) -> bool:
        if decisions_read_it:
            deciding.append(True)
        try:
            return real_decide(exits, read, hedging=hedging)
        finally:
            deciding.clear()

    monkeypatch.setattr(KillSwitch, "state", state)
    monkeypatch.setattr(EmergencyExits, "decide", decide)
    service = Service(world)
    service.passes(10)
    asked = service.intents.asked
    unread.append(True)
    ticket = world.opens(stop_loss=None)
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1}
    assert asked > 0 and service.intents.asked == asked and service.state is XmState.EXITS_ONLY


def test_a_pause_of_the_entries_never_holds_back_an_exit(world: SessionWorld, sent: Sent) -> None:
    service = Service(world)
    service.passes(10)
    asked = service.intents.asked
    world.kill_switch.trigger(
        origin=KillSwitchOrigin.CONNECTOR,
        cause="TEST_CAUSE",
        level=KillSwitchLevel.PAUSE_ENTRIES,
        account_refs=(SESSION,),
    )
    protected = world.opens()
    ticket = world.opens(stop_loss=None)
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1} and [one.ticket for one in world.broker.positions()] == [protected]
    assert asked > 0 and service.intents.asked == asked and service.state is XmState.EXITS_ONLY
