"""Journal durable : écrire avant d'agir, reprise sans doublon, pas de second avis, altération détectée."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from traderia.agent.decision.archive import DecisionArchive, DecisionRequest, ExpiredIntentError, StoredRecord
from traderia.agent.decision.journal import JournalError
from traderia.agent.decision.opinion import ExpertOpinion, OpinionFailure, OptionOpinion
from traderia.agent.decision.options import Excerpt
from traderia.agent.evaluation.scenarios import generate, scenario_rules
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import FixedClock
from traderia.storage.chained_log import ChainedLog, ChainIntegrityError

pytestmark = pytest.mark.unit

RULES = scenario_rules()
SCENARIOS = generate()
DOSSIER = replace(next(s for s in SCENARIOS if s.truth.family == "EDGE").dossier, excerpts=())
NOW = DOSSIER.snapshot.as_of
FACT = next(f for f in DOSSIER.snapshot.facts if f.kind == "TECHNICAL")
REQUEST = DecisionRequest("trader-b", "sim-lab", "0.1.0", NOW, timedelta(seconds=3))


def view(reason: str = "motif", **over: Any) -> ExpertOpinion:
    fields = {"option_id": "option-1", "verdict": "SUPPORT", "win_probability": "0.99", "reason": reason}
    return ExpertOpinion(options=(OptionOpinion.model_validate(fields | {"cited_fact_ids": [FACT.fact_id]}),), **over)


def archive(path: Path, late: timedelta = timedelta(0)) -> DecisionArchive:
    return DecisionArchive(ChainedLog(path), FixedClock(NOW + late))


def test_an_entry_holds_everything_needed_to_explain_the_decision(tmp_path: Path) -> None:
    book = archive(tmp_path / "decisions.jsonl", timedelta(seconds=1))
    result = book.decide(DOSSIER, view(), RULES, REQUEST)
    (entry,) = book.entries()
    assert result.intent is not None and entry.record == result
    assert entry.recorded_at == NOW + timedelta(seconds=1)
    inputs = entry.inputs
    facts = inputs["snapshot"]["facts"]
    assert {f["fact_id"] for f in facts} == {str(f.fact_id) for f in DOSSIER.snapshot.facts}
    assert all(f["data_origin"] and "source_refs" in f for f in facts)
    (option,) = inputs["options"]
    assert option["sample_trades"] == DOSSIER.options[0].sample_trades and option["evidence_origin"] == "SIMULATED"
    assert inputs["rules"]["version"] == RULES.version and inputs["request"]["prompt_version"] == "0.1.0"
    assert inputs["opinion"]["options"][0]["reason"] == "motif"
    assert result.decision.data_origin is DataOrigin.SIMULATED


def test_an_abstention_is_written_with_its_reasons(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    result = archive(path).decide(DOSSIER, OpinionFailure("UNAVAILABLE"), RULES, REQUEST)
    body = json.loads(path.read_text(encoding="utf-8"))["body"]
    assert result.intent is None and result.decision.action == "ABSTAIN"
    assert body["reasons"] == ["opinion-unavailable"] and body["inputs"]["opinion"] == {"kind": "UNAVAILABLE"}


def test_a_restart_returns_the_same_decision_without_a_second_entry(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    first = archive(path).decide(DOSSIER, view(), RULES, REQUEST)
    again = archive(path, timedelta(minutes=1)).decide(DOSSIER, view(), RULES, REQUEST)
    assert again == first and len(archive(path).entries()) == 1
    other = archive(tmp_path / "other.jsonl").decide(DOSSIER, view(), RULES, REQUEST)
    assert other == first  # identifiants tirés du contenu, pas du hasard


@pytest.mark.parametrize("change", ["opinion", "rules", "time", "prompt"])
def test_the_same_snapshot_is_not_judged_twice(tmp_path: Path, change: str) -> None:
    book = archive(tmp_path / "decisions.jsonl", timedelta(minutes=1))
    book.decide(DOSSIER, OpinionFailure("INVALID"), RULES, REQUEST)
    outcome = view() if change == "opinion" else OpinionFailure("INVALID")
    rules = replace(RULES, min_net_expected_r=Decimal("0.01")) if change == "rules" else RULES
    request = replace(
        REQUEST,
        decided_at=NOW + timedelta(seconds=1) if change == "time" else NOW,
        prompt_version="0.1.1" if change == "prompt" else "0.1.0",
    )
    with pytest.raises(JournalError, match="second avis"):
        book.decide(DOSSIER, outcome, rules, request)
    assert len(book.entries()) == 1
    book.decide(DOSSIER, outcome, rules, replace(request, experiment_id="trader-c"))  # un autre trader juge pour lui


def key(experiment: str = "trader-b") -> dict[str, Any]:
    return {
        "account_ref": "sim-lab",
        "experiment_id": experiment,
        "snapshot_sha256": DOSSIER.snapshot.content_sha256(),
    }


def test_a_caller_stopped_before_the_answer_finds_its_decision_again(tmp_path: Path) -> None:
    """Écrite puis perdue : décider de nouveau à une autre heure est refusé, la retrouver ne l'est pas."""
    path = tmp_path / "decisions.jsonl"
    assert archive(path).recover(**key()) is None
    lost = archive(path).decide(DOSSIER, view(), RULES, REQUEST)
    after = archive(path, timedelta(seconds=30))
    with pytest.raises(JournalError, match="second avis"):
        after.decide(DOSSIER, view(), RULES, replace(REQUEST, decided_at=NOW + timedelta(seconds=30)))
    assert after.recover(**key()) == lost and len(after.entries()) == 1
    assert after.recover(**key("trader-c")) is None and after.recover(**key(), replay=True) is None


def test_an_expired_intent_is_never_handed_over(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    intent = archive(path).decide(DOSSIER, view(), RULES, REQUEST).intent
    assert intent is not None
    life = intent.expires_at - NOW
    assert archive(path, life - timedelta(microseconds=1)).recover(**key()) is not None
    late = archive(path, life)
    with pytest.raises(ExpiredIntentError):
        late.recover(**key())
    with pytest.raises(ExpiredIntentError):
        late.decide(DOSSIER, view(), RULES, REQUEST)
    assert len(late.entries()) == 1
    slow = archive(tmp_path / "slow.jsonl", life)  # première écriture déjà trop tardive : la trace reste, sans suite
    with pytest.raises(ExpiredIntentError):
        slow.decide(DOSSIER, view(), RULES, REQUEST)
    assert len(slow.entries()) == 1


def test_a_clock_behind_the_entry_hands_over_nothing(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    written = archive(path, timedelta(seconds=10)).decide(DOSSIER, view(), RULES, REQUEST)
    behind = archive(path, timedelta(seconds=10) - timedelta(microseconds=1))  # après la décision, avant l'écriture
    with pytest.raises(JournalError, match="antérieure à l'écriture"):
        behind.recover(**key())
    with pytest.raises(JournalError, match="antérieure à l'écriture"):
        behind.decide(DOSSIER, view(), RULES, REQUEST)
    assert archive(path, timedelta(seconds=10)).recover(**key()) == written and len(behind.entries()) == 1


def test_an_old_abstention_is_still_readable(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    written = archive(path).decide(DOSSIER, OpinionFailure("UNAVAILABLE"), RULES, REQUEST)
    assert archive(path, timedelta(days=1)).recover(**key()) == written


class _Broken:
    """Support en panne : la lecture marche, l'écriture échoue."""

    def read(self) -> Sequence[StoredRecord]:
        return ()

    def append(self, build: Callable[[Sequence[StoredRecord]], Mapping[str, Any]]) -> StoredRecord:
        build(())
        raise OSError("disque plein")


def test_no_intent_leaves_without_its_entry() -> None:
    with pytest.raises(OSError, match="disque plein"):
        DecisionArchive(_Broken(), FixedClock(NOW)).decide(DOSSIER, view(), RULES, REQUEST)


def test_a_clock_that_steps_back_writes_nothing(tmp_path: Path) -> None:
    book = archive(tmp_path / "decisions.jsonl", timedelta(microseconds=-1))
    with pytest.raises(JournalError, match="horloge"):
        book.decide(DOSSIER, view(), RULES, REQUEST)
    assert book.entries() == ()


def test_external_text_never_reaches_the_journal(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    external = "Texte sous droits de la dépêche"
    source = next(ref for f in DOSSIER.snapshot.facts for ref in f.source_refs)
    dossier = replace(DOSSIER, excerpts=(Excerpt(source, external),))
    result = archive(path).decide(dossier, view(external, uncertainties=(external,)), RULES, REQUEST)
    assert external not in path.read_text(encoding="utf-8") and source in path.read_text(encoding="utf-8")
    assert result.decision.uncertainties[0].startswith("sha256:")


def test_a_modified_entry_is_detected(tmp_path: Path) -> None:
    path = tmp_path / "decisions.jsonl"
    archive(path).decide(DOSSIER, view(), RULES, REQUEST)
    path.write_text(path.read_text(encoding="utf-8").replace("motif", "autre"), encoding="utf-8", newline="\n")
    with pytest.raises(ChainIntegrityError):
        archive(path).entries()


@pytest.mark.parametrize("field", ["inputs", "reasons", "decision", "digest"])
def test_a_consistent_chain_with_a_false_content_is_detected_too(tmp_path: Path, field: str) -> None:
    good = tmp_path / "good.jsonl"
    archive(good).decide(DOSSIER, view(), RULES, REQUEST)
    body = json.loads(good.read_text(encoding="utf-8"))["body"]
    body[field] = {
        "inputs": body["inputs"] | {"options": []},
        "reasons": ["no-option"],
        "decision": body["decision"] | {"rationale": "x"},
        "digest": "0" * 64,
    }[field]
    forged = tmp_path / "forged.jsonl"
    ChainedLog(forged).append(lambda _: body)
    with pytest.raises(JournalError):
        archive(forged).entries()
