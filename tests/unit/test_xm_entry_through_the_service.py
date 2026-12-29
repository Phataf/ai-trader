"""Une intention traverse le service XM assemblé, jusqu'au courtier factice (ADR 0058, § 8).

Vrais : tout ce que l'assemblage branche, la file des intentions, les faits lus avant de les réclamer, la signature,
l'audit, les preuves, la passerelle et le courtier factice. **Fictifs : la base**, en mémoire avec ses refus, et **le
juge**, qui lit ses faits puis accepte : ses propres règles sont essayées ailleurs. Résultat ``SIMULATED``, qui ne
mesure rien et ne dit rien d'un compte XM.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path as FsPath
from typing import Any, cast
from uuid import UUID

import pytest
from sqlalchemy import Engine

from tests.control_path_support import MAGIC, RING
from tests.control_service_support import A
from tests.entry_proof_support import MemoryOutcomes
from tests.factories import command, intent, symbol_spec
from tests.fake_broker_support import FX, fx_symbol
from tests.simulated_service_support import ROOT
from tests.simulation_support import SESSION, session_mandate
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import compliance
from tests.unit.test_control_refused_decisions import MemoryStore
from tests.unit.test_runtime_entry_sending import Queue
from tests.unit.test_xm_assembly import (
    ENOUGH,
    STOP,
    Commands,
    Sent,
    Service,
    SessionLease,
    SessionWorld,
    of_the_session,
    sent,
)
from tests.unit.test_xm_connection import ACCOUNT, FAKE
from tests.unit.test_xm_recovery_fake_broker import CommandsInBase
from tests.xm_entry_support import LookedQueue
from traderia.config.xm_entries import load_xm_entries
from traderia.control import exit_issuance, issuance
from traderia.control.commands import AccountBinding, CommandSettings
from traderia.control.exits import CommandReading
from traderia.control.risk.rules import RiskSettings
from traderia.control_service.judge import EntryJudge
from traderia.control_service.outcomes import Judged, Judgement, JudgementLog, NotJudged, NotJudgedCode
from traderia.control_service.ports import BrokerFacts
from traderia.control_service.xm_loop import XmState
from traderia.control_service.xm_symbol_turns import SymbolTurns
from traderia.core.contracts import ExecutionReport, HoldingRules, OrderCommand, TradeIntent, TradingMode
from traderia.core.contracts.enums import CommandStatus, ExecutionMode, KillSwitchLevel, KillSwitchOrigin
from traderia.core.ports import BrokerDisconnectedError, BrokerRequest, BrokerSymbolError, BrokerTick
from traderia.mt5.fake_broker import FakeBroker, LoseResponse
from traderia.mt5.prepare import PreparationRefusedError, prepare_request
from traderia.mt5.quota_patience import BRIEF
from traderia.runtime import xm_assembly
from traderia.runtime.xm_assembly import Awaited, ControlSide, EntryWay, ExecutionSide
from traderia.runtime.xm_checks import EntryCheck
from traderia.runtime.xm_facts import XmFacts
from traderia.runtime.xm_intents import EntryDesk, IntentSettings, IntentStores, Interruptions, XmIntents
from traderia.runtime.xm_next_intent import EntryFacts
from traderia.storage.db.command_journal import CommandState
from traderia.storage.db.entry_outcomes import EntryOutcome
from traderia.storage.db.signed_entries import SignedEntryRecord

__all__ = ["sent"]  # la même mesure des demandes parties que les autres essais de l'assemblage

pytestmark = pytest.mark.unit

S = CommandStatus
INSTANT, AT_MARKET = 1, 2  # SYMBOL_TRADE_EXECUTION_*
OPENING = 10  # passages : le service lancé, ses entrées ouvertes
JUDGED = 2  # passages : les faits du symbole, puis la passe et le jugement
SYMBOLS = (FX, "TESTFX3", "TESTFX4")
SETTINGS = load_xm_entries(ROOT / "config/ops/xm-entries.yaml")
LOT = Decimal("0.01")
BINDING = AccountBinding(
    account_ref=SESSION,
    mode=TradingMode.DEMO,
    expected_login=ACCOUNT.login,
    expected_server=ACCOUNT.server,
    magic=MAGIC,
)


class EntryStore(MemoryStore):
    """Les intentions, décisions et commandes d'entrée. Le premier état d'une commande s'écrit avec elle."""

    def __init__(self, world: EntryWorld) -> None:
        super().__init__()
        self._world = world

    def put(self, item: Any, *, connection: object) -> None:
        self._world.ask()
        super().put(item, connection=connection)
        if isinstance(item, OrderCommand):
            RING.verify(item)
            self._world.commands[item.command_id] = item
            self._world.moves[item.command_id] = CommandReading(status=S.PENDING, at=self._world.clock.now(), reason="")


class EntryWorld(SessionWorld):
    """Un compte de session dont le symbole s'exécute au prix demandé, ou pas du tout."""

    def __init__(self, tmp_path: FsPath) -> None:
        self.quoted: tuple[str, ...] = (FX,)  # le banc commun cote avant que ce courtier existe
        super().__init__(tmp_path)
        self.broker = FakeBroker(
            clock=self.clock,
            account=replace(FAKE, balance=Decimal(1000)),
            symbols=tuple(fx_symbol(name=name, execution_mode_raw=INSTANT) for name in SYMBOLS),
        )
        self.quoted = SYMBOLS
        self.quote()
        self.store = EntryStore(self)
        self.outcomes = MemoryOutcomes(self.store, self.audit, self.clock)
        self.queue = Queue()
        self.places: dict[UUID, int] = {}
        self.reports: dict[UUID, ExecutionReport] = {}
        self.before: dict[UUID, frozenset[int]] = {}

    def quote(self) -> None:
        for name in self.quoted:
            self.broker.push_tick(name, Decimal("1.10000"), Decimal("1.10010"))

    def executes(self, raw: int) -> None:
        self.broker.set_symbol(fx_symbol(execution_mode_raw=raw))

    def asks(self, symbol: str = FX) -> TradeIntent:
        """Une stratégie enregistre une intention, et la met dans la file."""
        now = self.clock.now()
        wanted = intent(
            account_ref=SESSION,
            symbol=symbol,
            stop_loss=STOP,
            take_profit=None,
            created_at=now,
            expires_at=now + timedelta(seconds=60),
        )
        self.store.rows[(TradeIntent, wanted.intent_id)] = wanted
        self.comes_back(wanted)
        return wanted

    def comes_back(self, wanted: TradeIntent) -> None:
        place = self.places.setdefault(wanted.intent_id, len(self.places) + 1)
        self.queue.ready.append(Queue.message(wanted, message_id=place))

    def entry_commands(self) -> list[OrderCommand]:
        return [one for one in self.commands.values() if isinstance(one, OrderCommand)]

    def status_of(self, wanted: TradeIntent) -> CommandStatus | None:
        """L'état de sa commande ; ``None`` : rien n'a été signé."""
        found = [one for one in self.entry_commands() if one.intent_id == wanted.intent_id]
        assert len(found) <= 1
        return self.moves[found[0].command_id].status if found else None

    def reason_of(self, wanted: TradeIntent) -> str:
        [command] = [one for one in self.entry_commands() if one.intent_id == wanted.intent_id]
        return self.moves[command.command_id].reason

    def code_of(self, wanted: TradeIntent) -> str:
        assert self.outcomes.of(wanted) is EntryOutcome.NOT_JUDGED
        [event] = [one for one in self.outcomes._log.events() if one.subject_id == str(wanted.intent_id)]
        return str(event.payload["code"])


class EntryStates(Commands):
    """Le journal relu, entrées de ces essais comprises."""

    def __init__(self, world: EntryWorld) -> None:
        super().__init__(world)
        self._entries_of = world

    def entries(self, account_ref: str) -> tuple[CommandState, ...]:
        ours = [self._now(one) for one in self._entries_of.entry_commands()]
        return (*super().entries(account_ref), *ours)

    def commands(self, account_ref: str) -> tuple[CommandState, ...]:
        entries = self.entries(account_ref)
        known = {one.command_id for one in entries}
        moved = self.states_of(self._entries_of.moves).values()
        return (*entries, *(one for one in moved if one.command_id not in known))

    def states_of(self, command_ids: Iterable[UUID], *, connection: Any = None) -> Mapping[UUID, CommandState]:
        read = super().states_of(command_ids, connection=connection)
        ours = {one.command_id: one for one in self._entries_of.entry_commands()}
        return {key: self._now(ours[key]) if key in ours else state for key, state in read.items()}

    def _now(self, command: OrderCommand) -> CommandState:
        reading = self._entries_of.moves[command.command_id]
        state = self._state(command.command_id, "order", reading.status, command.created_at, command.expires_at)
        return replace(state, noted_at=reading.at, reason=reading.reason)


class EntryJournal(CommandsInBase):
    """Le journal des commandes sous son bail ; le départ d'une entrée et son issue s'y écrivent avec leurs numéros."""

    def __init__(self, world: EntryWorld, lease: SessionLease) -> None:
        super().__init__(world, lease)
        self._base = world

    def unsettled(self, account_ref: str) -> dict[UUID, CommandStatus | None]:
        of_the_session(account_ref)
        return super().unsettled(A)

    def expire_overdue(self, account_ref: str, now: datetime) -> tuple[UUID, ...]:
        of_the_session(account_ref)
        return super().expire_overdue(A, now)

    def start_entry(self, command_id: UUID, reason: str, numbers_before: frozenset[int]) -> None:
        self.move(command_id, S.PENDING, S.SENDING, reason)
        self._base.before[command_id] = numbers_before

    def move_entry(
        self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str, report: ExecutionReport
    ) -> bool:
        self.move(command_id, before, after, reason)
        self._base.reports[command_id] = report
        return True

    def numbers_before(self, command_ids: Iterable[UUID]) -> Mapping[UUID, frozenset[int] | None]:
        self._base.ask()
        return {one: self._base.before[one] for one in command_ids if one in self._base.before}

    def executed_without_number(self) -> tuple[Any, ...]:
        self._base.ask()
        return ()

    def attach_number(self, report: ExecutionReport) -> bool:
        pytest.fail("aucun numéro à attacher")

    def last_stop_move(self, account_ref: str, position_ticket: int, excluding: UUID) -> datetime | None:
        return None


class Judge:
    """Lit ses faits, puis accepte toute intention au plus petit volume. ``then`` : ce qui arrive juste après son
    accord."""

    def __init__(self, world: EntryWorld, settings: RiskSettings, facts: EntryFacts) -> None:
        self._world, self._facts = world, facts
        self.read: list[BrokerFacts] = []
        self.log, self.risk_settings = JudgementLog(), settings
        self.asked: list[UUID] = []
        self.then: Callable[[], object] = lambda: None
        self.broken = False

    def judge(self, wanted: TradeIntent) -> Judgement:
        self.asked.append(wanted.intent_id)
        if self.broken:
            return NotJudged(SESSION, wanted.intent_id, NotJudgedCode.SERVICE_ERROR)
        self.read.append(self._facts.broker_facts(SESSION, wanted.symbol, frozenset()))
        now = self._world.clock.now()
        accepted = Judged(
            SESSION,
            risk(wanted.intent_id, decided_at=now, volume_lots=LOT),
            compliance(wanted.intent_id, decided_at=now),
        )
        self.then()
        return accepted


class EntryService(Service):
    """Un lancement qui prend, juge, signe et envoie."""

    def __init__(self, world: EntryWorld) -> None:
        self.entry_world = world
        self.desk = EntryDesk(self._build, self.done)
        lease = SessionLease(world)
        execution = ExecutionSide(
            lease=lease,
            journal=cast(Any, EntryJournal(world, lease)),
            recorded=lambda _ref, _numbers: frozenset(),
            snapshots=world.photographs,
        )
        super().__init__(world, execution=execution)
        self.lease = lease

    def _build(self, way: EntryWay) -> XmIntents:
        world = self.entry_world
        return XmIntents(
            way,
            account_ref=SESSION,
            stores=IntentStores(
                queue=LookedQueue(world.queue),
                engine=cast(Engine, world.store),
                audit=world.audit,
                outcomes=world.outcomes,
            ),
            settings=IntentSettings(
                worker="control",
                sweep_period=timedelta(seconds=30),
                commands=CommandSettings(),
                longest_wait=SETTINGS.longest_wait,
                validity_left=SETTINGS.validity_left,
            ),
            facts=self._facts_of,
            judge=self._judge_of,
            keyring=RING,
            binding=BINDING,
            clock=world.clock,
            monotonic=self.monotonic,
        )

    def _facts_of(self, way: EntryWay, watch: Interruptions) -> EntryFacts:
        return XmFacts(
            way.reads,
            watch=watch,
            brief=way.brief,
            entry_reads=nullcontext,
            prices=way.prices,
            price_interval=timedelta(seconds=1),
            turns=SymbolTurns(
                limit=SETTINGS.facts_max_age,
                reading=BRIEF,
                judging=BRIEF,
                most=SETTINGS.most_symbols,
                monotonic=self.monotonic,
            ),
            held=way.held,
            clock=self.entry_world.clock,
            normalizer=way.normalizer,
            resolve_command=lambda _comment: None,
            guardian_magic=None,
            server_clock=None,
            other_accounts=lambda _others: (),
        )

    def _judge_of(self, way: EntryWay, facts: EntryFacts, _watch: Interruptions) -> EntryJudge:
        self.judge = Judge(self.entry_world, way.risk, facts)
        return cast(EntryJudge, self.judge)

    def awaited(self, without: EntryCheck | None = None) -> Awaited:
        return replace(super().awaited(without), intents=self.desk, register=self.desk.register)

    def _control(self) -> ControlSide:
        return replace(super()._control(), states=EntryStates(self.entry_world))

    def _signed(self, account_ref: str) -> tuple[SignedEntryRecord, ...]:
        reports = self.entry_world.reports
        ours = tuple(
            SignedEntryRecord(
                command_id=one.command_id,
                symbol=one.symbol,
                side=one.side,
                volume_lots=one.volume_lots,
                stop_loss=one.stop_loss,
                order_tickets=frozenset(
                    ticket
                    for ticket in [reports[one.command_id].order_ticket if one.command_id in reports else None]
                    if ticket is not None
                ),
            )
            for one in self.entry_world.entry_commands()
        )
        return (*super()._signed(account_ref), *ours)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> EntryWorld:
    built = EntryWorld(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    monkeypatch.setattr(issuance, "ContractStore", lambda engine: built.store)
    return built


def opened(world: EntryWorld) -> EntryService:
    """Le service lancé, entrées ouvertes : sans cela, « rien n'est parti » ne prouverait rien."""
    service = EntryService(world)
    service.passes(OPENING)
    assert service.state is XmState.OPEN
    return service


def entries(sent: Sent) -> list[BrokerRequest]:
    return [one for one in sent.requests if one.position_ticket is None]


class Read:
    """Ce qui se lit au courtier pour les entrées seules : la marge d'un lot."""

    def __init__(self) -> None:
        self.symbols: list[str] = []
        self.error: Exception | None = None


@pytest.fixture
def margins(monkeypatch: pytest.MonkeyPatch) -> Read:
    noted, real = Read(), FakeBroker.calc_margin

    def calc_margin(broker: FakeBroker, kind: Any, symbol: str, volume: Decimal, price: Decimal) -> Decimal:
        noted.symbols.append(symbol)
        if noted.error is not None:
            raise noted.error
        return real(broker, kind, symbol, volume, price)

    monkeypatch.setattr(FakeBroker, "calc_margin", calc_margin)
    return noted


# --- une entrée -------------------------------------------------------------------------------------------------------


def test_an_intent_becomes_one_order_with_its_stop_and_its_proof(world: EntryWorld, sent: Sent) -> None:
    service = opened(world)
    wanted = world.asks()
    assert service.passes(JUDGED) == {}
    [request] = entries(sent)
    assert (request.symbol, request.volume, request.stop_loss) == (FX, LOT, STOP)
    assert world.status_of(wanted) is S.FILLED and world.outcomes.of(wanted) is EntryOutcome.ISSUED
    [held] = world.broker.positions()
    assert held.stop_loss == STOP

    world.comes_back(wanted)
    service.passes(ENOUGH)
    assert len(sent.requests) == 1 and [one.ticket for one in world.broker.positions()] == [held.ticket]
    assert service.judge.asked == [wanted.intent_id] and service.state is XmState.OPEN


# --- ses faits, avant de la réclamer ----------------------------------------------------------------------------------


def test_the_intent_stays_in_the_queue_until_its_facts_are_read(world: EntryWorld, margins: Read) -> None:
    service = opened(world)
    wanted = world.asks()
    service.passes(1)
    assert margins.symbols == [FX, FX] and world.queue.claimed == []  # un achat, une vente
    assert world.outcomes.of(wanted) is None and service.judge.asked == []
    service.passes(1)
    [facts] = service.judge.read
    assert facts.account is not None and facts.symbols is not None and facts.symbols[FX].margins is not None
    assert margins.symbols == [FX, FX] and len(world.queue.claimed) == 1


def test_three_intents_on_three_symbols_are_each_judged_on_their_own_facts(world: EntryWorld, sent: Sent) -> None:
    """Publiées ensemble. Chacune voit les positions ouvertes par les précédentes, et a son issue écrite."""
    service = opened(world)
    wanted = [world.asks(symbol) for symbol in SYMBOLS]
    for _ in range(ENOUGH):
        service.passes(1)
        if all(world.outcomes.of(one) is not None for one in wanted):
            break
    assert service.judge.asked == [one.intent_id for one in wanted]
    assert [world.outcomes.of(one) for one in wanted] == [EntryOutcome.ISSUED] * 3
    seen = [facts.account.positions for facts in service.judge.read if facts.account is not None]
    assert [len(positions) for positions in seen] == [0, 1, 2]
    assert [one.symbol for one in entries(sent)] == list(SYMBOLS)


def test_the_symbols_already_held_are_read_ahead_too(world: EntryWorld, margins: Read) -> None:
    """Le jugement compte la marge de tout le compte. Oubliée, une position ailleurs ferait attendre l'intention jusqu'à
    son refus : la passe la découvrirait à chaque fois."""
    world.opens()
    service = opened(world)
    wanted = world.asks("TESTFX3")
    service.passes(JUDGED + 1)
    assert set(margins.symbols) == {FX, "TESTFX3"} and service.judge.asked == [wanted.intent_id]


def test_once_the_facts_are_read_a_price_has_its_own_brief_block_again(
    world: EntryWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Les faits d'une entrée tiennent dans un seul bloc bref, prix compris. Ensuite, un prix lu par la boucle a de
    nouveau le sien : une place trop lointaine lui fait rendre la main, la boucle ne dort pas."""
    far: list[float] = []
    real = FakeBroker.last_tick

    def tick(broker: FakeBroker, symbol: str) -> BrokerTick:
        if far:
            service.patience(far[0])
        return real(broker, symbol)

    monkeypatch.setattr(FakeBroker, "last_tick", tick)
    service = opened(world)
    world.asks()
    service.passes(1)
    far.append(10.0)
    ticket = world.opens(stop_loss=None)
    service.passes(10)  # personne n'a dormi : ``never`` l'aurait dit
    assert sent.closes() == {ticket: 1}  # elle part sans attendre, au dernier prix de sa position


def test_without_an_intent_nothing_is_read_for_the_entries(world: EntryWorld, margins: Read) -> None:
    service = opened(world)
    service.passes(300)  # dix minutes
    assert margins.symbols == [] and service.state is XmState.OPEN


def test_a_close_still_due_leaves_the_intent_in_the_queue_and_reads_nothing(
    world: EntryWorld, sent: Sent, margins: Read
) -> None:
    """La durée permise par le mandat demande cette fermeture : aucun autre doute ne ferme les entrées. Exécutée, elle
    reste due jusqu'à la lecture qui prouve l'absence : le passage où elle part ne lit donc rien pour une entrée."""
    world.mandate = session_mandate(holding=HoldingRules(weekend_positions_allowed=True, max_holding_days=0))
    service = opened(world)
    ticket = world.opens()
    wanted = world.asks()
    service.passes(1)
    assert sent.closes() == {ticket: 1} and world.broker.positions() == ()
    assert margins.symbols == [] and world.queue.claimed == [] and world.outcomes.of(wanted) is None
    for _ in range(ENOUGH):
        service.passes(1)
        if service.judge.asked:
            break
    assert service.judge.asked == [wanted.intent_id] and entries(sent) != []


def test_a_terminal_lost_during_the_reading_leaves_the_intent_in_the_queue(
    world: EntryWorld, sent: Sent, margins: Read
) -> None:
    service = opened(world)
    margins.error = BrokerDisconnectedError("liaison")
    wanted = world.asks()
    service.passes(1)
    assert margins.symbols and world.queue.claimed == [] and world.outcomes.of(wanted) is None
    margins.error = None
    service.passes(OPENING)
    assert world.outcomes.of(wanted) is EntryOutcome.ISSUED and len(entries(sent)) == 1


def test_a_fact_that_cannot_be_read_refuses_the_intent_without_a_long_wait(
    world: EntryWorld, sent: Sent, margins: Read
) -> None:
    """Une lecture ratée n'est pas une attente : le refus vient au passage suivant."""
    service = opened(world)
    margins.error = BrokerSymbolError("marge")
    wanted = world.asks()
    service.passes(JUDGED)
    assert world.code_of(wanted) == "READ_FAILED"
    assert service.judge.asked == [] and sent.requests == []


# --- le prix que rien ne borne ----------------------------------------------------------------------------------------


def test_a_symbol_executed_at_market_gives_no_entry_and_keeps_its_closes(world: EntryWorld, sent: Sent) -> None:
    world.executes(AT_MARKET)
    service = opened(world)
    wanted = world.asks()
    service.passes(JUDGED)
    assert world.code_of(wanted) == "PRICE_NOT_BOUNDED"
    assert (world.status_of(wanted), service.judge.asked, sent.requests) == (None, [], [])
    ticket = world.opens(stop_loss=None)
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1} and world.broker.positions() == ()


def test_a_mode_that_changes_after_the_judgement_stops_the_order_here(world: EntryWorld, sent: Sent) -> None:
    """Signée au bon mode, préparée au mauvais : le courtier ne reçoit rien, et le motif se lit au journal."""
    service = opened(world)
    service.judge.then = lambda: world.executes(AT_MARKET)
    wanted = world.asks()
    service.passes(JUDGED)
    assert world.status_of(wanted) is S.REJECTED and "PRICE_NOT_BOUNDED" in world.reason_of(wanted)
    service.passes(ENOUGH)
    assert sent.requests == []


def test_the_refusal_at_the_preparation_never_repeats_the_value_read() -> None:
    """Le message d'une préparation refusée n'a aucune valeur lue du terminal."""
    read = symbol_spec(execution_mode_raw=AT_MARKET, execution_mode=ExecutionMode.MARKET)
    with pytest.raises(PreparationRefusedError) as refused:
        xm_assembly._refuse_unbounded(command(), read)
    assert refused.value.code == "PRICE_NOT_BOUNDED" and read.execution_mode.value not in str(refused.value)


# --- ce qui arrive entre le jugement et l'envoi -----------------------------------------------------------------------


@pytest.mark.parametrize("level", [KillSwitchLevel.PAUSE_ENTRIES, KillSwitchLevel.CLOSE_ALL_AND_LOCK])
def test_a_stop_set_after_the_judgement_holds_the_order(world: EntryWorld, sent: Sent, level: KillSwitchLevel) -> None:
    service = opened(world)

    def stop() -> None:
        world.kill_switch.trigger(
            origin=KillSwitchOrigin.CONNECTOR, cause="TEST_CAUSE", level=level, account_refs=(SESSION,)
        )

    service.judge.then = stop
    wanted = world.asks()
    service.passes(JUDGED)
    assert service.judge.asked == [wanted.intent_id]
    assert world.status_of(wanted) is S.CANCELLED
    service.passes(ENOUGH)
    assert sent.requests == []


def test_an_entry_without_a_place_in_the_quota_never_delays_the_next_close(
    world: EntryWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = opened(world)

    def far(command: Any, *args: Any, **kwargs: Any) -> BrokerRequest:
        if isinstance(command, OrderCommand):
            service.patience(10.0)  # plus que ``BRIEF`` : la lecture rend la main
        return prepare_request(command, *args, **kwargs)

    tickets: list[int] = []
    monkeypatch.setattr(xm_assembly, "prepare_request", far)
    service.judge.then = lambda: tickets.append(world.opens(stop_loss=None))  # plus tôt, elle retiendrait l'entrée
    wanted = world.asks()
    service.passes(JUDGED)
    assert world.status_of(wanted) is S.REJECTED
    service.passes(ENOUGH)
    [ticket] = tickets
    assert entries(sent) == [] and sent.closes() == {ticket: 1}


# --- la réponse perdue ------------------------------------------------------------------------------------------------


def test_a_lost_answer_holds_every_other_entry_and_sends_nothing_again(world: EntryWorld, sent: Sent) -> None:
    service = opened(world)
    world.broker.script_send(LoseResponse())
    first = world.asks()
    service.passes(JUDGED)
    assert world.status_of(first) is S.UNKNOWN and len(sent.requests) == 1
    world.asks()
    waited = 0
    while world.unsettled() and waited < ENOUGH:
        assert len(sent.requests) == 1 and service.judge.asked == [first.intent_id]
        service.passes(1)
        waited += 1
    assert waited > 0 and world.status_of(first) is S.FILLED  # retrouvée chez le courtier, jamais renvoyée
    [command] = [one for one in world.entry_commands() if one.intent_id == first.intent_id]
    assert [one.comment for one in sent.requests].count(command.comment) == 1


# --- une panne imprévue -----------------------------------------------------------------------------------------------


def test_an_unforeseen_failure_of_the_judge_locks_the_entries_and_frees_the_closes(
    world: EntryWorld, sent: Sent
) -> None:
    service = opened(world)
    service.judge.broken, service.defects = True, {"UnforeseenJudgementError"}
    wanted = world.asks()
    service.passes(JUDGED)
    assert world.code_of(wanted) == "SERVICE_ERROR" and service.state is XmState.ENTRIES_LOCKED
    world.asks()
    ticket = world.opens(stop_loss=None)
    service.passes(ENOUGH)
    assert service.judge.asked == [wanted.intent_id]
    assert sent.closes() == {ticket: 1} and entries(sent) == []
