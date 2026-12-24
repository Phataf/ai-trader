"""Une intention d'entrée a une issue **et** l'audit de cette issue : ce que le contrôle écrit, et dans quel ordre.

- une trace due se reprend où elle s'était arrêtée : l'événement d'audit n'est jamais écrit deux fois ;
- un refus d'assemblage n'a son issue qu'avec ses deux décisions en base ;
- une ouverture dont l'audit ou l'issue échoue n'est jamais rendue, et rien n'est réessayé ;
- aucun texte libre au journal ni à l'audit.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from tests.entry_proof_support import AT, ProofBench
from tests.factories import intent
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import _rejected_risk, compliance
from traderia.control.commands import CommandRefusedError
from traderia.control.entry_proofs import OwedProof
from traderia.control.issuance import OpeningNotAuditedError
from traderia.core.contracts import OrderCommand, TradeIntent
from traderia.storage.db.entry_outcomes import EntryOutcome, EntryOutcomeError, OutcomeRefusal, OutcomeRefusedError

pytestmark = pytest.mark.unit


class Code(StrEnum):
    READ_FAILED = "READ_FAILED"
    BROKER = "BROKER"


def refused(bench: ProofBench, wanted: TradeIntent) -> OwedProof:
    """Le refus du Risk Engine, tel que l'émetteur le lève, puis la trace qui lui reste due."""
    first, second = _rejected_risk(wanted.intent_id), compliance(wanted.intent_id)
    with pytest.raises(CommandRefusedError) as caught:
        bench.issuer.issue(intent=wanted, risk=first, compliance=second, now=AT)
    return bench.proofs.refusal(wanted, first, second, caught.value)


# --- refus ------------------------------------------------------------------------------------------------------------


def test_a_refusal_has_one_event_and_one_outcome(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = ProofBench(monkeypatch, tmp_path, wanted := intent())
    owed = refused(bench, wanted)
    owed.write()
    owed.write()  # la même trace, écrite de nouveau, n'ajoute rien
    assert bench.events(wanted) == ["order_command.refused"]
    assert bench.outcomes.of(wanted) is EntryOutcome.REFUSED
    assert len(bench.store.decisions()) == 2


def test_an_audit_that_failed_is_written_once_when_it_comes_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = ProofBench(monkeypatch, tmp_path, wanted := intent())
    bench.audit.writes.fail = True
    owed = refused(bench, wanted)
    with pytest.raises(OSError, match="texte-interne"):
        owed.write()
    assert (bench.events(wanted), bench.outcomes.of(wanted)) == ([], None)
    bench.audit.writes.fail = False
    owed.write()
    assert (bench.events(wanted), bench.outcomes.of(wanted)) == (["order_command.refused"], EntryOutcome.REFUSED)


def test_an_outcome_that_failed_never_adds_a_second_event(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = ProofBench(monkeypatch, tmp_path, wanted := intent())
    owed = refused(bench, wanted)
    bench.outcomes.writes.fail = True
    for _ in range(3):
        with pytest.raises(EntryOutcomeError):
            owed.write()
    bench.outcomes.writes.fail = False
    owed.write()
    assert bench.events(wanted) == ["order_command.refused"]
    assert bench.outcomes.of(wanted) is EntryOutcome.REFUSED


def test_an_assembly_refusal_waits_for_its_two_decisions(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Les décisions s'écrivent au mieux pendant l'émission. Manquantes, elles sont dues avant l'issue."""
    bench = ProofBench(monkeypatch, tmp_path, wanted := intent())
    bench.store.breaks_on = "commit"
    owed = refused(bench, wanted)
    with pytest.raises(Exception, match="texte venu de la base"):
        owed.write()
    assert (bench.store.decisions(), bench.outcomes.of(wanted)) == ([], None)
    bench.store.breaks_on = None
    owed.write()
    assert len(bench.store.decisions()) == 2
    assert bench.outcomes.of(wanted) is EntryOutcome.REFUSED
    assert bench.events(wanted) == ["order_command.refused"]


def test_an_intent_the_base_does_not_know_keeps_its_refusal_in_the_audit_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = ProofBench(monkeypatch, tmp_path)
    wanted = intent()
    refused(bench, wanted).write()  # rien ne reste dû : la règle ne porte que sur les intentions enregistrées
    assert bench.events(wanted) == ["order_command.refused"]
    assert bench.outcomes.rows == {}


def test_a_replay_leaves_the_outcome_of_the_opening_alone(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = ProofBench(monkeypatch, tmp_path, wanted := intent())
    bench.issuer.issue(intent=wanted, risk=risk(wanted.intent_id), compliance=compliance(wanted.intent_id), now=AT)
    first, second = risk(wanted.intent_id), compliance(wanted.intent_id)
    with pytest.raises(CommandRefusedError) as caught:
        bench.issuer.issue(intent=wanted, risk=first, compliance=second, now=AT)
    bench.proofs.refusal(wanted, first, second, caught.value).write()
    assert bench.outcomes.of(wanted) is EntryOutcome.ISSUED


# --- non jugée, perdue ------------------------------------------------------------------------------------------------


def test_an_unjudged_intent_is_audited_with_codes_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = ProofBench(monkeypatch, tmp_path, wanted := intent())
    bench.proofs.not_judged(wanted, Code.READ_FAILED, Code.BROKER).write()
    [event] = bench.log.events()
    assert (event.category, event.action, event.subject_id) == (
        "ORDER",
        "entry_intent.not_judged",
        str(wanted.intent_id),
    )
    assert event.payload == {"account_ref": wanted.account_ref, "code": "READ_FAILED", "cause": "BROKER"}
    assert bench.outcomes.of(wanted) is EntryOutcome.NOT_JUDGED


def test_a_lost_intent_is_recorded_only_after_its_expiry(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = ProofBench(monkeypatch, tmp_path, wanted := intent())
    [opened] = bench.outcomes.unresolved(wanted.account_ref)
    early = bench.proofs.loss(opened)
    with pytest.raises(OutcomeRefusedError) as caught:
        early.write()
    assert caught.value.refusal is OutcomeRefusal.NOT_YET_EXPIRED
    bench.clock.advance(60)
    early.write()
    assert bench.events(wanted) == ["entry_intent.lost"]
    assert bench.outcomes.of(wanted) is EntryOutcome.LOST


def test_an_outcome_never_changes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Refusée puis perdue, ou l'inverse : la première issue reste, et rien ne reste dû."""
    bench = ProofBench(monkeypatch, tmp_path, wanted := intent())
    [opened] = bench.outcomes.unresolved(wanted.account_ref)
    refused(bench, wanted).write()
    bench.clock.advance(60)
    bench.proofs.loss(opened).write()
    assert bench.outcomes.of(wanted) is EntryOutcome.REFUSED


# --- ouverture --------------------------------------------------------------------------------------------------------


def test_an_opening_is_returned_with_its_own_outcome(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bench = ProofBench(monkeypatch, tmp_path, wanted := intent())
    signed = bench.issuer.issue(
        intent=wanted, risk=risk(wanted.intent_id), compliance=compliance(wanted.intent_id), now=AT
    )
    assert bench.outcomes.rows[wanted.intent_id][:2] == (EntryOutcome.ISSUED, signed.command_id)
    assert bench.events(wanted) == ["order_command.issued"]


@pytest.mark.parametrize("broken", ["audit", "outcome"])
def test_an_opening_without_its_whole_proof_is_never_returned(
    broken: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bench = ProofBench(monkeypatch, tmp_path, wanted := intent())
    writes = bench.audit.writes if broken == "audit" else bench.outcomes.writes
    writes.fail = True
    with capture_logs() as logs, pytest.raises(OpeningNotAuditedError) as caught:
        bench.issuer.issue(intent=wanted, risk=risk(wanted.intent_id), compliance=compliance(wanted.intent_id), now=AT)
    assert writes.tried == 1  # aucune seconde tentative
    assert bench.outcomes.of(wanted) is None
    assert len(bench.store.of(OrderCommand)) == 1  # écrite, retenue, elle expirera
    assert "critical" in {log["log_level"] for log in logs}
    assert "texte-interne" not in repr(logs) + str(caught.value)
    assert (caught.value.__cause__, caught.value.__context__) == (None, None)


def test_an_issuer_without_the_store_of_outcomes_keeps_the_audit_rule(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Sans magasin des issues, l'émetteur écrit et audite comme avant. En base, une telle ouverture ne part pas."""
    bench = ProofBench(monkeypatch, tmp_path, wanted := intent())
    monkeypatch.setattr(bench.issuer, "_outcomes", None)
    bench.issuer.issue(intent=wanted, risk=risk(wanted.intent_id), compliance=compliance(wanted.intent_id), now=AT)
    assert (bench.events(wanted), bench.outcomes.rows) == (["order_command.issued"], {})
