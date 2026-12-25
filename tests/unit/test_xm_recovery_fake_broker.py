"""Le programme XM meurt, se fige ou perd sa base, puis reprend : jamais deux fermetures d'une position (ADR 0058, § 7
et 12).

``World`` survit : le courtier factice, ce que la base garde (bail, commandes signées, leurs états, carnet des sorties)
et le temps. ``Program`` est un lancement du service : tout ce qu'il sait meurt avec lui. Une mort est un ``Cut``, que
rien n'attrape ; une base perdue ou trop lente est l'erreur que la vraie base donnerait.

Vrais : la boucle, ses étapes, les sorties et leurs règles, le carnet, l'émetteur signé, la passerelle, le répartiteur,
la préparation, la relecture des réponses et le courtier factice. **Fictifs : la base**, tenue en mémoire avec les refus
de ``tia.move_command`` qui regardent le bail et l'échéance, les transactions du compte, le registre et chaque contrôle
d'entrée. Résultat ``SIMULATED``, qui ne mesure rien.

**Pas prouvé ici** : ce que PostgreSQL garde d'une transaction coupée, dont l'issue d'une entrée écrite avec son numéro
(essais ``integration`` de la partie A) ; les transactions du compte ; le démarrage du service, avec la même clé ou une
clé changée ; le quota partagé, qui vit en base.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from functools import partial
from pathlib import Path as FsPath
from typing import Any, cast
from uuid import UUID

import pytest
from sqlalchemy import Engine
from structlog.testing import capture_logs

from tests.control_path_support import MAGIC, OPENED, PREPARATION, RING, Journal, Path
from tests.control_service_support import A
from tests.fake_broker_support import GOLD, SERVER, START
from tests.modification_support import no_previous_modification
from tests.mt5_support import AuditTrail
from tests.unit.test_control_exit_issuance import MemoryEngine, MemoryStore
from tests.unit.test_control_service_emergency_exits import Stops, stop
from tests.unit.test_control_service_weekend_fake_broker import BINDING
from tests.unit.test_runtime_command_journal import States
from tests.unit.test_runtime_xm_exits import Cancels, entry_of
from tests.unit.test_runtime_xm_failures import CUT, STATEMENT_CUT, caused
from traderia.control import exit_issuance
from traderia.control.commands import CommandSettings
from traderia.control.exit_book import CommandIssued, ExitEvent, ExitOpened, ExitStoreError, MemoryExitDutyStore
from traderia.control.exit_issuance import ExitIssuer
from traderia.control.exit_store_pg import decode, encode
from traderia.control.exits import CommandReading
from traderia.control.proof_schedule import ProofSchedule
from traderia.control.risk.rules import RiskSettings
from traderia.control.unprotected import EntryRecord
from traderia.control_service.base_outage import BaseOutage
from traderia.control_service.emergency_exits import EmergencyExits
from traderia.control_service.exit_alerts import ExitAlerts, WaitCause
from traderia.control_service.exit_recovery import ExitRecovery, RecoveryPhase
from traderia.control_service.loop import Intake
from traderia.control_service.mandate_exits import MandateExits
from traderia.control_service.stop_exits import StopExits
from traderia.control_service.unproven_outcomes import NUMBERLESS_HELD, NUMBERLESS_OVER, UnprovenOutcomes
from traderia.control_service.xm_loop import Halt, XmAccountLoop, XmLoopSettings, XmState
from traderia.core.contracts import KillSwitchLevel, KillSwitchState, ManagementCommand, SymbolSpec, TradingMode
from traderia.core.contracts.enums import CommandStatus, Side
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import (
    BrokerAccountInfo,
    BrokerOrder,
    BrokerOutcomeUnknownError,
    BrokerPosition,
    BrokerRequest,
    BrokerTerminalInfo,
    BrokerTradeResult,
)
from traderia.mt5 import translate
from traderia.mt5.command_checks import CommandVerifier
from traderia.mt5.dispatch import Call, Command, Dispatcher
from traderia.mt5.gateway import AccountGateway
from traderia.mt5.missing_numbers import NumberSearch
from traderia.mt5.prepare import prepare_request
from traderia.mt5.reconcile import OutstandingBook
from traderia.mt5.xm_settling import XmOutcomes, XmQueries
from traderia.runtime.exit_sending import BookNoter, SignedExitSender
from traderia.runtime.held_positions import ReadPosition
from traderia.runtime.opening_wait import OpeningWait
from traderia.runtime.xm_checks import EntryCheck, EntryChecks
from traderia.runtime.xm_exits import ExitParts, XmExits
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_reading import AccountReader
from traderia.runtime.xm_sending import BrokerAnswers, XmSend
from traderia.runtime.xm_steps import XmAccountSteps, XmStepParts
from traderia.storage.audit import AuditLog
from traderia.storage.db.budget import LeaseError
from traderia.storage.db.command_journal import (
    CommandJournalError,
    CommandMoveRefusedError,
    MoveRefusal,
    nothing_was_written,
)
from traderia.storage.db.records import payload_of

pytestmark = pytest.mark.unit

S = CommandStatus
PASS = 2  # secondes entre deux passages
ENOUGH = 60  # passages : une commande échue (30 s), son balayage (30 s), puis l'absence prouvée deux fois (10 s)
SILENCE = timedelta(seconds=30)  # du bail, avant qu'un autre programme le prenne (migration 0007)
LATE = timedelta(seconds=90)  # une exécution tardive : après deux reprises, et quelques passages encore


class Cut(BaseException):
    """Le programme meurt ici : rien de ce qui suit n'est écrit ni envoyé."""


class Fault(StrEnum):
    KILLED = "programme-mort"
    BASE_LOST = "base-perdue"  # jusqu'à ce que l'essai la rende
    TOO_SLOW = "ecriture-refusee"  # la base annule celle-là, et répond toujours
    FROZEN = "programme-fige"  # ``World.meanwhile`` se passe, puis il se réveille


class Moment(StrEnum):
    """Où cela arrive, sur le chemin d'une fermeture."""

    DECIDED = "sortie-inscrite"
    STORED = "signature-validee-sans-reponse"
    SIGNED = "signee-pas-notee-au-carnet"
    BEFORE_SENDING = "avant-j-envoie"
    AFTER_SENDING = "apres-j-envoie-avant-l-envoi"
    EXECUTED = "executee-sans-reponse"
    ANSWERED = "avant-d-ecrire-la-reponse"
    WRITTEN = "reponse-ecrite"
    DECLARED = "reprise-issue-inconnue-ecrite"
    SETTLING = "reprise-avant-d-ecrire-l-issue"
    SETTLED = "reprise-issue-ecrite"


CLOSING = tuple(Moment)[:8]
WRITES: dict[tuple[CommandStatus, CommandStatus], tuple[Moment | None, Moment | None]] = {
    (S.PENDING, S.SENDING): (Moment.BEFORE_SENDING, Moment.AFTER_SENDING),
    (S.SENDING, S.FILLED): (Moment.ANSWERED, Moment.WRITTEN),
    (S.SENDING, S.UNKNOWN): (None, Moment.DECLARED),
    (S.UNKNOWN, S.FILLED): (Moment.SETTLING, Moment.SETTLED),
}
"""Juste avant, et juste après, chaque écriture du journal des commandes."""


@dataclass
class HeldLease:
    """La ligne du bail."""

    generation: int
    beaten_at: datetime


class World:
    """Ce qui survit au programme."""

    def __init__(self, tmp_path: FsPath) -> None:
        self.path = Path()
        self.broker, self.clock = self.path.broker, self.path.clock
        self.audit = AuditLog(tmp_path / "audit.jsonl", self.clock, actor="control")
        self.faults: dict[Moment, Fault] = {}  # prévues ; chacune n'a lieu qu'une fois
        self.meanwhile: dict[Moment, Callable[[], None]] = {}  # ce qui se passe pendant chaque gel
        self.base_lost = False
        self.lease: HeldLease | None = None
        self.moves: dict[UUID, CommandReading] = {}
        self.commands: dict[UUID, Command] = {}
        self.signed = SignedInBase(self)
        self.book = BookInBase(self)
        self.entries: list[EntryRecord] = []
        self.late = False  # le courtier reçoit la demande, ne répond pas, et l'exécute après ``LATE``
        self.in_flight: list[tuple[datetime, BrokerRequest]] = []
        self.requests: list[BrokerRequest] = []  # parties vers le courtier
        self.events: list[str] = []  # dans l'ordre : lectures attestées et envois
        self.offered: list[bool] = []  # à chaque entrée permise : le compte était-il réglé ?
        self.quote()

    # --- pannes

    def at(self, moment: Moment | None, kind: Callable[[str], Exception] = CommandJournalError) -> None:
        if moment is None or moment not in self.faults:
            return
        fault = self.faults.pop(moment)
        if fault is Fault.KILLED:
            raise Cut(moment)
        if fault is Fault.TOO_SLOW:
            raise caused(kind("délai"), STATEMENT_CUT)
        if fault is Fault.FROZEN:
            self.meanwhile[moment]()
        self.base_lost = self.base_lost or fault is Fault.BASE_LOST

    def ask(self, kind: Callable[[str], Exception] = CommandJournalError) -> None:
        """Toute lecture ou écriture de la base passe par ici."""
        if self.base_lost:
            raise caused(kind("liaison"), CUT)

    # --- marché et compte

    def wait(self, seconds: float) -> None:
        self.clock.advance(seconds)
        self.quote()

    def later(self) -> None:
        self.wait(PASS)
        now = self.clock.now()
        ready = [request for at, request in self.in_flight if at <= now]
        self.in_flight = [(at, request) for at, request in self.in_flight if at > now]
        for request in ready:
            self.broker.send(request)

    def quote(self) -> None:
        self.broker.push_tick(GOLD, Decimal("2000.00"), Decimal("2000.20"))

    def hold(self) -> int:
        """Une position du programme dont le stop manque : deux lectures, et elle est à fermer."""
        ticket = self.broker.inject_position(
            GOLD, Side.BUY, Decimal("0.01"), magic=MAGIC, comment=order_comment(uuid7())
        )
        [held] = [one for one in self.broker.positions() if one.ticket == ticket]
        self.entries.append(entry_of(held))
        return ticket

    def known_entries(self) -> list[EntryRecord]:
        self.ask()
        return self.entries

    def transmit(self, request: BrokerRequest) -> BrokerTradeResult:
        self.events.append("envoi")
        self.requests.append(request)
        if self.late:
            self.in_flight.append((self.clock.now() + LATE, request))
            self.at(Moment.EXECUTED)
            raise BrokerOutcomeUnknownError("aucune réponse")
        result = self.broker.send(request)
        self.at(Moment.EXECUTED)
        return result

    def spec(self, symbol: str) -> SymbolSpec:
        return translate.symbol_spec(
            self.broker.symbol_info(symbol),
            server=SERVER,
            captured_at=self.clock.now(),
            source=self.broker,
            mode=TradingMode.DEMO,
            account_ref=A,
        )

    # --- ce que l'essai en voit

    def held(self) -> frozenset[int]:
        return frozenset(one.ticket for one in self.broker.positions())

    def closes(self) -> Counter[int | None]:
        """Envois par position, exécutés ou non."""
        return Counter(request.position_ticket for request in self.requests)

    def unsettled(self) -> dict[UUID, CommandStatus | None]:
        return {key: one.status for key, one in self.moves.items() if one.status in (S.SENDING, S.UNKNOWN)}


class Lease:
    """Le bail vu d'un programme, selon la règle de la base : un détenteur, un numéro de prise, 30 s de silence."""

    def __init__(self, world: World) -> None:
        self._world = world
        self.generation: int | None = None
        self.taken = False

    def acquire(self) -> int:
        self._world.ask(LeaseError)
        held, now = self._world.lease, self._world.clock.now()
        if held is not None and now - held.beaten_at < SILENCE:
            raise LeaseError("tenu par un autre programme")
        self.generation = 1 if held is None else held.generation + 1
        self._world.lease = HeldLease(self.generation, now)
        return self.generation

    def heartbeat(self) -> None:
        self._world.ask(LeaseError)
        held = self.held()
        if held is None:
            self.taken = True
            raise LeaseError("pris par un autre programme")
        held.beaten_at = self._world.clock.now()

    def held(self) -> HeldLease | None:
        row = self._world.lease
        return row if row is not None and row.generation == self.generation else None

    def token(self) -> int:
        if self.generation is None:
            raise LeaseError("bail non pris")
        return self.generation


class CommandsInBase(Journal):
    """Le journal d'un programme, sous son bail, et chaque instant où il peut s'arrêter autour d'une écriture. Les états
    et les commandes sont ceux de la base."""

    def __init__(self, world: World, lease: Lease) -> None:
        super().__init__(world.clock)
        self._world, self._lease = world, lease
        self.moves = world.moves

    def command(self, command_id: UUID) -> Command | None:
        self._world.ask()
        return self._world.commands.get(command_id)

    def reading(self, command_id: UUID) -> CommandReading | None:
        self._world.ask()
        return self.moves.get(command_id)

    def status(self, command_id: UUID) -> CommandStatus | None:
        self._world.ask()
        return super().status(command_id)

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str) -> None:
        first, last = WRITES.get((before, after), (None, None))
        self._world.at(first)
        self._world.ask()
        refusal = self._refusal(command_id, after)
        if refusal is not None:
            raise CommandMoveRefusedError(refusal)
        super().move(command_id, before, after, reason)
        self._world.at(last)
        self._world.ask()  # écrite, et la réponse de la base s'est perdue

    def _refusal(self, command_id: UUID, after: CommandStatus) -> MoveRefusal | None:
        """Ce que ``tia.move_command`` refuse, dans son ordre : le bail, puis l'échéance."""
        held, now = self._lease.held(), self._world.clock.now()
        if held is None:
            return MoveRefusal.LEASE_NOT_HELD
        if after is S.SENDING and now - held.beaten_at >= SILENCE:
            return MoveRefusal.LEASE_STALE
        if after is S.SENDING and now >= self._world.commands[command_id].expires_at:
            return MoveRefusal.EXPIRED
        return None

    def unsettled(self, account_ref: str) -> dict[UUID, CommandStatus | None]:
        assert account_ref == A
        self._world.ask()
        return self._world.unsettled()

    def expire_overdue(self, account_ref: str, now: datetime) -> tuple[UUID, ...]:
        assert account_ref == A
        self._world.ask()
        overdue = tuple(
            key
            for key, one in self.moves.items()
            if one.status is S.PENDING and self._world.commands[key].expires_at <= now
        )
        for key in overdue:
            self.move(key, S.PENDING, S.EXPIRED, "échue")
        return overdue


class SigningTransactions(MemoryEngine):
    """La transaction qui signe et enregistre une commande."""

    def __init__(self, world: World) -> None:
        super().__init__([])
        self._world = world

    @contextmanager
    def begin(self) -> Iterator[object]:
        with super().begin() as connection:
            yield connection
        self._world.at(Moment.STORED)
        if self._world.base_lost:  # validée, et la réponse s'est perdue
            raise CUT


class SignedInBase(MemoryStore):
    """Les commandes signées, relues depuis leur texte. Le premier état s'écrit avec elles, comme dans la vraie base."""

    def __init__(self, world: World) -> None:
        super().__init__([])
        self._world = world

    def put(self, item: Any, *, connection: Any) -> None:
        self._world.ask()
        payload, _sha = payload_of(item)
        reread = type(item).model_validate(json.loads(payload))
        RING.verify(reread)
        super().put(reread, connection=connection)
        self._world.commands[reread.command_id] = reread
        self._world.moves[reread.command_id] = CommandReading(status=S.PENDING, at=self._world.clock.now(), reason="")

    def position_closes(
        self, account_ref: str, position_ticket: int, *, connection: Any
    ) -> tuple[ManagementCommand, ...]:
        self._world.ask()
        return super().position_closes(account_ref, position_ticket, connection=connection)


class BookInBase(MemoryExitDutyStore):
    """Le carnet des sorties, relu depuis son texte."""

    def __init__(self, world: World) -> None:
        super().__init__()
        self._world = world

    def append(self, event: ExitEvent) -> int:
        if isinstance(event, CommandIssued):
            self._world.at(Moment.SIGNED, ExitStoreError)
        self._world.ask(ExitStoreError)
        number = super().append(event)
        if isinstance(event, ExitOpened):
            self._world.at(Moment.DECIDED, ExitStoreError)
            self._world.ask(ExitStoreError)
        return number

    def read_after(self, after: int) -> tuple[tuple[int, ExitEvent], ...]:
        self._world.ask(ExitStoreError)
        return tuple(
            (number, decode(*encode(event), event_id=event.event_id)) for number, event in super().read_after(after)
        )


class Attested:
    account_ref = A


class Terminal:
    """Le courtier factice, avec l'attestation que le vrai connecteur ajoute à ses lectures."""

    session_epoch = 1

    def __init__(self, world: World) -> None:
        self._world = world

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        self._world.events.append("positions")
        return self._world.broker.positions(symbol=symbol, magic=magic, comment=comment)

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        return self._world.broker.open_orders(symbol=symbol, magic=magic, comment=comment)

    def terminal_info(self) -> BrokerTerminalInfo:
        return self._world.broker.terminal_info()

    def account_info(self) -> BrokerAccountInfo:
        return self._world.broker.account_info()

    def attest(self, epoch: int) -> Attested:
        assert epoch == self.session_epoch
        return Attested()


class Intents:
    """La file des intentions. Demander la première, c'est permettre une entrée."""

    def __init__(self, world: World) -> None:
        self._world = world

    def take(self) -> Intake:
        world = self._world
        world.offered.append(not world.held() and not world.unsettled())
        return Intake.EMPTY


class NothingMissing:
    """Les numéros d'ordre des entrées : aucun ne manque ici."""

    def run(self) -> NumberSearch:
        return NumberSearch(left=frozenset(), whole=True)


class NoProof:
    """L'origine d'une position inconnue : rien à prouver, aucun numéro ne change ici."""

    def prove(self) -> bool:
        return False


class Program:
    """Un lancement du service."""

    def __init__(self, world: World) -> None:
        self.world = world
        clock = world.clock
        lease = Lease(world)
        journal = CommandsInBase(world, lease)
        failures = XmFailures(account_ref=A, lease_taken=lambda: lease.taken)
        checks = EntryChecks({check: self.agreed for check in EntryCheck}, account_ref=A, failures=failures)
        recovery = ExitRecovery(world.book, clock, accounts=frozenset({A}))
        self.gateway = AccountGateway(
            journal,
            account_ref=A,
            reread=self.reread,
            book_open=lambda ref: recovery.phase(ref) is RecoveryPhase.OPEN,
            entry_gate=checks,
            nothing_written=nothing_was_written,
            clock=clock,
        )
        answers = BrokerAnswers(self.prepare)
        dispatcher = Dispatcher(
            journal=self.gateway,
            verify=CommandVerifier(
                keyring=RING,
                expected=world.path.config,
                account_info=world.broker.account_info,
                terminal_info=world.broker.terminal_info,
            ),
            prepare=answers.prepare,
            entry_doubts=self.gateway.entry_doubts,
            stop_move_unknown=lambda ticket: False,
            stop_state=lambda ref: KillSwitchState(level=KillSwitchLevel.NONE, since=OPENED),
            clock=clock,
            modifications=no_previous_modification(),
        )
        alerts = ExitAlerts(A, unconfirmed=lambda: recovery.unconfirmed(A), clock=clock, monotonic=self.monotonic)
        send = XmSend(
            dispatcher.dispatch,
            account_ref=A,
            held_here=answers.held_here,
            sending=self.sending,
            failures=failures,
        )
        sender = SignedExitSender(
            account_ref=A,
            recovery=recovery,
            broker=world.broker,
            spec=world.spec,
            issuer=ExitIssuer(
                cast(Engine, SigningTransactions(world)),
                audit=world.audit,
                book=BookNoter(recovery),
                read=journal.reading,
                keyring=RING,
                binding=BINDING,
                settings=CommandSettings(),
            ),
            send=send.close,
            read=journal.reading,
            clock=clock,
            alerts=alerts,
        )
        self.exits = XmExits(
            ExitParts(
                recovery=recovery,
                reader=AccountReader(
                    Terminal(world),
                    account_ref=A,
                    lease=lease.token,
                    entries=world.known_entries,
                    clock=clock,
                    monotonic=self.monotonic,
                    failures=failures,
                ),
                sender=sender,
                cancels=Cancels(),
                emergency=EmergencyExits(
                    recovery,
                    account_ref=A,
                    stops=Stops(),
                    copied=lambda _ref: stop(),
                    close_by_ticket_proven=True,
                    monotonic=self.monotonic,
                ),
                stops=StopExits(recovery, account_ref=A, magic=MAGIC, monotonic=self.monotonic),
                mandate=MandateExits(
                    recovery,
                    account_ref=A,
                    magic=MAGIC,
                    mandate=lambda: world.path.settings.mandate,
                    settings=RiskSettings(),
                    clock=clock,
                ),
                held=lambda positions: [
                    ReadPosition(position_ticket=one.ticket, magic=one.magic, opened_at=START) for one in positions
                ],
                server_offset=lambda: 0,
                hedging=lambda: True,
                origins=NoProof(),
                alerts=alerts,
                opening=OpeningWait(lambda _symbol: False),  # aucun horaire n'est sûr : rien n'attend l'ouverture
                outage=BaseOutage(
                    A,
                    lock=tuple,
                    guardian_qualified=True,
                    market_closed=lambda: False,
                    weekend_ahead=lambda: False,
                    monotonic=self.monotonic,
                ),
                failures=failures,
            ),
            account_ref=A,
            magic=MAGIC,
        )
        outcomes = XmOutcomes(
            account_ref=A,
            unsettled=journal.unsettled,
            status=journal.status,
            command=journal.command,
            query=XmQueries(
                numbers_before=lambda _ids: {},
                recorded=lambda _ref, _numbers: frozenset(),
                server_offset=lambda: 0,
                clock_skew=timedelta(seconds=5),
            ),
            settle=dispatcher.settle,
            broker=world.broker,
            outstanding=OutstandingBook(AuditTrail()),
            schedule=ProofSchedule(self.monotonic),
            clock=clock,
        )
        steps = XmAccountSteps(
            XmStepParts(
                lease=lease,
                verify_account=lambda: None,
                gateway=self.gateway,
                sweep=lambda: journal.expire_overdue(A, clock.now()),
                book=recovery.rebuild,
                mandate=self.done,
                exits=self.exits,
                numbers=NothingMissing(),
                outcomes=outcomes,
                unproven=UnprovenOutcomes(account_ref=A, monotonic=self.monotonic),
                numberless=UnprovenOutcomes(
                    account_ref=A, monotonic=self.monotonic, held=NUMBERLESS_HELD, over=NUMBERLESS_OVER
                ),
                brief=nullcontext,
                register=self.done,
                market=self.done,
                integrity=self.done,
                checks=checks,
                intents=Intents(world),
                snapshot=self.done,
                beat=lambda _state: True,
                states=States(),
                failures=failures,
            ),
            account_ref=A,
        )
        self.loop = XmAccountLoop(
            steps,
            account_ref=A,
            settings=XmLoopSettings(
                sweep_period=timedelta(seconds=30),
                set_aside_retry=timedelta(seconds=60),
                integrity_period=timedelta(seconds=300),
                max_intents_per_pass=1,
            ),
            clock=clock,
            monotonic=self.monotonic,
        )

    # --- les pièces fictives

    @staticmethod
    def agreed() -> tuple[str, ...]:
        return ()

    @staticmethod
    def done() -> bool:
        return True

    def monotonic(self) -> float:
        return self.world.clock.now().timestamp()

    def sending(self) -> None:  # les sorties se construisent après l'envoi
        self.exits.sending()

    def reread(self) -> None:
        self.world.broker.positions()
        self.world.broker.open_orders()

    def prepare(self, command: Command) -> Call:
        readings = self.world.path.readings(command, self.world.broker)
        return partial(self.world.transmit, prepare_request(command, readings, PREPARATION))

    # --- les gestes

    def run(self, passes: int) -> bool:
        """``False`` : le programme est mort en route."""
        for _ in range(passes):
            self.world.later()
            try:
                self.loop.run_once()
            except Cut:
                return False
        return True

    def until(self, happened: Callable[[], bool]) -> bool:
        """Des passages jusque-là. ``False`` : le programme en est mort."""
        alive = True
        for _ in range(ENOUGH):
            alive = self.run(1)
            if happened():
                break
        assert happened()
        return alive

    def until_it_fails(self) -> bool:
        """Jusqu'à la dernière panne prévue."""
        return self.until(lambda: not self.world.faults)

    @property
    def state(self) -> XmState:
        return self.loop.view.state


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> World:
    built = World(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    return built


def restarted(world: World) -> Program:
    """Un programme neuf, après le silence qui libère le bail du précédent."""
    world.clock.advance(SILENCE.total_seconds())
    return Program(world)


def interrupted(world: World, moment: Moment, fault: Fault) -> Program:
    """Un programme arrêté à cet instant, puis celui qui continue : un neuf, ou le même quand sa base revient."""
    world.faults = {moment: fault}
    program = Program(world)
    if fault is Fault.KILLED:
        assert not program.until_it_fails()
        return restarted(world)
    assert program.until_it_fails() and world.base_lost
    sent = len(world.requests)
    assert program.run(5) and program.state is XmState.BASE_LOST
    assert len(world.requests) == sent  # base coupée : aucun envoi
    world.base_lost = False
    return program


def closed_once(world: World, program: Program, ticket: int) -> None:
    assert world.closes() == {ticket: 1} and world.held() == frozenset()
    assert world.unsettled() == {} and program.state is XmState.OPEN
    assert world.offered and all(world.offered)  # aucune entrée avant la fin de la sortie


def left_in_doubt(world: World, program: Program, ticket: int) -> None:
    """Rien ne dit si la fermeture est partie : aucune autre ne part, et les entrées restent fermées."""
    assert world.requests == [] and world.held() == {ticket}
    assert list(world.unsettled().values()) == [S.UNKNOWN]
    assert program.state is XmState.EXITS_ONLY and world.offered == []


# --- un seul arrêt ----------------------------------------------------------------------------------------------------


def test_without_any_stop_the_position_is_closed_once(world: World) -> None:
    """Le banc lui-même : la règle du stop absent ferme, puis les entrées s'ouvrent."""
    ticket, program = world.hold(), Program(world)
    assert program.run(ENOUGH)
    closed_once(world, program, ticket)


@pytest.mark.parametrize(
    ("moment", "fault"),
    [(moment, Fault.KILLED) for moment in CLOSING if moment is not Moment.AFTER_SENDING]
    + [(moment, Fault.BASE_LOST) for moment in CLOSING if moment not in (Moment.AFTER_SENDING, Moment.EXECUTED)],
)
def test_the_position_is_closed_exactly_once(world: World, moment: Moment, fault: Fault) -> None:
    """La base n'intervient pas entre l'exécution et la réponse : elle ne peut pas s'y perdre."""
    ticket = world.hold()
    program = interrupted(world, moment, fault)
    world.events.clear()
    assert program.run(ENOUGH)
    assert world.events[0] == "positions"  # relues avant tout envoi
    closed_once(world, program, ticket)


@pytest.mark.parametrize("fault", [Fault.KILLED, Fault.BASE_LOST])
def test_a_departure_nothing_proves_is_never_sent_again(world: World, fault: Fault) -> None:
    """« J'envoie » est écrit, et rien n'est parti. Personne ne peut le savoir : le propriétaire est alerté."""
    ticket = world.hold()
    program = interrupted(world, Moment.AFTER_SENDING, fault)
    with capture_logs() as logs:
        assert program.run(ENOUGH)
    left_in_doubt(world, program, ticket)
    alerts = [log for log in logs if log["event"] == "exit_alert.overdue"]
    assert alerts and {log["cause"] for log in alerts} == {WaitCause.PREVIOUS_UNSETTLED.value}
    assert {log["log_level"] for log in alerts} == {"critical"}


def test_a_departure_the_exit_book_ignores_is_never_sent_again(world: World) -> None:
    """Le carnet refuse la note, la commande part quand même : c'est voulu. Le programme meurt alors. Le carnet ne
    connaît aucune fermeture ; seul l'émetteur, qui relit les commandes signées, empêche la seconde."""
    ticket = world.hold()
    world.faults = {Moment.SIGNED: Fault.TOO_SLOW, Moment.AFTER_SENDING: Fault.KILLED}
    assert not Program(world).until_it_fails()
    assert not any(isinstance(event, CommandIssued) for event in world.book.events())
    program = restarted(world)
    assert program.run(ENOUGH)
    left_in_doubt(world, program, ticket)
    assert len(world.commands) == 1


@pytest.mark.parametrize("deaths", [0, 1, 2], ids=["sans-reponse", "une-mort", "deux-morts"])
def test_a_close_executed_late_is_never_sent_twice(world: World, deaths: int) -> None:
    """L'ordre est parti, et la position reste visible : c'est là qu'une seconde fermeture ouvrirait l'inverse."""
    ticket, program = world.hold(), Program(world)
    world.late = True
    for moment in (Moment.EXECUTED, Moment.DECLARED)[:deaths]:
        world.faults = {moment: Fault.KILLED}
        assert not program.until_it_fails()
        program = restarted(world)
    if not deaths:
        assert program.until(lambda: bool(world.requests))
    assert program.run(5)
    assert world.held() == {ticket} and world.closes() == {ticket: 1}
    assert len(world.commands) == 1 and world.offered == []
    assert program.run(ENOUGH)
    closed_once(world, program, ticket)


@pytest.mark.parametrize("moment", [Moment.BEFORE_SENDING, Moment.ANSWERED])
def test_a_refused_write_closes_the_gateway_until_the_next_pass(world: World, moment: Moment) -> None:
    """Base trop lente pour cette écriture, liaison intacte : la reprise ne recommence pas. La passerelle se ferme
    seule, puis se reconstruit, et relit ce qui était en route."""
    ticket, program = world.hold(), Program(world)
    world.faults = {moment: Fault.TOO_SLOW}
    assert program.until_it_fails()
    assert not program.gateway.exits_open and program.state is not XmState.BASE_LOST
    assert program.run(1) and program.gateway.exits_open
    assert program.run(ENOUGH)
    closed_once(world, program, ticket)


# --- plusieurs positions ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("moment", [Moment.AFTER_SENDING, Moment.EXECUTED, Moment.ANSWERED])
def test_a_close_on_its_way_never_holds_the_two_others(world: World, moment: Moment) -> None:
    tickets = {world.hold() for _ in range(3)}
    program = interrupted(world, moment, Fault.KILLED)
    [first] = {command.position_ticket for command in world.signed.stored}
    assert program.run(1)
    assert {request.position_ticket for request in world.requests} >= tickets - {first}  # dès le premier passage
    assert world.held() <= {first}
    assert program.run(ENOUGH)
    stuck = moment is Moment.AFTER_SENDING
    assert world.held() == ({first} if stuck else frozenset())
    assert world.closes() == dict.fromkeys(tickets - {first} if stuck else tickets, 1)
    assert bool(world.offered) is not stuck and all(world.offered)


# --- deux programmes, un seul bail ------------------------------------------------------------------------------------


def test_a_program_restarted_at_once_waits_for_the_lease(world: World) -> None:
    ticket = world.hold()
    world.faults = {Moment.DECIDED: Fault.KILLED}
    assert not Program(world).until_it_fails()
    world.events.clear()
    program = Program(world)
    assert program.run(10) and program.state is XmState.STARTING
    assert world.events == []  # ni lecture, ni envoi : le bail du mort n'a pas fini son silence
    assert program.run(ENOUGH)
    closed_once(world, program, ticket)


@pytest.mark.parametrize("moment", [None, Moment.BEFORE_SENDING, Moment.AFTER_SENDING])
def test_a_frozen_program_that_wakes_up_sends_nothing(world: World, moment: Moment | None) -> None:
    """Figé entre deux passages, ou au moment d'envoyer. Un autre prend le bail et finit ; le premier se réveille."""
    ticket, former = world.hold(), Program(world)
    successors: list[Program] = []

    def meanwhile() -> None:
        successors.append(restarted(world))
        assert successors[0].run(ENOUGH)

    if moment is None:
        assert former.run(1)
        meanwhile()
        world.events.clear()
        assert former.run(1) and world.events == []
    else:
        world.faults, world.meanwhile = {moment: Fault.FROZEN}, {moment: meanwhile}
        assert former.until_it_fails()
    ended = former.loop.view.ended
    assert ended is not None and ended.halt is Halt.LEASE_TAKEN
    [successor] = successors
    assert successor.run(1)
    if moment is Moment.AFTER_SENDING:
        left_in_doubt(world, successor, ticket)
    else:
        closed_once(world, successor, ticket)


def slowed(world: World, moment: Moment, meanwhile: Callable[[], None]) -> Program:
    """Un passage lent : 10 s avant de signer, puis 20 s à cet instant. Le bail est alors libre, et la commande vaut
    encore : seul le bail peut retenir l'envoi."""

    def held_up() -> None:
        world.wait(20)
        [command] = world.commands.values()
        assert command.expires_at > world.clock.now() + timedelta(seconds=PASS)
        meanwhile()

    world.faults = {Moment.DECIDED: Fault.FROZEN, moment: Fault.FROZEN}
    world.meanwhile = {Moment.DECIDED: lambda: world.wait(10), moment: held_up}
    program = Program(world)
    assert program.until_it_fails()
    return program


def test_a_silent_lease_alone_holds_a_close(world: World) -> None:
    """Personne n'a pris le bail. Le journal refuse « j'envoie », et la passerelle se ferme ; au passage suivant, le
    battement rend le bail."""
    ticket = world.hold()
    program = slowed(world, Moment.BEFORE_SENDING, lambda: None)
    assert world.requests == [] and [one.status for one in world.moves.values()] == [S.PENDING]
    assert program.loop.view.ended is None and not program.gateway.exits_open
    assert program.run(1) and program.gateway.exits_open
    assert program.run(ENOUGH)
    closed_once(world, program, ticket)


@pytest.mark.parametrize(("moment", "sent"), [(Moment.BEFORE_SENDING, 0), (Moment.AFTER_SENDING, 1)])
def test_a_lease_taken_by_another_never_gives_two_closes(world: World, moment: Moment, sent: int) -> None:
    """Le successeur n'a fait qu'un passage quand l'ancien se réveille. Avant « j'envoie », le journal le refuse. Après,
    rien ne relit le bail dans ce banc : l'envoi part, sous un « j'envoie » que le successeur a déjà vu. Aucun autre ne
    le suit."""
    ticket, successors = world.hold(), list[Program]()

    def meanwhile() -> None:
        successors.append(Program(world))
        assert successors[0].run(1)

    former = slowed(world, moment, meanwhile)
    ended = former.loop.view.ended
    assert ended is not None and ended.halt is Halt.LEASE_TAKEN
    assert len(world.requests) == sent
    [successor] = successors
    assert successor.run(ENOUGH)
    closed_once(world, successor, ticket)


# --- deux arrêts de suite ---------------------------------------------------------------------------------------------

_NEW_CLOSE = CLOSING[1:]  # la sortie est déjà inscrite ; une nouvelle fermeture se signe
_FOUND = (Moment.DECLARED, Moment.SETTLING, Moment.SETTLED)
SECOND: dict[Moment, tuple[Moment, ...]] = {
    Moment.DECIDED: _NEW_CLOSE,
    Moment.STORED: _NEW_CLOSE,
    Moment.SIGNED: _NEW_CLOSE,
    Moment.BEFORE_SENDING: _NEW_CLOSE,
    Moment.AFTER_SENDING: (Moment.DECLARED,),
    Moment.EXECUTED: _FOUND,
    Moment.ANSWERED: _FOUND,
    Moment.WRITTEN: (),
}
"""Après une première mort, les instants que le second programme atteint. Les autres n'arrivent jamais."""


@pytest.mark.parametrize(("first", "second"), [(first, one) for first, seconds in SECOND.items() for one in seconds])
def test_two_deaths_in_a_row_never_give_two_closes(world: World, first: Moment, second: Moment) -> None:
    """Fermée une fois, ou laissée ouverte parce que rien ne prouve ce qui est parti : jamais autre chose."""
    ticket = world.hold()
    program = interrupted(world, first, Fault.KILLED)
    world.faults = {second: Fault.KILLED}
    assert not program.until_it_fails()  # la seconde mort a bien lieu
    last = restarted(world)
    assert last.run(ENOUGH)
    if Moment.AFTER_SENDING in (first, second):
        left_in_doubt(world, last, ticket)
    else:
        closed_once(world, last, ticket)
