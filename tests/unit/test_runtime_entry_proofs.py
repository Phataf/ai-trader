"""Le pas « intention » et la preuve d'audit : rien n'est acquitté, ni envoyé, avant sa trace.

- **refus, ou non jugée** : le message n'est acquitté qu'avec son issue. Tant qu'elle manque, aucune autre intention
  n'est réclamée, et la même écriture est réessayée avec le même jugement ;
- **ouverture** dont l'audit ou l'issue échoue : acquittée tout de suite, jamais envoyée, jamais réessayée ;
- **processus coupé entre deux écritures** : au retour du message, une seule issue, jamais deux ;
- **intention échue sans trace** : inscrite perdue avant toute nouvelle intention ;
- **au démarrage**, aucune ouverture ne part tant qu'une autre intention plus ancienne n'a pas son issue.

Les sorties n'attendent jamais ces écritures.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from tests.entry_proof_support import AT, SWEEP, A, Cut, ProofBench
from tests.factories import NOW, intent
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import _rejected_risk, compliance
from tests.unit.test_control_service_loop import CLOSE
from tests.unit.test_control_service_loop import Bench as LoopBench
from traderia.control.entry_proofs import SWEEP_LIMIT
from traderia.control_service.earlier_intents import EarlierIntents
from traderia.control_service.loop import Intake, PassHealth
from traderia.control_service.outcomes import Judged, NotJudged, NotJudgedCode, ReadPiece
from traderia.core.contracts import OrderCommand, TradeIntent
from traderia.storage.db.entry_outcomes import EntryOutcome

pytestmark = pytest.mark.unit

Bencher = Callable[..., ProofBench]
KINDS = ["refused", "not-judged"]


@pytest.fixture
def bencher(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bencher:
    def make(*intents: TradeIntent) -> ProofBench:
        return ProofBench(monkeypatch, tmp_path, *intents)

    return make


def without_opening(bench: ProofBench, wanted: TradeIntent, kind: str) -> tuple[str, EntryOutcome]:
    """Prépare une intention qui ne donne pas d'ouverture ; rend l'événement et l'issue attendus."""
    if kind == "refused":
        bench.rejects.add(wanted.intent_id)
        return "order_command.refused", EntryOutcome.REFUSED
    bench.answers[wanted.intent_id] = NotJudged(A, wanted.intent_id, NotJudgedCode.READ_FAILED, ReadPiece.BROKER)
    return "entry_intent.not_judged", EntryOutcome.NOT_JUDGED


# --- acquittement -----------------------------------------------------------------------------------------------------


def test_an_opening_is_sent_with_its_proof_then_acknowledged(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    assert bench.sender.take() is Intake.TAKEN
    assert bench.sent == [wanted.intent_id]
    assert bench.outcomes.of(wanted) is EntryOutcome.ISSUED
    assert bench.acked(wanted)


@pytest.mark.parametrize("kind", KINDS)
def test_without_an_opening_the_outcome_comes_before_the_acknowledgement(kind: str, bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    event, outcome = without_opening(bench, wanted, kind)
    assert bench.sender.take() is Intake.TAKEN
    assert (bench.events(wanted), bench.outcomes.of(wanted), bench.sent) == ([event], outcome, [])
    assert bench.acked(wanted)


@pytest.mark.parametrize("broken", ["audit", "outcome"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_missing_proof_holds_every_entry_until_it_is_written(kind: str, broken: str, bencher: Bencher) -> None:
    bench = bencher(first := intent(), second := intent())
    event, outcome = without_opening(bench, first, kind)
    writes = bench.audit.writes if broken == "audit" else bench.outcomes.writes
    writes.fail = True
    with capture_logs() as logs:
        assert [bench.sender.take() for _ in range(3)] == [Intake.FAILED] * 3
    assert (bench.acked(first), bench.queue.failed, bench.sent) == (False, [], [])
    assert len(bench.queue.ready) == 1  # la seconde n'est pas réclamée
    assert bench.judged == [first.intent_id]
    assert "texte-interne" not in repr(logs)
    assert "critical" in {log["log_level"] for log in logs}

    writes.fail = False
    assert bench.sender.take() is Intake.TAKEN
    assert bench.judged == [first.intent_id, second.intent_id]  # la première n'est pas rejugée
    assert (bench.events(first), bench.outcomes.of(first)) == ([event], outcome)
    assert (bench.acked(first), bench.acked(second), bench.sent) == (True, True, [second.intent_id])


@pytest.mark.parametrize("broken", ["audit", "outcome"])
def test_an_opening_without_its_proof_is_acknowledged_and_never_tried_again(broken: str, bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    writes = bench.audit.writes if broken == "audit" else bench.outcomes.writes
    writes.fail = True
    assert bench.sender.take() is Intake.TAKEN
    assert (bench.acked(wanted), bench.sent, writes.tried) == (True, [], 1)

    writes.fail = False
    before = bench.events(wanted)
    bench.comes_back(wanted)
    assert bench.sender.take() is Intake.TAKEN
    assert bench.judged == [wanted.intent_id]
    assert (bench.events(wanted), bench.outcomes.of(wanted), bench.sent) == (before, None, [])


def test_a_message_that_comes_back_with_its_outcome_is_only_acknowledged(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.rejects.add(wanted.intent_id)
    bench.sender.take()
    bench.comes_back(wanted)
    assert bench.sender.take() is Intake.TAKEN
    assert bench.judged == [wanted.intent_id]
    assert bench.events(wanted) == ["order_command.refused"]


def test_an_unreadable_base_gives_the_message_back_without_judging(bencher: Bencher) -> None:
    """Ne pas savoir si elle a déjà une issue n'est pas « elle n'en a pas »."""
    bench = bencher(wanted := intent())
    bench.sender.settle()  # le balayage du démarrage est fait ; la panne vient après
    bench.outcomes.reads.fail = True
    assert bench.sender.take() is Intake.FAILED
    assert (bench.judged, bench.acked(wanted), len(bench.queue.failed)) == ([], False, 1)


# --- décisions d'une autre intention, compte inattendu ----------------------------------------------------------------


def test_decisions_about_another_intent_are_never_signed(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    other = intent().intent_id
    bench.answers[wanted.intent_id] = Judged(A, risk(other), compliance(other))
    assert bench.sender.take() is Intake.TAKEN
    [event] = bench.log.events()
    assert (event.action, event.payload["code"]) == ("entry_intent.not_judged", "DECISIONS_MISMATCH")
    assert (bench.outcomes.of(wanted), bench.store.of(OrderCommand)) == (EntryOutcome.NOT_JUDGED, [])


def test_an_intent_of_another_account_is_recorded_under_its_own_account(bencher: Bencher) -> None:
    bench = bencher(wanted := intent(account_ref="xm-demo-b"))
    assert bench.sender.take() is Intake.TAKEN
    [event] = bench.log.events()
    assert event.payload["account_ref"] == "xm-demo-b"
    assert (event.payload["code"], bench.outcomes.of(wanted)) == ("DECISIONS_MISMATCH", EntryOutcome.NOT_JUDGED)
    assert bench.sent == []


# --- processus coupé --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("cut", ["audit", "outcome"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_process_cut_between_two_writes_leaves_one_outcome(kind: str, cut: str, bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    _, outcome = without_opening(bench, wanted, kind)
    writes = bench.audit.writes if cut == "audit" else bench.outcomes.writes
    writes.die = True
    with pytest.raises(Cut):
        bench.sender.take()
    assert not bench.acked(wanted)

    writes.die = False
    bench.restart()
    bench.comes_back(wanted)
    assert bench.sender.take() is Intake.TAKEN
    assert (bench.outcomes.of(wanted), len(bench.outcomes.rows), bench.sent) == (outcome, 1, [])
    assert len(bench.judged) == (2 if cut == "audit" else 1)
    assert bench.acked(wanted)


@pytest.mark.parametrize("cut", ["audit", "outcome"])
def test_a_process_cut_while_an_opening_is_proven_never_sends_it(cut: str, bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    writes = bench.audit.writes if cut == "audit" else bench.outcomes.writes
    writes.die = True
    with pytest.raises(Cut):
        bench.sender.take()
    writes.die = False
    bench.restart()
    bench.comes_back(wanted)
    assert bench.sender.take() is Intake.TAKEN
    assert (bench.judged, bench.sent) == ([wanted.intent_id], [])
    assert bench.events(wanted) == ["order_command.issued"]  # aucun refus « déjà servie »


# --- intentions perdues -----------------------------------------------------------------------------------------------


def test_an_expired_intent_without_a_trace_is_lost_before_anything_else(bencher: Bencher) -> None:
    """Message abandonné par la file, ou jamais arrivé : la base ne porte que l'intention."""
    bench = bencher(lost := intent(), fresh := intent(created_at=AT, expires_at=AT + timedelta(minutes=5)))
    bench.queue.ready = bench.queue.ready[1:]
    bench.clock.advance(60)
    assert bench.sender.take() is Intake.TAKEN
    assert (bench.events(lost), bench.outcomes.of(lost)) == (["entry_intent.lost"], EntryOutcome.LOST)
    assert bench.sent == [fresh.intent_id]


def test_an_unreadable_message_is_lost_once_its_intent_expires(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.queue.ready = [bench.message(wanted, body={"intent_id": "x"})]
    assert bench.sender.take() is Intake.FAILED
    assert bench.outcomes.of(wanted) is None
    bench.clock.advance(60)
    assert bench.sender.take() is Intake.EMPTY
    assert bench.outcomes.of(wanted) is EntryOutcome.LOST


@pytest.mark.parametrize("broken", ["audit", "outcome", "reading"])
def test_a_loss_that_cannot_be_recorded_holds_the_entries(broken: str, bencher: Bencher) -> None:
    bench = bencher(lost := intent(), fresh := intent(created_at=AT, expires_at=AT + timedelta(minutes=5)))
    bench.queue.ready = bench.queue.ready[1:]
    bench.clock.advance(60)
    place = {"audit": bench.audit.writes, "outcome": bench.outcomes.writes, "reading": bench.outcomes.reads}[broken]
    place.fail = True
    assert [bench.sender.take() for _ in range(3)] == [Intake.FAILED] * 3
    assert (bench.judged, len(bench.queue.ready)) == ([], 1)
    place.fail = False
    assert bench.sender.take() is Intake.TAKEN
    assert (bench.events(lost), bench.sent) == (["entry_intent.lost"], [fresh.intent_id])  # un seul événement


def test_the_sweep_leaves_a_live_or_commanded_intent_alone(bencher: Bencher) -> None:
    bench = bencher(live := intent(expires_at=NOW + timedelta(minutes=10)), commanded := intent())
    bench.queue.ready = bench.queue.ready[1:]
    bench.audit.writes.fail = True
    bench.sender.take()  # ouverture écrite, sans audit ni issue : laissée au journal des commandes
    bench.audit.writes.fail = False
    bench.clock.advance(120)
    assert bench.sender.settle()
    assert (bench.outcomes.of(live), bench.outcomes.of(commanded)) == (None, None)
    assert bench.events(live) + bench.events(commanded) == []


def test_the_sweep_leaves_an_outcome_still_due_to_its_own_writing(bencher: Bencher) -> None:
    """Refusée, son issue en échec, puis échue : elle reste un refus. Le balayage ne la déclare pas perdue."""
    bench = bencher(wanted := intent())
    bench.rejects.add(wanted.intent_id)
    bench.outcomes.writes.fail = True
    assert bench.sender.take() is Intake.FAILED
    bench.clock.advance(120)
    assert not bench.sender.settle()
    assert bench.events(wanted) == ["order_command.refused"]
    bench.outcomes.writes.fail = False
    assert bench.sender.settle()
    assert (bench.events(wanted), bench.outcomes.of(wanted)) == (["order_command.refused"], EntryOutcome.REFUSED)


def test_a_proof_the_base_refuses_for_good_ends_as_a_loss(bencher: Bencher) -> None:
    """Intention modifiée dans la file : son refus ne prouve rien en base. Il retient les entrées, puis la perte est
    dite. Un message ne peut donc pas bloquer un compte sans fin."""
    bench = bencher(wanted := intent())
    changed = wanted.model_copy(update={"account_ref": "xm-demo-b"})
    bench.queue.ready = [bench.message(changed)]
    assert [bench.sender.take(), bench.sender.take()] == [Intake.FAILED, Intake.FAILED]
    bench.clock.advance(60)
    assert bench.sender.settle()
    assert bench.outcomes.of(wanted) is EntryOutcome.LOST


def test_the_loss_is_recorded_as_soon_as_its_proof_is_given_up(bencher: Bencher) -> None:
    """Le balayage vient d'avoir lieu : la perte s'inscrit quand même avant l'intention suivante."""
    bench = bencher(wanted := intent(), fresh := intent(created_at=AT, expires_at=AT + timedelta(minutes=5)))
    changed = wanted.model_copy(update={"account_ref": "xm-demo-b"})
    bench.queue.ready = [bench.message(changed), bench.message(fresh)]
    bench.clock.advance(57)
    assert bench.sender.take() is Intake.FAILED
    bench.clock.advance(3)  # moins qu'une période de balayage
    assert bench.sender.take() is Intake.TAKEN
    assert (bench.outcomes.of(wanted), bench.sent) == (EntryOutcome.LOST, [fresh.intent_id])


def test_the_expiry_of_a_changed_message_is_never_believed(bencher: Bencher) -> None:
    """L'échéance qui compte est celle de la base : un message ne retient pas le compte au-delà."""
    bench = bencher(wanted := intent())
    changed = wanted.model_copy(update={"account_ref": "xm-demo-b", "expires_at": NOW + timedelta(days=30)})
    bench.queue.ready = [bench.message(changed)]
    assert [bench.sender.take(), bench.sender.take()] == [Intake.FAILED, Intake.FAILED]
    bench.clock.advance(60)
    assert bench.sender.settle()
    assert bench.outcomes.of(wanted) is EntryOutcome.LOST


def test_a_message_that_names_the_intent_of_another_account_holds_nothing(bencher: Bencher) -> None:
    bench = bencher(other := intent(account_ref="xm-demo-b"))
    bench.queue.ready = [bench.message(other.model_copy(update={"account_ref": A}))]
    assert [bench.sender.take(), bench.sender.take()] == [Intake.TAKEN, Intake.EMPTY]
    assert (bench.outcomes.of(other), bench.sent) == (None, [])


def test_a_refused_proof_stays_due_while_the_base_cannot_be_read(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.queue.ready = [bench.message(wanted.model_copy(update={"account_ref": "xm-demo-b"}))]
    assert bench.sender.take() is Intake.FAILED
    bench.clock.advance(60)
    bench.outcomes.reads.fail = True
    assert not bench.sender.settle()
    assert not bench.acked(wanted)


def test_many_losses_are_recorded_over_several_passes(bencher: Bencher) -> None:
    """Une base ancienne ne retarde pas les sorties : un maximum par appel, et les entrées attendent la fin."""
    lost = [intent() for _ in range(SWEEP_LIMIT + 1)]
    bench = bencher(*lost)
    bench.queue.ready = []
    bench.clock.advance(60)
    assert not bench.sender.settle()
    assert len(bench.outcomes.rows) == SWEEP_LIMIT
    assert bench.sender.settle()
    assert len(bench.outcomes.rows) == SWEEP_LIMIT + 1


def test_the_sweep_runs_at_the_start_then_at_its_period(bencher: Bencher) -> None:
    bench = bencher()
    bench.sender.settle()
    first = bench.outcomes.reads.tried
    bench.sender.settle()
    assert (first, bench.outcomes.reads.tried) == (1, 1)
    bench.clock.advance(SWEEP.total_seconds())
    bench.sender.settle()
    assert bench.outcomes.reads.tried == 2


# --- démarrage --------------------------------------------------------------------------------------------------------


def earlier(bench: ProofBench) -> EarlierIntents:
    return EarlierIntents(bench.judge, waiting=lambda: bench.proofs.waiting_before(AT))


def test_at_the_start_an_earlier_intent_without_an_outcome_holds_the_others(bencher: Bencher) -> None:
    bench = bencher(earlier_one := intent(), wanted := intent(created_at=AT, expires_at=AT + timedelta(minutes=5)))
    judge = earlier(bench).judge
    held = judge(wanted)
    assert isinstance(held, NotJudged)
    assert held.code is NotJudgedCode.EARLIER_INTENT_UNPROVEN
    assert isinstance(judge(earlier_one), Judged)  # la dernière qui reste est jugée : le compte ne se bloque pas
    bench.proofs.not_judged(earlier_one, NotJudgedCode.SERVICE_ERROR, None).write()
    assert isinstance(judge(wanted), Judged)


def test_a_refusal_stays_a_refusal_while_an_earlier_intent_waits(bencher: Bencher) -> None:
    bench = bencher(intent(), wanted := intent())
    bench.answers[wanted.intent_id] = refusal = Judged(
        A, _rejected_risk(wanted.intent_id), compliance(wanted.intent_id)
    )
    assert earlier(bench).judge(wanted) is refusal


def test_once_the_earlier_intents_are_settled_the_base_is_not_read_again(bencher: Bencher) -> None:
    bench = bencher(wanted := intent(created_at=AT, expires_at=AT + timedelta(minutes=5)))
    judge = earlier(bench).judge
    judge(wanted)
    judge(wanted)
    assert bench.outcomes.reads.tried == 1


def test_unread_earlier_intents_are_not_an_empty_list(bencher: Bencher) -> None:
    bench = bencher(wanted := intent())
    bench.outcomes.reads.fail = True
    held = earlier(bench).judge(wanted)
    assert isinstance(held, NotJudged)
    assert (held.code, held.cause) == (NotJudgedCode.READ_FAILED, ReadPiece.EARLIER_OUTCOMES)


# --- dans la boucle ---------------------------------------------------------------------------------------------------


def test_an_exit_leaves_while_a_proof_is_due(bencher: Bencher, monkeypatch: pytest.MonkeyPatch) -> None:
    bench = bencher(wanted := intent())
    bench.rejects.add(wanted.intent_id)
    bench.audit.writes.fail = True
    loop = LoopBench()
    monkeypatch.setattr(loop.steps, "take_intent", bench.sender.take)
    assert loop.loop.run_once().health is PassHealth.DEGRADED
    loop.steps.due = (CLOSE,)
    loop.again()
    report = loop.loop.run_once()
    assert "exit:7" in loop.steps.calls
    assert (report.held_exits, report.health) == ((), PassHealth.DEGRADED)
