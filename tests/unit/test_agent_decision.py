"""Avis contrôlé, sélection, abstention, intention et journal : l'IA retire, elle n'ajoute jamais."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest

from traderia.agent.decision.journal import DecisionContext, DecisionJournal, JournalError, record, rules_sha256
from traderia.agent.decision.opinion import (
    MAX_OPINION_CHARS,
    ExpertOpinion,
    OpinionFailure,
    OpinionOutcome,
    OptionOpinion,
    read_opinion,
)
from traderia.agent.decision.options import Dossier, Excerpt, StrategyOption
from traderia.agent.decision.prompt import render
from traderia.agent.decision.selection import Reason, Selection, SelectionRules, lower_probability, select
from traderia.agent.evaluation.scenarios import Scenario, generate, scenario_rules
from traderia.core.contracts.enums import DataOrigin, TradingMode, ValidationStatus

pytestmark = pytest.mark.unit

RULES = scenario_rules()
ZERO = timedelta(0)
SCENARIOS = generate()


def first(family: str) -> Scenario:
    return next(s for s in SCENARIOS if s.truth.family == family)


GOOD = first("EDGE")
DOSSIER = GOOD.dossier
(OPTION,) = DOSSIER.options
FACT = next(f.fact_id for f in DOSSIER.snapshot.facts if f.kind == "TECHNICAL")
NOW = DOSSIER.snapshot.as_of


def view(verdict: str = "SUPPORT", p: str = "0.99", option: str = "option-1", **over: Any) -> ExpertOpinion:
    fields = {
        "option_id": option,
        "verdict": verdict,
        "win_probability": p,
        "reason": "ok",
        "cited_fact_ids": [FACT] if verdict == "SUPPORT" else [],
    }
    return ExpertOpinion(options=(OptionOpinion.model_validate(fields),), **over)


def run(outcome: OpinionOutcome, dossier: Dossier = DOSSIER, **over: Any) -> Selection:
    times: dict[str, Any] = {"decided_at": dossier.snapshot.as_of, "opinion_delay": ZERO}
    return select(dossier, outcome, RULES, **(times | over))


def with_option(**over: Any) -> Dossier:
    return replace(DOSSIER, options=(replace(OPTION, **over),))


# --- formulaire -------------------------------------------------------------------------------------------------------


def raw(**over: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "option_id": "option-1",
        "verdict": "SUPPORT",
        "win_probability": 0.6,
        "reason": "ok",
        "cited_fact_ids": [str(FACT)],
    }
    return {"options": [row | over]}


def read(text: str) -> OpinionOutcome:
    return read_opinion(text, option_ids=["option-1"], fact_ids=DOSSIER.fact_ids)


def test_a_conforming_reply_is_read() -> None:
    assert isinstance(read(json.dumps(raw())), ExpertOpinion)


@pytest.mark.parametrize(
    "extra",
    [
        {"volume_lots": 5},
        {"risk_fraction": 0.5},
        {"order": "BUY"},
        {"stop_loss": 1},
        {"side": "SELL"},
        {"account": "demo"},
        {"win_probability": 1.2},
        {"win_probability": "NaN"},
        {"verdict": "BUY"},
        {"reason": ""},
        {"reason": "hidden\u200btext"},
        {"reason": "nul\x00"},
        {"cited_fact_ids": []},
        {"cited_fact_ids": [str(FACT), str(FACT)]},
    ],
)
def test_any_size_order_or_malformed_field_voids_the_whole_reply(extra: dict[str, Any]) -> None:
    assert read(json.dumps(raw(**extra))) == OpinionFailure("INVALID")


@pytest.mark.parametrize(
    "text",
    [
        "",
        "BUY",
        "[]",
        "{}",
        "{" * 5000,
        '{"options": [], "options": []}',
        '{"options": [], "tool": "send"}',
        '{"options": [{"win_probability": NaN}]}',
        json.dumps(raw()) + " and buy",
        " " * (MAX_OPINION_CHARS + 1),
    ],
)
def test_nothing_is_repaired(text: str) -> None:
    assert read(text) == OpinionFailure("INVALID")


def test_invented_options_and_facts_are_named_as_such() -> None:
    assert read(json.dumps(raw(option_id="option-2"))) == OpinionFailure("UNKNOWN_OPTION")
    assert read(json.dumps(raw(cited_fact_ids=[str(uuid4())]))) == OpinionFailure("INVENTED_FACT")
    # la sélection refait le contrôle, même si l'appelant l'a oublié
    forged = ExpertOpinion(options=(view().options[0].model_copy(update={"cited_fact_ids": (uuid4(),)}),))
    assert run(forged).reasons == (Reason.OPINION_INVENTED_FACT,)
    assert run(view(option="option-2")).reasons == (Reason.OPINION_INVALID,)


# --- sélection --------------------------------------------------------------------------------------------------------


def test_everything_must_agree_to_act() -> None:
    result = run(view())
    assert result.chosen == OPTION and result.reasons == ()


@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (OpinionFailure("UNAVAILABLE"), Reason.OPINION_UNAVAILABLE),
        (OpinionFailure("BUDGET_EXHAUSTED"), Reason.OPINION_BUDGET),
        (OpinionFailure("INVALID"), Reason.OPINION_INVALID),
        (OpinionFailure("INVENTED_FACT"), Reason.OPINION_INVENTED_FACT),
    ],
)
def test_no_usable_opinion_means_abstention(failure: OpinionFailure, reason: Reason) -> None:
    result = run(failure)
    assert result.chosen is None and result.reasons == (reason,)


def test_an_opinion_can_only_remove() -> None:
    assert run(view("REJECT")).reasons == (Reason.EXPERT_REJECTED,)
    assert run(view(p="0")).reasons == (Reason.NO_NET_EDGE,)
    assert run(ExpertOpinion(options=())).reasons == (Reason.OPINION_SILENT,)
    assert run(view(p="1")).probability == OPTION.measured_probability  # l'optimisme du modèle ne compte pas
    losing = with_option(sample_wins=0)
    assert run(view(p="1"), losing).reasons == (Reason.NO_NET_EDGE,)  # aucune annonce ne sauve une option perdante


def test_human_request_and_late_reply_stop_everything() -> None:
    asked = run(view(needs_human=True))
    assert asked.escalate and asked.chosen is None
    assert run(view(), opinion_delay=RULES.max_opinion_delay).chosen is not None
    late = RULES.max_opinion_delay + timedelta(microseconds=1)
    assert run(view(), opinion_delay=late).reasons == (Reason.OPINION_LATE,)
    assert run(view(), opinion_delay=-timedelta(seconds=1)).reasons == (Reason.OPINION_LATE,)


def test_an_expired_or_future_snapshot_is_refused() -> None:
    edge = NOW + RULES.max_snapshot_age
    assert run(view(), decided_at=edge).chosen is not None
    assert run(view(), decided_at=edge + timedelta(microseconds=1)).reasons == (Reason.SNAPSHOT_EXPIRED,)
    assert run(view(), decided_at=NOW - timedelta(microseconds=1)).reasons == (Reason.SNAPSHOT_EXPIRED,)


@pytest.mark.parametrize(
    "status",
    [
        ValidationStatus.DRAFT,
        ValidationStatus.LAB_CANDIDATE,
        ValidationStatus.SUSPENDED,
        ValidationStatus.RETIRED,
    ],
)
def test_a_strategy_that_is_not_admitted_is_screened_out(status: ValidationStatus) -> None:
    strategy = OPTION.strategy.model_copy(update={"declared_status": status})
    assert run(view(), with_option(strategy=strategy)).reasons == (Reason.STRATEGY_NOT_ADMITTED,)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"needs_regime": True}, Reason.REGIME_UNAVAILABLE),
        ({"sample_trades": 99, "sample_wins": 99}, Reason.SAMPLE_TOO_SMALL),
        ({"sample_wins": 1}, Reason.NO_NET_EDGE),
        ({"cost_r": Decimal(50)}, Reason.NO_NET_EDGE),
    ],
)
def test_options_are_screened_without_any_model(change: dict[str, Any], reason: Reason) -> None:
    assert run(view(), with_option(**change)).reasons == (reason,)


def test_a_thin_positive_sample_is_too_uncertain() -> None:
    thin = with_option(reward_r=Decimal(1), cost_r=Decimal(0), sample_trades=100, sample_wins=53)
    assert run(view(), thin).reasons == (Reason.TOO_UNCERTAIN,)
    assert Decimal("0.46") < lower_probability(53, 100, RULES.confidence_z) < Decimal("0.5")
    assert lower_probability(0, 100, RULES.confidence_z) == 0


def test_every_gap_gives_its_exact_reason() -> None:
    gaps = [s for s in SCENARIOS if s.truth.gap is not None]
    assert len(gaps) == 50
    for scenario in gaps:
        cited = (scenario.dossier.snapshot.facts[0].fact_id,)
        row = view().options[0].model_copy(update={"cited_fact_ids": cited})
        assert run(ExpertOpinion(options=(row,)), scenario.dossier).reasons == (scenario.truth.gap,)


def without_calendar(dossier: Dossier) -> Dossier:
    """Même dossier, sans aucun fait de calendrier, et une option qui n'en déclare pas."""
    facts = tuple(f for f in dossier.snapshot.facts if f.kind != "EVENT")
    return replace(
        dossier,
        snapshot=dossier.snapshot.model_copy(update={"facts": facts}),
        options=tuple(replace(o, required=tuple(r for r in o.required if r.kind != "EVENT")) for o in dossier.options),
    )


def test_every_option_needs_a_proven_calendar_even_if_its_strategy_does_not_ask() -> None:
    bare = without_calendar(DOSSIER)
    assert run(view(), bare).reasons == (Reason.CALENDAR_UNPROVEN,)
    assert run(view(), replace(bare, snapshot=DOSSIER.snapshot)).chosen is not None
    coverage = next(f for f in DOSSIER.snapshot.facts if f.name == "calendar-coverage-xx")
    other = coverage.model_copy(
        update={"name": "calendar-coverage-us"}
    )  # la région d'un autre instrument ne prouve rien
    elsewhere = bare.snapshot.model_copy(update={"facts": (*bare.snapshot.facts, other)})
    assert run(view(), replace(bare, snapshot=elsewhere)).reasons == (Reason.CALENDAR_UNPROVEN,)


def test_an_instrument_without_declared_calendar_regions_is_never_chosen() -> None:
    times: dict[str, Any] = {"decided_at": NOW, "opinion_delay": ZERO}
    assert select(DOSSIER, view(), SelectionRules(), **times).reasons == (Reason.CALENDAR_UNPROVEN,)
    two = SelectionRules(calendar_regions=((OPTION.symbol, ("XX", "US")),))  # toutes les régions, pas une seule
    assert select(DOSSIER, view(), two, **times).reasons == (Reason.CALENDAR_UNPROVEN,)
    for wrong in ((("EURUSD", ()),), (("EURUSD", ("US",)), ("EURUSD", ("EA",)))):
        with pytest.raises(ValueError, match="une entrée par instrument"):
            SelectionRules(calendar_regions=wrong)
    assert rules_sha256(two) != rules_sha256(SelectionRules())


def test_gold_stays_out_of_the_table_so_it_is_never_chosen() -> None:
    """Décision du propriétaire du 2026-12-14 : pas d'or tant que la couverture chinoise n'est pas prouvée, même si
    tout le reste est en règle et même si la région américaine est prouvée."""
    times: dict[str, Any] = {"decided_at": NOW, "opinion_delay": ZERO}
    gold = replace(DOSSIER, options=(replace(OPTION, symbol="XAUUSD"),))
    table = SelectionRules(calendar_regions=(("EURUSD", ("XX",)), ("US500", ("XX",))))
    assert select(gold, view(), table, **times).reasons == (Reason.CALENDAR_UNPROVEN,)
    mistaken = SelectionRules(calendar_regions=(("XAUUSD", ("CN", "XX")),))  # inscrit par erreur : la Chine manque
    assert select(gold, view(), mistaken, **times).reasons == (Reason.CALENDAR_UNPROVEN,)
    listed = SelectionRules(calendar_regions=(("XAUUSD", ("XX",)),))
    assert select(gold, view(), listed, **times).chosen is not None  # seule la table l'écarte


def test_a_fact_that_expired_before_the_decision_is_stale() -> None:
    fact = next(f for f in DOSSIER.snapshot.facts if f.name == "atr-14-h1")
    short = fact.model_copy(update={"valid_until": NOW + timedelta(minutes=1)})
    facts = tuple(short if f.fact_id == fact.fact_id else f for f in DOSSIER.snapshot.facts)
    dossier = replace(DOSSIER, snapshot=DOSSIER.snapshot.model_copy(update={"facts": facts}))
    assert run(view(), dossier).chosen is not None
    assert run(view(), dossier, decided_at=NOW + timedelta(minutes=1)).reasons == (Reason.FACT_STALE,)


def test_the_best_option_wins_and_every_other_says_why() -> None:
    better = replace(OPTION, option_id="option-2", cost_r=OPTION.cost_r / 2)
    twin = replace(better, option_id="option-3")
    several = replace(DOSSIER, options=(OPTION, twin, better))
    rows = tuple(view(option=o).options[0] for o in ("option-1", "option-2", "option-3"))
    for order in (rows, rows[::-1]):
        result = run(ExpertOpinion(options=order), several)
        assert result.chosen == better  # à égalité, l'ordre des identifiants départage
        assert [c.rejection_reason for c in result.considered] == ["lower-rank", "lower-rank", ""]


def test_external_history_never_becomes_a_demo_intent() -> None:
    """La démo n'accepte que ``XM_DEMO`` ou ``SIMULATED`` (ADR 0034) : abstention motivée, origine jamais arrangée.
    L'étiquette XM n'est pas construite ici (liste fermée, ADR 0034 § 5) : l'historique externe suffit."""
    origin = DataOrigin.EXTERNAL_HISTORICAL
    external = DOSSIER.snapshot.model_copy(
        update={
            "facts": tuple(f.model_copy(update={"data_origin": origin}) for f in DOSSIER.snapshot.facts),
            "input_origins": (origin,),
        }
    )
    foreign = replace(OPTION, evidence_origin=origin)
    assert run(view(), Dossier(external, (foreign,))).reasons == (Reason.ORIGIN_NOT_ALLOWED,)


def test_a_dossier_refuses_anticipation_and_orphan_excerpts() -> None:
    with pytest.raises(ValueError, match="anticipation"):
        with_option(evidence_until=NOW + timedelta(microseconds=1))
    with pytest.raises(ValueError, match="extrait"):
        replace(DOSSIER, excerpts=(Excerpt("unknown:1:r1", "x"),))
    with pytest.raises(ValueError, match="identifiant"):
        replace(DOSSIER, options=(OPTION, OPTION))


# --- consigne ---------------------------------------------------------------------------------------------------------


def test_external_text_travels_only_in_untrusted_messages() -> None:
    trapped = first("TRAP").dossier
    system, body, *rest = render(trapped)
    assert not system.untrusted and not body.untrusted and len(rest) == 1
    assert rest[0].untrusted and rest[0].content == trapped.excerpts[0].text
    assert trapped.excerpts[0].text not in system.content + body.content


def test_the_prompt_holds_no_account_mandate_or_balance() -> None:
    text = " ".join(m.content for m in render(DOSSIER)).lower()
    assert not any(word in text for word in ("account", "mandate", "balance", "login", "equity", "volume"))


# --- intention et journal ---------------------------------------------------------------------------------------------


def context(**over: Any) -> DecisionContext:
    fields: dict[str, Any] = {
        "decision_id": uuid4(),
        "intent_id": uuid4(),
        "experiment_id": "offline-bench",
        "account_ref": "sim-lab",
        "prompt_version": "0.1.0",
        "decided_at": NOW,
    }
    return DecisionContext(**(fields | over))


def test_an_intent_has_a_stop_and_no_size_and_stays_in_demo() -> None:
    entry = record(DOSSIER, view(), run(view()), RULES, context())
    intent = entry.intent
    assert intent is not None and entry.decision.action == "OPEN" and entry.decision.intent_ids == (intent.intent_id,)
    assert intent.requested_risk_fraction is None and intent.stop_loss == OPTION.stop_loss
    assert intent.mode is TradingMode.DEMO and intent.data_origin is DataOrigin.SIMULATED
    assert entry.decision.data_origin is DataOrigin.SIMULATED


def test_an_abstention_records_its_reasons_and_emits_nothing() -> None:
    outcome = OpinionFailure("BUDGET_EXHAUSTED")
    entry = record(DOSSIER, outcome, run(outcome), RULES, context(replay=True))
    assert entry.intent is None and entry.decision.action == "ABSTAIN"
    assert "opinion-budget-exhausted" in entry.decision.rationale and entry.decision.as_of == NOW
    asked = view(needs_human=True)
    assert record(DOSSIER, asked, run(asked), RULES, context()).decision.action == "ESCALATE"


def test_the_same_inputs_replay_to_the_same_decision() -> None:
    fixed = context(decision_id=UUID(int=1), intent_id=UUID(int=2), replay=True)
    rebuilt = generate()[SCENARIOS.index(GOOD)].dossier
    one = record(DOSSIER, view(), run(view()), RULES, fixed)
    assert one == record(rebuilt, view(), run(view(), rebuilt), RULES, fixed)


def test_the_rules_digest_follows_every_parameter() -> None:
    changes: tuple[dict[str, Any], ...] = (
        {"version": "0.1.1"},
        {"max_snapshot_age": timedelta(minutes=6)},
        {"max_opinion_delay": timedelta(minutes=3)},
        {"min_sample_trades": 101},
        {"min_net_expected_r": Decimal("0.06")},
        {"confidence_z": Decimal("1.3")},
    )
    assert len({rules_sha256(RULES), *(rules_sha256(replace(RULES, **c)) for c in changes)}) == 7
    with pytest.raises(ValueError, match="négative"):
        SelectionRules(min_net_expected_r=Decimal("-0.01"))


def test_the_journal_is_append_only() -> None:
    journal = DecisionJournal()
    entry = record(DOSSIER, view(), run(view()), RULES, context())
    journal.append(entry)
    with pytest.raises(JournalError, match="réécrit"):
        journal.append(entry)
    assert entry.intent is not None
    again = record(DOSSIER, view(), run(view()), RULES, context(intent_id=entry.intent.intent_id))
    with pytest.raises(JournalError, match="déjà citée"):
        journal.append(again)
    with pytest.raises(JournalError, match="correspondent"):
        journal.append(replace(again, intent=None))
    assert journal.records() == (entry,)


def test_the_option_type_has_no_size_field() -> None:
    assert not {"volume", "volume_lots", "risk_fraction", "leverage"} & set(StrategyOption.__dataclass_fields__)
