"""Une intention du service **simulé** : réclamée, jugée, signée, envoyée, puis acquittée ; au plus une commande.

- un jugement impossible ou un refus ne signe rien, et l'intention ne revient pas ;
- une ouverture dont l'audit a échoué ne part jamais, n'est pas retentée et ne retient pas les sorties ;
- une intention rejouée après une coupure ne donne jamais une seconde commande ;
- une erreur de l'envoi remonte à la boucle, qui arrête le compte.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import create_autospec

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.factories import NOW, command, intent
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import compliance
from tests.unit.test_control_service_loop import CLOSE
from tests.unit.test_control_service_loop import Bench as LoopBench
from traderia.control.commands import CommandRefusedError
from traderia.control.entry_proofs import EntryProofs, OwedProof
from traderia.control.issuance import CommandReplayError, OpeningNotAuditedError
from traderia.control_service.loop import Intake, PassHealth, Step
from traderia.control_service.outcomes import Judged, Judgement, NotJudged, NotJudgedCode
from traderia.core.contracts import ComplianceDecision, OrderCommand, RiskDecision, TradeIntent
from traderia.core.contracts.enums import ComplianceStatus
from traderia.core.ports import FixedClock
from traderia.runtime.entry_sending import SignedEntrySender
from traderia.storage.db.queues import LeaseLostError, Message

pytestmark = pytest.mark.unit

A = "xm-demo-a"
DOWN = OperationalError("SELECT", {}, OSError("texte-interne"))


class Queue:
    """File en mémoire, avec les règles de ``PgQueue`` : un message non acquitté revient après son bail."""

    def __init__(self, *intents: TradeIntent) -> None:
        self.ready = [self.message(item) for item in intents]
        self.claimed: list[Message] = []
        self.acked: list[int] = []
        self.failed: list[tuple[int, str]] = []
        self.claim_error: Exception | None = None
        self.ack_error: Exception | None = None

    @staticmethod
    def message(item: TradeIntent, **over: Any) -> Message:
        fields: dict[str, Any] = {
            "message_id": item.intent_id.int % 10_000,
            "queue": "control.intents",
            "dedup_key": str(item.intent_id),
            "body": item.model_dump(mode="json"),
            "attempts": 1,
            "max_attempts": 5,
            "claimed_by": "control",
            "lease_until": NOW + timedelta(seconds=30),
        }
        fields.update(over)
        return Message(**fields)

    def claim(self, worker: str, *, limit: int = 1) -> list[Message]:
        assert limit == 1  # une seule à la fois : les sorties passent entre deux passages
        if self.claim_error is not None:
            raise self.claim_error
        taken, self.ready = self.ready[:1], self.ready[1:]
        self.claimed += taken
        return taken

    def ack(self, message: Message) -> None:
        if self.ack_error is not None:
            raise self.ack_error
        self.acked.append(message.message_id)

    def fail(self, message: Message, error: str, *, retry_after: timedelta | None = None) -> bool:
        del retry_after
        self.failed.append((message.message_id, error))
        return True


class World:
    def __init__(self, *intents: TradeIntent) -> None:
        self.queue = Queue(*intents)
        self.done: list[str] = []
        self.judgement: Judgement | None = None  # ``None`` : accepté
        self.issue_error: Exception | None = None
        self.send_error: Exception | None = None
        self.kept: list[tuple[RiskDecision, ComplianceDecision]] = []
        proofs = create_autospec(EntryProofs, instance=True)  # toujours écrites : pannes dans test_runtime_entry_proofs
        proofs.settled.return_value, proofs.overdue.return_value = False, ()
        proofs.refusal.return_value = proofs.not_judged.return_value = create_autospec(OwedProof, instance=True)
        self.sender = SignedEntrySender(
            account_ref=A,
            queue=self.queue,
            worker="control",
            judge=self.judge,
            issuer=self,
            send=self.send,
            clock=FixedClock(NOW),
            proofs=proofs,
            sweep_period=timedelta(seconds=5),
        )

    def judge(self, wanted: TradeIntent) -> Judgement:
        self.done.append("judge")
        if self.judgement is not None:
            return self.judgement
        return Judged(A, risk(wanted.intent_id), compliance(wanted.intent_id))

    def issue(
        self, *, intent: TradeIntent, risk: RiskDecision, compliance: ComplianceDecision, now: Any
    ) -> OrderCommand:
        assert now == NOW
        self.done.append("issue")
        self.kept.append((risk, compliance))
        if self.issue_error is not None:
            raise self.issue_error
        return command(intent_id=intent.intent_id)

    def send(self, signed: OrderCommand) -> object:
        self.done.append("send")
        if self.send_error is not None:
            raise self.send_error
        return signed


def test_an_accepted_intent_is_judged_signed_sent_then_acknowledged() -> None:
    world = World(intent())
    assert world.sender.take() is Intake.TAKEN
    assert world.done == ["judge", "issue", "send"]
    assert len(world.queue.acked) == 1
    assert world.sender.take() is Intake.EMPTY


def test_an_unjudged_intent_signs_nothing_and_does_not_come_back() -> None:
    world = World(wanted := intent())
    world.judgement = NotJudged(A, wanted.intent_id, NotJudgedCode.MANDATE_MISSING)
    assert world.sender.take() is Intake.TAKEN
    assert world.done == ["judge"]
    assert len(world.queue.acked) == 1


def test_a_refused_intent_goes_to_the_issuer_that_audits_it_and_is_never_sent() -> None:
    """L'émetteur écrit ``order_command.refused`` à l'audit : le refus garde une trace, avec ses décisions."""
    world = World(wanted := intent())
    refused = compliance(
        wanted.intent_id,
        status=ComplianceStatus.REJECTED,
        checks=({"rule_id": "compliance.rate", "passed": False, "detail": "x"},),
    )
    world.judgement = Judged(A, risk(wanted.intent_id), refused)
    world.issue_error = CommandRefusedError("intention refusée par le Compliance Engine")
    assert world.sender.take() is Intake.TAKEN
    assert world.done == ["judge", "issue"]
    assert world.kept[0][1] is refused
    assert len(world.queue.acked) == 1


def test_a_replayed_intent_never_gives_a_second_command() -> None:
    world = World(intent())
    world.issue_error = CommandReplayError("intention déjà consommée")
    assert world.sender.take() is Intake.TAKEN
    assert "send" not in world.done
    assert len(world.queue.acked) == 1


def test_an_opening_that_was_not_audited_is_never_sent_nor_tried_again() -> None:
    world = World(intent())
    world.issue_error = OpeningNotAuditedError("audit en échec")
    assert world.sender.take() is Intake.TAKEN
    assert world.done == ["judge", "issue"]
    assert (len(world.queue.acked), world.queue.failed) == (1, [])
    assert world.sender.take() is Intake.EMPTY
    assert world.done == ["judge", "issue"]


@pytest.mark.parametrize("change", [{"body": {"intent_id": "x"}}, {"dedup_key": "autre-cle"}])
def test_an_unreadable_message_is_never_judged(change: dict[str, Any]) -> None:
    world = World()
    world.queue.ready = [Queue.message(intent(), **change)]
    with capture_logs() as logs:
        assert world.sender.take() is Intake.FAILED
    assert world.done == []
    assert len(world.queue.failed) == 1
    assert [log["log_level"] for log in logs] == ["error"]


@pytest.mark.parametrize("error", [DOWN])
def test_a_base_that_fails_while_signing_sends_nothing_and_lets_the_message_come_back(error: Exception) -> None:
    """Écrite ou non, on ne le sait pas : au retour, l'unicité de l'intention refuse une seconde commande."""
    world = World(intent())
    world.issue_error = error
    with capture_logs() as logs:
        assert world.sender.take() is Intake.FAILED
    assert "send" not in world.done
    assert (world.queue.acked, len(world.queue.failed)) == ([], 1)
    assert "texte-interne" not in repr(logs) + repr(world.queue.failed)


def test_an_unreachable_queue_takes_nothing() -> None:
    world = World(intent())
    world.queue.claim_error = DOWN
    with capture_logs() as logs:
        assert world.sender.take() is Intake.FAILED
    assert world.done == []
    assert [log["log_level"] for log in logs] == ["error"]


@pytest.mark.parametrize("error", [LeaseLostError("bail perdu"), DOWN])
def test_an_acknowledgement_that_fails_never_sends_again(error: Exception) -> None:
    world = World(intent())
    world.queue.ack_error = error
    assert world.sender.take() is Intake.FAILED
    assert world.done.count("send") == 1


def test_an_error_of_the_sending_is_raised_to_the_loop() -> None:
    world = World(intent())
    world.send_error = RuntimeError("défaut")
    with pytest.raises(RuntimeError):
        world.sender.take()
    assert world.queue.acked == []


# --- dans la boucle ---------------------------------------------------------------------------------------------------


def test_the_loop_goes_on_after_an_opening_that_was_not_audited(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ni nouvel essai, ni sortie retenue, ni autre compte touché."""
    world, other = World(intent()), World(intent())
    world.issue_error = OpeningNotAuditedError("audit en échec")
    ours, theirs = LoopBench(), LoopBench()
    monkeypatch.setattr(ours.steps, "take_intent", world.sender.take)
    monkeypatch.setattr(theirs.steps, "take_intent", other.sender.take)

    assert ours.loop.run_once().health is PassHealth.HEALTHY
    assert world.done == ["judge", "issue"]

    ours.steps.due = (CLOSE,)
    ours.again()
    second = ours.loop.run_once()
    assert "exit:7" in ours.steps.calls
    assert second.held_exits == ()
    assert second.health is PassHealth.HEALTHY
    assert world.done == ["judge", "issue"]

    assert theirs.loop.run_once().intents == 1
    assert other.done == ["judge", "issue", "send"]


def test_a_queue_that_cannot_be_read_degrades_the_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    """Injoignable n'est pas vide : l'écran ne montre pas un service sain qui ne lit plus rien."""
    world, bench = World(intent()), LoopBench()
    world.queue.claim_error = DOWN
    monkeypatch.setattr(bench.steps, "take_intent", world.sender.take)
    report = bench.loop.run_once()
    assert (report.health, report.failed) == (PassHealth.DEGRADED, (Step.INTENTS,))
    world.queue.claim_error = None
    assert bench.loop.run_once().intents == 1
    assert bench.loop.run_once().health is PassHealth.HEALTHY
