"""La file des intentions d'un compte XM : ses refus avant jugement, et les coupures qu'elle ne cache pas.

Vrais : le regard et l'attente en tête de file, les enveloppes du jugement, la signature, l'audit, les preuves, le pas
« intention ». Fictifs : la base, la file, les faits lus d'avance et le juge, qui répond ce que l'essai veut après avoir
lu comme le vrai : une lecture en échec, il la garde pour lui. Le service entier est essayé dans
``test_xm_entry_through_the_service.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from sqlalchemy import Engine
from structlog.testing import capture_logs

from tests.entry_proof_support import AT, SWEEP, A, Fragile, ProofBench
from tests.factories import NOW, intent, symbol_spec
from tests.unit.test_control_commands import BINDING, RING, SETTINGS
from tests.unit.test_runtime_xm_failures import CUT, STATEMENT_CUT, caused
from tests.xm_entry_support import LookedQueue, ReadAhead, raising
from traderia.control.risk.rules import RiskSettings
from traderia.control_service.judge import EntryJudge
from traderia.control_service.loop import Intake
from traderia.control_service.outcomes import Judgement, JudgementLog, NotJudged, NotJudgedCode, ReadPiece
from traderia.control_service.xm_entry_wait import Prepared
from traderia.control_service.xm_loop import BaseLostError, Halt, ServiceHaltError, TerminalLostError
from traderia.core.contracts import OrderCommand, SymbolSpec, TradeIntent
from traderia.core.contracts.enums import ExecutionMode, OrderType
from traderia.core.ports import BrokerDisconnectedError, BrokerSymbolError, BrokerSymbolInfo
from traderia.mt5.errors import WrongThreadError
from traderia.runtime.xm_assembly import EntryWay
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_intents import (
    EntryDesk,
    IntentSettings,
    IntentStores,
    Interruptions,
    UnforeseenJudgementError,
    XmIntents,
)
from traderia.runtime.xm_next_intent import EntryFacts
from traderia.storage.audit import AuditLog
from traderia.storage.db.entry_outcomes import EntryOutcome, EntryOutcomeError
from traderia.storage.db.queues import QueueError

pytestmark = pytest.mark.unit

N = NotJudgedCode
LONGEST, LEFT = timedelta(seconds=40), timedelta(seconds=10)
LATER = {"entry_price": Decimal("4550.00"), "pending_expires_at": NOW + timedelta(hours=1)}


def later(**over: Any) -> TradeIntent:
    """Créée une fois le service lancé. Créée avant, elle retiendrait les autres."""
    return intent(**({"created_at": AT, "expires_at": AT + timedelta(seconds=60)} | over))


def base_cut() -> Exception:
    return caused(EntryOutcomeError("lecture"), CUT)


def terminal_gone() -> Exception:
    return BrokerDisconnectedError("terminal perdu")


def two_threads() -> Exception:
    return WrongThreadError("autre fil")


class JudgeDouble:
    def __init__(self, bench: IntentBench, way: EntryWay) -> None:
        self._bench = bench
        self.log, self.risk_settings = JudgementLog(), way.risk

    def judge(self, wanted: TradeIntent) -> Judgement:
        return self._bench.judge(wanted)


class IntentBench(ProofBench):
    """Le banc des preuves, dont l'intention passe par ``XmIntents``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *intents: TradeIntent) -> None:
        self.unread: list[Exception] = []  # ce que les lectures du juge lèvent, et qu'il garde pour lui
        self.mode = ExecutionMode.INSTANT
        self.send_error: Exception | None = None
        self.paused = self.lease_taken = False
        self.translated: list[tuple[BrokerSymbolInfo, datetime]] = []
        self.risk = RiskSettings()
        super().__init__(monkeypatch, tmp_path, *intents)

    def restart(self) -> None:
        super().restart()
        self.facts, self.looked = ReadAhead(self.clock), LookedQueue(self.queue)
        self.intents = self.made()

    def made(self) -> XmIntents:
        way = EntryWay(
            send=cast(Any, self.send),
            paused=lambda _symbol: self.paused,
            risk=self.risk,
            spec=self.spec,
            reads=cast(Any, None),
            prices=cast(Any, None),
            held=frozenset,
            brief=cast(Any, None),
            normalizer=cast(Any, None),
            failures=XmFailures(account_ref=A, lease_taken=lambda: self.lease_taken),
        )
        return XmIntents(
            way,
            account_ref=A,
            stores=IntentStores(
                queue=self.looked,
                engine=cast(Engine, self.store),
                audit=cast(AuditLog, self.audit),
                outcomes=self.outcomes,
            ),
            settings=IntentSettings(
                worker="control", sweep_period=SWEEP, commands=SETTINGS, longest_wait=LONGEST, validity_left=LEFT
            ),
            facts=self._facts_of,
            judge=self._judge_of,
            keyring=RING,
            binding=BINDING,
            clock=self.clock,
            monotonic=lambda: self.clock.now().timestamp(),
        )

    def _facts_of(self, _way: EntryWay, watch: Interruptions) -> EntryFacts:
        self.facts.watch = watch
        return self.facts

    def _judge_of(self, way: EntryWay, facts: EntryFacts, watch: Interruptions) -> EntryJudge:
        assert facts is self.facts
        self.watch = watch
        return cast(EntryJudge, JudgeDouble(self, way))

    def spec(self, info: BrokerSymbolInfo, at: datetime) -> SymbolSpec:
        self.translated.append((info, at))
        raw = {ExecutionMode.INSTANT: 1, ExecutionMode.MARKET: 2, ExecutionMode.UNKNOWN: 9}[self.mode]
        return symbol_spec(execution_mode_raw=raw, execution_mode=self.mode)

    def judge(self, wanted: TradeIntent) -> Judgement:
        for error in self.unread:
            with suppress(type(error)):
                self.watch.noted(raising(error))()
        return super().judge(wanted)

    def send(self, signed: OrderCommand) -> object:
        super().send(signed)
        if self.send_error is not None:
            raise self.send_error
        return signed

    # --- ce que l'essai en voit

    def code(self, wanted: TradeIntent) -> str:
        """Le code de la seule trace de cette intention, écrite avec son issue."""
        [event] = [one for one in self.log.events() if one.subject_id == str(wanted.intent_id)]
        assert event.action == "entry_intent.not_judged" and self.outcomes.of(wanted) is EntryOutcome.NOT_JUDGED
        return str(event.payload["code"])

    @property
    def signed(self) -> list[OrderCommand]:
        return self.store.of(OrderCommand)


Bencher = Callable[..., IntentBench]


@pytest.fixture
def bencher(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bencher:
    def make(*intents: TradeIntent) -> IntentBench:
        return IntentBench(monkeypatch, tmp_path, *intents)

    return make


def failing(writes: Fragile, error: Exception, monkeypatch: pytest.MonkeyPatch) -> None:
    """Cette écriture échoue avec cette erreur-là, jusqu'à ``writes.fail = False``."""

    def before(_usual: Exception) -> None:
        writes.tried += 1
        if writes.fail:
            raise error

    writes.fail = True
    monkeypatch.setattr(writes, "before", before)


# --- une entrée -------------------------------------------------------------------------------------------------------


def test_a_market_entry_is_signed_once_sent_once_and_proven(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    assert bench.intents.take() is Intake.TAKEN
    [command] = bench.signed
    assert (command.intent_id, bench.sent) == (wanted.intent_id, [wanted.intent_id])
    assert bench.outcomes.of(wanted) is EntryOutcome.ISSUED and bench.acked(wanted)
    bench.comes_back(wanted)
    assert bench.intents.take() is Intake.TAKEN
    assert len(bench.signed) == len(bench.sent) == len(bench.judged) == 1


def test_an_empty_queue_is_said_empty(bencher: Bencher) -> None:
    assert bencher().intents.take() is Intake.EMPTY


def test_the_settings_are_those_of_the_judge(bencher: Bencher) -> None:
    bench = bencher()
    assert bench.intents.risk_settings is bench.risk


# --- refus avant le jugement ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", [OrderType.LIMIT, OrderType.STOP])
def test_an_entry_that_waits_for_its_price_is_refused_before_any_reading(kind: OrderType, bencher: Bencher) -> None:
    levels = LATER if kind is OrderType.LIMIT else LATER | {"entry_price": Decimal("4570.00")}
    bench = bencher(wanted := intent(order_type=kind, **levels))
    assert bench.intents.take() is Intake.TAKEN
    assert bench.code(wanted) == "ORDER_TYPE_NOT_HANDLED"
    assert (bench.signed, bench.sent, bench.judged, bench.facts.prepared) == ([], [], [], [])


@pytest.mark.parametrize("mode", [ExecutionMode.MARKET, ExecutionMode.UNKNOWN])
def test_a_mode_that_bounds_no_price_is_refused_before_the_judge(mode: ExecutionMode, bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.mode = mode
    assert bench.intents.take() is Intake.TAKEN
    assert bench.code(wanted) == "PRICE_NOT_BOUNDED"
    assert (bench.signed, bench.sent, bench.judged) == ([], [], [])


def test_a_paused_price_is_refused_without_reading_the_symbol(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.paused = True
    assert bench.intents.take() is Intake.TAKEN
    assert bench.code(wanted) == "READ_FAILED"
    assert (bench.signed, bench.judged, bench.facts.prepared) == ([], [], [])


def test_a_price_that_pauses_while_its_facts_are_read_is_refused(
    bencher: Bencher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le premier regard ne voyait pas de pause, et les faits sont lus : la couche « pause » est la seule à refuser."""
    read = ReadAhead.prepare

    def pausing(facts: ReadAhead, symbol: str) -> Prepared:
        bench.paused = True
        return read(facts, symbol)

    monkeypatch.setattr(ReadAhead, "prepare", pausing)
    bench = bencher(wanted := intent())
    assert bench.intents.take() is Intake.TAKEN
    assert bench.code(wanted) == "READ_FAILED" and bench.facts.prepared == [wanted.symbol]
    assert (bench.signed, bench.judged) == ([], [])


def test_the_mode_is_the_one_read_before_the_intent_was_taken(bencher: Bencher) -> None:
    """Avec l'heure de sa lecture : elle vieillit comme les autres faits."""
    bench = bencher(intent())
    assert bench.intents.take() is Intake.TAKEN
    assert bench.translated == [(bench.facts.info, bench.clock.now())]


def test_characteristics_that_cannot_be_read_refuse_this_entry_only(bencher: Bencher) -> None:
    bench = bencher(first := intent(), second := later())
    bench.facts.error = BrokerSymbolError("symbole absent")
    assert bench.intents.take() is Intake.TAKEN
    assert bench.code(first) == "READ_FAILED" and bench.judged == []
    bench.facts.error = None
    assert bench.intents.take() is Intake.TAKEN
    assert bench.sent == [second.intent_id]


# --- ce qui ne demande aucun fait -------------------------------------------------------------------------------------


def test_an_intent_already_served_is_only_acknowledged(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    assert bench.intents.take() is Intake.TAKEN
    bench.comes_back(wanted)
    assert bench.intents.take() is Intake.TAKEN
    assert len(bench.facts.prepared) == 1 and bench.sent == [wanted.intent_id]


def test_an_intent_that_ended_in_the_queue_is_refused_under_its_own_cause(bencher: Bencher) -> None:
    """Échue entre deux balayages : ni lecture, ni « lecture en échec »."""
    bench = bencher(intent(), wanted := later(expires_at=AT + timedelta(seconds=1)))
    assert bench.intents.take() is Intake.TAKEN
    bench.clock.advance(1)
    assert bench.intents.take() is Intake.TAKEN
    assert bench.code(wanted) == "INTENT_EXPIRED"
    assert len(bench.facts.prepared) == len(bench.judged) == 1


def test_the_intent_of_another_account_is_refused_without_reading_anything(bencher: Bencher) -> None:
    bench = bencher(wanted := intent(account_ref="xm-demo-b"))
    assert bench.intents.take() is Intake.TAKEN
    assert bench.code(wanted) == "ACCOUNT_UNEXPECTED"
    assert bench.facts.prepared == bench.judged == []


def test_an_intent_held_by_an_earlier_one_reads_nothing(bencher: Bencher) -> None:
    """Une autre, créée avant ce démarrage, attend encore son issue : celle-ci est retenue sous ce nom."""
    bench = bencher(earlier := intent(), wanted := later())
    bench.queue.ready = [bench.message(wanted)]
    bench.restart()
    assert bench.intents.take() is Intake.TAKEN
    assert bench.code(wanted) == "EARLIER_INTENT_UNPROVEN"
    assert bench.facts.prepared == bench.judged == [] and bench.outcomes.of(earlier) is None


def test_an_unreadable_message_goes_back_and_reads_nothing(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.queue.ready = [bench.message(wanted, dedup_key="une-autre")]
    assert bench.intents.take() is Intake.FAILED
    assert bench.facts.prepared == [] and len(bench.queue.failed) == 1


# --- l'attente de ses faits -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("answer", [Prepared.READING, Prepared.QUOTA_BUSY])
def test_an_intent_waits_in_the_queue_while_its_facts_are_read(answer: Prepared, bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.facts.answer = answer
    for _ in range(3):
        assert bench.intents.take() is Intake.EMPTY
        bench.clock.advance(2)
    assert bench.queue.claimed == [] and bench.outcomes.of(wanted) is None
    assert bench.facts.dropped == 3
    bench.facts.answer = Prepared.READY
    assert bench.intents.take() is Intake.TAKEN
    assert bench.sent == [wanted.intent_id]


def test_a_reading_that_never_ends_ends_as_a_refusal(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.facts.answer = Prepared.READING
    assert bench.intents.take() is Intake.EMPTY
    bench.clock.advance(LONGEST.total_seconds())
    with capture_logs() as logs:
        assert bench.intents.take() is Intake.TAKEN
    assert bench.code(wanted) == "READ_FAILED" and bench.judged == [] and bench.signed == []
    assert [line["reason"] for line in logs if line["event"] == "xm_entry_wait.over"] == ["READING"]


def test_the_time_spent_with_the_entries_closed_refuses_nothing(bencher: Bencher) -> None:
    """``settle`` passe à chaque passage ; ``take``, seulement entrées ouvertes."""
    bench = bencher(wanted := intent(expires_at=NOW + timedelta(minutes=10)))
    bench.facts.answer = Prepared.READING
    assert bench.intents.settle() and bench.intents.take() is Intake.EMPTY
    for _ in range(2):
        bench.clock.advance(LONGEST.total_seconds())
        assert bench.intents.settle()
    assert bench.intents.take() is Intake.EMPTY and bench.outcomes.of(wanted) is None


def test_too_many_symbols_refuse_at_once(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.facts.answer = Prepared.TOO_MANY_SYMBOLS
    assert bench.intents.take() is Intake.TAKEN
    assert bench.code(wanted) == "READ_FAILED" and bench.judged == []


def test_nothing_is_looked_at_while_a_trace_is_due(bencher: Bencher) -> None:
    """Deux intentions créées après le démarrage : une d'avant retiendrait l'autre, et cacherait un regard de trop."""
    bench = bencher(later(), later())
    bench.mode, bench.outcomes.writes.fail = ExecutionMode.MARKET, True
    assert bench.intents.take() is Intake.FAILED
    assert bench.intents.take() is Intake.FAILED
    assert len(bench.facts.prepared) == len(bench.queue.claimed) == 1


def test_another_program_took_it_in_the_meantime(bencher: Bencher, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le message regardé n'est plus à prendre : rien d'autre ne se réclame à sa place."""
    bench = bencher(intent(), later())
    ready, looked = bench.facts.prepare, bench.queue.ready[0]

    def taken_meanwhile(symbol: str) -> Prepared:
        bench.queue.ready.remove(looked)
        return ready(symbol)

    monkeypatch.setattr(bench.facts, "prepare", taken_meanwhile)
    bench.intents = bench.made()
    assert bench.intents.take() is Intake.EMPTY
    assert bench.queue.claimed == [] and bench.judged == [] and len(bench.queue.ready) == 1


# --- une coupure n'est pas un refus -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("unread", "raised"),
    [
        ([terminal_gone], TerminalLostError),
        ([base_cut], BaseLostError),
        ([two_threads], ServiceHaltError),
        ([terminal_gone, base_cut], BaseLostError),
        ([base_cut, terminal_gone], BaseLostError),
        ([terminal_gone, base_cut, two_threads], ServiceHaltError),
    ],
    ids=["terminal", "base", "deux-fils", "terminal-puis-base", "base-puis-terminal", "les-trois"],
)
def test_a_cut_during_the_judgement_signs_nothing_even_when_every_fact_seems_true(
    unread: list[Callable[[], Exception]], raised: type[Exception], bencher: Bencher
) -> None:
    """Le juge a gardé l'erreur pour lui, et accepte. Rien ne se signe, la plus grave remonte, et le journal la nomme :
    la trace, elle, ne dit que « lecture en échec »."""
    bench = bencher(wanted := intent())
    bench.unread = [make() for make in unread]
    with capture_logs() as logs, pytest.raises(raised):
        bench.intents.take()
    [withdrawn] = [line for line in logs if line["event"] == "xm_intents.judgement_withdrawn"]
    assert withdrawn["error_type"] == raised.__name__
    assert bench.judged == [wanted.intent_id] and (bench.signed, bench.sent) == ([], [])
    assert bench.code(wanted) == "READ_FAILED"


def test_a_lease_taken_by_another_program_stops_everything(bencher: Bencher) -> None:
    bench = bencher(intent())
    bench.unread, bench.lease_taken = [BrokerSymbolError("symbole absent")], True
    with pytest.raises(ServiceHaltError) as stopped:
        bench.intents.take()
    assert stopped.value.reason is Halt.LEASE_TAKEN and bench.signed == []


def test_a_failure_that_concerns_this_entry_only_interrupts_nothing(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.unread = [BrokerSymbolError("symbole absent")]
    assert bench.intents.take() is Intake.TAKEN
    assert bench.sent == [wanted.intent_id]


def test_a_cut_is_forgotten_at_the_next_call(bencher: Bencher) -> None:
    bench = bencher(intent(), second := later())
    bench.unread = [terminal_gone()]
    with pytest.raises(TerminalLostError):
        bench.intents.take()
    bench.unread = []
    assert bench.intents.take() is Intake.TAKEN
    assert bench.sent == [second.intent_id]


@pytest.mark.parametrize(
    ("made", "raised"), [(terminal_gone, TerminalLostError), (base_cut, BaseLostError), (two_threads, ServiceHaltError)]
)
def test_a_cut_while_the_facts_are_read_takes_nothing(
    made: Callable[[], Exception], raised: type[Exception], bencher: Bencher
) -> None:
    """L'intention reste dans la file, sans issue ni réclamation. Après la reprise, elle est jugée une fois."""
    bench = bencher(wanted := intent())
    bench.facts.error = made()
    with pytest.raises(raised):
        bench.intents.take()
    assert bench.queue.claimed == [] and bench.outcomes.of(wanted) is None and bench.events(wanted) == []
    assert bench.facts.dropped == 1
    bench.facts.error = None
    assert bench.intents.take() is Intake.TAKEN
    assert bench.judged == bench.sent == [wanted.intent_id]


def test_a_base_lost_while_looking_at_the_queue_is_not_an_empty_queue(bencher: Bencher) -> None:
    bench = bencher(intent())
    bench.looked.look_error = caused(QueueError("file"), CUT)
    with pytest.raises(BaseLostError):
        bench.intents.take()
    bench.looked.look_error = QueueError("file")
    assert bench.intents.take() is Intake.FAILED
    assert bench.facts.prepared == [] and bench.queue.claimed == []


def test_a_base_lost_while_claiming_is_not_an_empty_queue(bencher: Bencher) -> None:
    bench = bencher(intent())
    bench.queue.claim_error = caused(QueueError("file"), CUT)
    with pytest.raises(BaseLostError):
        bench.intents.take()
    assert bench.judged == []


def test_a_slow_base_fails_the_step_without_interrupting(bencher: Bencher) -> None:
    bench = bencher(intent())
    bench.queue.claim_error = QueueError("file")
    assert bench.intents.take() is Intake.FAILED


@pytest.mark.parametrize("swept", [False, True], ids=["intentions-echues", "issue-de-l-intention"])
def test_a_base_lost_while_reading_outcomes_interrupts(
    swept: bool, bencher: Bencher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Au premier passage, la lecture des intentions échues ; ensuite, celle de l'issue de cette intention."""
    bench = bencher(intent(), later())
    if swept:
        assert bench.intents.take() is Intake.TAKEN
    before = list(bench.judged)
    failing(bench.outcomes.reads, base_cut(), monkeypatch)
    with pytest.raises(BaseLostError):
        bench.intents.take()
    assert bench.judged == before


def test_a_base_lost_after_the_claim_interrupts_and_judges_nothing(
    bencher: Bencher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le regard a lu l'issue. La base tombe à la réclamation : seule la seconde lecture de l'issue échoue. L'étape rend
    le message sans juger ; sans la note, il n'en resterait qu'une issue illisible."""
    bench = bencher(intent())
    read = bench.outcomes.settled

    def falling(intent_id: UUID) -> bool:
        if bench.queue.claimed:
            raise base_cut()
        return read(intent_id)

    monkeypatch.setattr(bench.outcomes, "settled", falling)
    bench.restart()  # le service prend les lectures de la base à sa construction
    with pytest.raises(BaseLostError):
        bench.intents.take()
    assert bench.queue.failed == [(1, "issue illisible")]
    assert (bench.judged, bench.signed, bench.sent) == ([], [], [])


def test_a_base_lost_while_signing_interrupts_and_sends_nothing(
    bencher: Bencher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le message revient : l'entrée se rejuge, se signe une fois et part une fois."""
    bench = bencher(wanted := intent())
    with monkeypatch.context() as cut:
        cut.setattr(bench.store, "command_using", raising(CUT))
        with pytest.raises(BaseLostError):
            bench.intents.take()
    assert (bench.signed, bench.sent) == ([], []) and not bench.acked(wanted)
    bench.comes_back(wanted)
    assert bench.intents.take() is Intake.TAKEN
    assert len(bench.signed) == 1 and bench.sent == [wanted.intent_id]


def test_a_base_lost_while_acknowledging_interrupts_and_nothing_is_sent_again(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.queue.ack_error = caused(QueueError("file"), CUT)
    with pytest.raises(BaseLostError):
        bench.intents.take()
    assert bench.sent == [wanted.intent_id]
    bench.queue.ack_error = None
    bench.comes_back(wanted)
    assert bench.intents.take() is Intake.TAKEN
    assert bench.sent == [wanted.intent_id] and len(bench.signed) == 1 and bench.acked(wanted)


def test_a_base_lost_while_giving_the_message_back_interrupts(
    bencher: Bencher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La base, trop lente, coupe d'abord l'enregistrement ; puis elle tombe quand le message se rend."""
    bench = bencher(wanted := intent())
    monkeypatch.setattr(bench.store, "command_using", raising(STATEMENT_CUT))
    monkeypatch.setattr(bench.queue, "fail", raising(caused(QueueError("file"), CUT)))
    bench.restart()  # le service prend les fonctions de la file à sa construction
    with pytest.raises(BaseLostError):
        bench.intents.take()
    assert bench.judged == [wanted.intent_id] and bench.sent == []


def test_a_base_that_falls_after_the_judgement_keeps_the_trace_due(
    bencher: Bencher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le cas ordinaire : l'audit et l'issue vivent dans la même base. L'audit s'écrit d'abord : il échoue, et l'issue
    ne s'essaie pas. L'étape échoue sans nommer la coupure, rien ne part, et la trace s'écrit au retour."""
    bench = bencher(wanted := intent())
    bench.mode = ExecutionMode.MARKET
    failing(bench.audit.writes, base_cut(), monkeypatch)
    failing(bench.outcomes.writes, base_cut(), monkeypatch)
    assert bench.intents.take() is Intake.FAILED
    assert bench.intents.settle() is False
    assert bench.outcomes.of(wanted) is None and not bench.acked(wanted) and bench.outcomes.writes.tried == 0
    bench.audit.writes.fail = bench.outcomes.writes.fail = False
    assert bench.intents.settle() is True
    assert bench.code(wanted) == "PRICE_NOT_BOUNDED" and bench.acked(wanted) and len(bench.facts.prepared) == 1


def test_an_opening_never_leaves_when_the_base_falls_after_its_signature(
    bencher: Bencher, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench = bencher(intent())
    failing(bench.audit.writes, base_cut(), monkeypatch)
    failing(bench.outcomes.writes, base_cut(), monkeypatch)
    assert bench.intents.take() is Intake.TAKEN
    assert len(bench.signed) == 1 and bench.sent == []


def test_an_outcome_cut_off_by_the_base_is_written_at_its_return(
    bencher: Bencher, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refusée, puis la base tombe : l'issue reste due, et s'écrit sans rejuger, même les entrées fermées."""
    bench = bencher(wanted := intent())
    bench.mode = ExecutionMode.MARKET
    failing(bench.outcomes.writes, base_cut(), monkeypatch)
    with pytest.raises(BaseLostError):
        bench.intents.take()
    assert bench.outcomes.of(wanted) is None and not bench.acked(wanted)
    with pytest.raises(BaseLostError):
        bench.intents.settle()
    bench.outcomes.writes.fail = False
    assert bench.intents.settle()
    assert bench.code(wanted) == "PRICE_NOT_BOUNDED" and bench.acked(wanted) and len(bench.facts.prepared) == 1


def test_an_opening_whose_outcome_is_cut_off_never_leaves(bencher: Bencher, monkeypatch: pytest.MonkeyPatch) -> None:
    bench = bencher(intent())
    failing(bench.outcomes.writes, base_cut(), monkeypatch)
    with pytest.raises(BaseLostError):
        bench.intents.take()
    assert len(bench.signed) == 1 and bench.sent == []


def test_a_cut_while_sending_goes_up_and_nothing_is_sent_again(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.send_error = TerminalLostError("liaison")
    with pytest.raises(TerminalLostError):
        bench.intents.take()
    bench.send_error = None
    bench.comes_back(wanted)
    assert bench.intents.take() is Intake.TAKEN
    assert bench.sent == [wanted.intent_id] and bench.acked(wanted)


# --- une panne imprévue -----------------------------------------------------------------------------------------------


def broken(wanted: TradeIntent) -> NotJudged:
    return NotJudged(A, wanted.intent_id, N.SERVICE_ERROR)


def test_an_unforeseen_failure_of_the_judge_is_recorded_then_raised(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.answers[wanted.intent_id] = broken(wanted)
    with pytest.raises(UnforeseenJudgementError):
        bench.intents.take()
    assert bench.code(wanted) == "SERVICE_ERROR" and bench.acked(wanted) and bench.signed == []


def test_a_complete_halt_comes_before_an_unforeseen_failure(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.answers[wanted.intent_id], bench.unread = broken(wanted), [two_threads()]
    with pytest.raises(ServiceHaltError):
        bench.intents.take()


@pytest.mark.parametrize(
    ("unread", "raised"),
    [([], LookupError), ([BrokerSymbolError("symbole absent")], LookupError)],
    ids=["seule", "avec-un-echec-ordinaire"],
)
def test_an_unforeseen_error_goes_up_under_its_own_name(
    unread: list[Exception], raised: type[Exception], bencher: Bencher
) -> None:
    bench = bencher(intent())
    bench.unread, bench.send_error = unread, LookupError("panne")
    with pytest.raises(raised):
        bench.intents.take()


def test_an_ordinary_missing_fact_locks_nothing(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.answers[wanted.intent_id] = NotJudged(A, wanted.intent_id, N.READ_FAILED, ReadPiece.DEALS)
    assert bench.intents.take() is Intake.TAKEN
    assert bench.code(wanted) == "READ_FAILED"


# --- les deux places du même objet ------------------------------------------------------------------------------------


def test_the_desk_writes_the_due_trace_then_the_register(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    done: list[EntryOutcome | None] = []

    def register() -> bool:
        done.append(bench.outcomes.of(wanted))
        return True

    desk = EntryDesk(lambda _way: bench.intents, register)
    with pytest.raises(RuntimeError, match="pas encore construite"):
        desk.register()
    assert desk(cast(EntryWay, None)) is bench.intents
    with pytest.raises(RuntimeError, match="une seule file"):
        desk(cast(EntryWay, None))
    bench.mode = ExecutionMode.MARKET
    bench.outcomes.writes.fail = True
    assert bench.intents.take() is Intake.FAILED
    assert desk.register() is False and done == [None]  # la trace manque ; le registre se met à jour quand même
    bench.outcomes.writes.fail = False
    assert desk.register() is True and done == [None, EntryOutcome.NOT_JUDGED]
