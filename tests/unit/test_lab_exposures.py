"""Registre des expositions de données (jalon 2.2, décisions du propriétaire du 2026-12-07).

Un segment déjà vu, quels que soient le courtier, l'unité de temps, la transformation, le nom, la version ou
l'identifiant du jeu de données, ne devient jamais un échantillon confirmatoire vierge pour une affirmation sur le
marché. Les équivalences d'instruments sont déclarées, justifiées, versionnées et vérifiables ; une ressemblance de
noms n'en crée jamais une : elle déclenche seulement une revue."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import ValidationError

from traderia.core.contracts import DataOrigin
from traderia.lab.registry.exposure import (
    DataExposure,
    DatasetLineage,
    EquivalenceIndex,
    EquivalenceRefusedError,
    ExposureRefusedError,
    InstrumentEquivalence,
    InstrumentRef,
    check_exposure,
    find_conflicts,
    lineage_closure,
    normalize_symbol_name,
    review_equivalence,
    undeclared_instruments,
    underlying_from_currencies,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)
SHA = "c" * 64


def day(n: int) -> datetime:
    return T0 + timedelta(days=n)


def ref(source: str, symbol: str) -> dict[str, str]:
    return {"price_source": source, "symbol": symbol}


def equivalence(source: str, symbol: str, underlying: str, revision: int = 1, **changes: Any) -> InstrumentEquivalence:
    base: dict[str, Any] = {
        "price_source": source,
        "symbol": symbol,
        "revision": revision,
        "underlying": underlying,
        "declared_by": "LAB_AGENT",
        "declared_at": T0,
        "evidence_kind": "SYMBOL_SPEC",
        "evidence_ref": f"{source}/{symbol}",
        "evidence_fields": {"currency_base": "XAU", "currency_profit": "USD"},
        "justification": "devises de base et de profit de la spécification du symbole",
    }
    return InstrumentEquivalence.model_validate({**base, **changes})


EQUIVALENCES = [
    equivalence("xm-demo", "GOLD", "metal:XAU/USD"),
    equivalence("xm-demo", "XAUUSD", "metal:XAU/USD"),
    equivalence("ext-broker-b", "XAUUSD.m", "metal:XAU/USD"),
    equivalence("ext-broker-b", "EURUSD", "fx:EUR/USD"),
    equivalence("xm-demo", "EURUSD", "fx:EUR/USD"),
    equivalence("ext-ftmo-server4", "XAUUSD", "metal:XAU/USD"),
]
INDEX = EquivalenceIndex(EQUIVALENCES)


def exposure(**changes: Any) -> DataExposure:
    base: dict[str, Any] = {
        "exposure_id": uuid4(),
        "exposed_at": day(200),
        "role": "CONFIRMATION",
        "scope": "PRICES",
        "claim": "MARKET",
        "experiment_id": uuid4(),
        "run_id": uuid4(),
        "datasets": ("xm-gold-m1@1.0.0",),
        "instruments": (ref("xm-demo", "XAUUSD"),),
        "start": day(100),
        "end": day(130),
        "data_origins": ("XM_DEMO",),
    }
    return DataExposure.model_validate({**base, **changes})


def rules(new: DataExposure, prior: list[DataExposure], index: EquivalenceIndex = INDEX) -> set[str]:
    return {conflict.rule for conflict in find_conflicts(new, prior, index)}


# --- vocabulaire des sous-jacents et équivalences ----------------------------------------------------------------


@pytest.mark.parametrize("underlying", ["fx:EUR/USD", "metal:XAU/USD", "index:SPX", "energy:WTI", "crypto:BTC/USD"])
def test_controlled_underlying_vocabulary(underlying: str) -> None:
    assert equivalence("xm-demo", "X1", underlying).underlying == underlying


@pytest.mark.parametrize("underlying", ["gold", "fx:EURUSD", "metal:XAU", "Index:SPX", "fx:eur/usd", "misc:THING"])
def test_free_underlying_labels_are_refused(underlying: str) -> None:
    with pytest.raises(ValidationError):
        equivalence("xm-demo", "X1", underlying)


def test_underlyings_come_from_structured_currencies_never_from_names() -> None:
    assert underlying_from_currencies("EUR", "USD") == "fx:EUR/USD"
    assert underlying_from_currencies("xau", "usd") == "metal:XAU/USD"
    assert underlying_from_currencies("XAG", "EUR") == "metal:XAG/EUR"
    with pytest.raises(ValueError, match="devise"):
        underlying_from_currencies("EURO", "USD")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"evidence_kind": "DATASET"}, "empreinte"),
        ({"evidence_kind": "DOCUMENT"}, "empreinte"),
        ({"evidence_fields": {}}, "champs"),
        ({"justification": ""}, "at least 1"),
        ({"revision": 0}, "greater than or equal"),
    ],
)
def test_an_equivalence_is_justified_and_verifiable(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        equivalence("xm-demo", "X1", "metal:XAU/USD", **changes)
    assert (
        equivalence(
            "xm-demo", "X1", "metal:XAU/USD", evidence_kind="DATASET", evidence_sha256=SHA, evidence_fields={}
        ).evidence_sha256
        == SHA
    )


@pytest.mark.parametrize(
    ("symbol", "expected"),
    [
        ("XAUUSD", "XAUUSD"),
        ("xauusd.m", "XAUUSD"),
        ("XAUUSD#", "XAUUSD"),
        ("US500.cash", "US500"),
        ("EUR-USD", "EURUSD"),
    ],
)
def test_names_are_normalised_for_review_only(symbol: str, expected: str) -> None:
    assert normalize_symbol_name(symbol) == expected


def test_a_name_resemblance_never_creates_a_match() -> None:
    undeclared = InstrumentRef.model_validate(ref("ext-broker-c", "XAUUSD"))
    assert INDEX.keys(undeclared) == frozenset()  # même nom qu'un instrument déclaré, mais aucune déclaration
    assert INDEX.suggestions(undeclared) == ("metal:XAU/USD",)  # simple suggestion montrée au déclarant
    assert INDEX.keys(InstrumentRef.model_validate(ref("xm-demo", "GOLD"))) == frozenset({"u:metal:XAU/USD"})


def test_a_declaration_contradicting_a_name_needs_an_explicit_override() -> None:
    contradicting = equivalence("ext-broker-c", "XAUUSD", "metal:XAG/USD")
    with pytest.raises(EquivalenceRefusedError, match="name_match_override_reason"):
        review_equivalence(contradicting, EQUIVALENCES)
    reasoned = equivalence(
        "ext-broker-c", "XAUUSD", "metal:XAG/USD", name_match_override_reason="ce flux nomme l'argent XAUUSD"
    )
    review_equivalence(reasoned, EQUIVALENCES)
    review_equivalence(equivalence("ext-broker-c", "XAUUSD", "metal:XAU/USD"), EQUIVALENCES)  # cohérente


def test_revisions_are_sequential_and_all_count() -> None:
    with pytest.raises(EquivalenceRefusedError, match="révision"):
        review_equivalence(equivalence("xm-demo", "GOLD", "metal:XAU/USD", revision=1), EQUIVALENCES)
    with pytest.raises(EquivalenceRefusedError, match="révision"):
        review_equivalence(equivalence("xm-demo", "GOLD", "metal:XAU/USD", revision=3), EQUIVALENCES)
    second = equivalence("ext-x", "GLD", "metal:XAU/USD", revision=2)
    index = EquivalenceIndex([equivalence("ext-x", "GLD", "commodity:GOLD-ETF"), second])
    assert index.keys(InstrumentRef.model_validate(ref("ext-x", "GLD"))) == frozenset(
        {"u:commodity:GOLD-ETF", "u:metal:XAU/USD"}
    )


# --- règle (b) : même marché, quel que soit le chemin --------------------------------------------------------------


def test_explored_data_never_becomes_a_virgin_confirmation_sample() -> None:
    explored = exposure(role="EXPLORATION", start=day(90), end=day(110))
    assert rules(exposure(), [explored]) == {"SAME_MARKET"}


def test_data_used_for_selection_is_not_a_virgin_sample() -> None:
    selected = exposure(role="SELECTION", start=day(120), end=day(150))
    assert rules(exposure(), [selected]) == {"SAME_MARKET"}


@pytest.mark.parametrize(
    "changes",
    [
        {"datasets": ("xm-gold-renamed@1.0.0",)},  # autre identifiant
        {"datasets": ("xm-gold-m1@2.0.0",)},  # autre version
        {"datasets": ("xm-gold-h1@1.0.0",)},  # autre unité de temps
        {"instruments": (ref("xm-demo", "GOLD"),)},  # autre nom, même sous-jacent déclaré
        {"instruments": (ref("ext-broker-b", "XAUUSD.m"),), "data_origins": ("EXTERNAL_HISTORICAL",)},  # autre courtier
        {"role": "PROSPECTIVE"},  # données prospectives déjà vues
    ],
)
def test_a_new_name_version_timeframe_or_broker_does_not_bypass_the_protection(changes: dict[str, Any]) -> None:
    earlier = exposure(**{"role": "EXPLORATION", **changes})
    assert "SAME_MARKET" in rules(exposure(), [earlier])


def test_a_later_revision_also_applies_to_old_exposures() -> None:
    old = exposure(role="EXPLORATION", instruments=(ref("ext-x", "GLD"),), data_origins=("EXTERNAL_HISTORICAL",))
    first = equivalence("ext-x", "GLD", "commodity:GOLD-ETF")
    assert rules(exposure(), [old], EquivalenceIndex([*EQUIVALENCES, first])) == set()
    second = equivalence("ext-x", "GLD", "metal:XAU/USD", revision=2)
    assert rules(exposure(), [old], EquivalenceIndex([*EQUIVALENCES, first, second])) == {"SAME_MARKET"}


def test_declared_prior_use_counts_like_any_exposure() -> None:
    framing = exposure(
        role="DECLARED",
        experiment_id=None,
        run_id=None,
        datasets=(),
        instruments=(ref("ext-ftmo-server4", "XAUUSD"),),
        data_origins=("EXTERNAL_HISTORICAL",),
        start=datetime(2025, 1, 2, tzinfo=UTC),
        end=datetime(2026, 5, 16, tzinfo=UTC),
        evidence="research/sim_v2 (étude du cadrage)",
    )
    assert rules(exposure(), [framing]) == {"SAME_MARKET"}  # autre courtier, sous-jacent déclaré identique


@pytest.mark.parametrize(
    "changes",
    [
        {"start": day(130), "end": day(160)},  # bornes adjacentes : aucune période commune
        {"instruments": (ref("xm-demo", "EURUSD"),)},  # autre marché
        {"scope": "COSTS_ONLY", "claim": "TECHNICAL"},  # étude technique des coûts
        {"data_origins": ("SIMULATED",), "instruments": (ref("sim-regime-gbm-bars-seed-7", "XAUUSD"),)},  # simulé
    ],
)
def test_what_does_not_expose_the_same_market(changes: dict[str, Any]) -> None:
    other = exposure(**{"role": "EXPLORATION", **changes})
    assert rules(exposure(), [other]) == set()


def test_exploration_selection_and_prospective_are_always_recorded() -> None:
    confirmed = exposure()
    for role in ("EXPLORATION", "SELECTION", "PROSPECTIVE"):
        assert find_conflicts(exposure(role=role), [confirmed], INDEX) == []


def test_a_family_opened_together_shares_its_segment() -> None:
    batch = uuid4()
    first = exposure(batch_id=batch)
    assert rules(exposure(batch_id=batch), [first]) == set()
    assert rules(exposure(batch_id=uuid4()), [first]) == {"SAME_DATA", "SAME_MARKET"}
    assert rules(exposure(batch_id=batch), [exposure(role="EXPLORATION")]) == {"SAME_MARKET"}  # hors famille


# --- règle (a) : même donnée, toutes affirmations --------------------------------------------------------------


def test_technical_confirmations_follow_the_same_data_rule_only() -> None:
    technical = {"claim": "TECHNICAL"}
    assert rules(exposure(**technical), [exposure(role="EXPLORATION")]) == set()  # (b) ne vise que MARKET
    confirmed = exposure(**technical, datasets=("xm-gold-m1@2.0.0",))
    assert rules(exposure(**technical), [confirmed]) == {"SAME_DATA"}  # autre version du même jeu


def test_synthetic_confirmation_on_the_same_simulated_data_is_refused() -> None:
    synthetic = {
        "claim": "SYNTHETIC",
        "data_origins": ("SIMULATED",),
        "datasets": ("sim-regimes@1.0.0",),
        "instruments": (ref("sim-regime-gbm-bars-seed-7", "SYNTH"),),
    }
    first = exposure(**synthetic)
    assert rules(exposure(**synthetic), [first]) == {"SAME_DATA"}
    assert rules(exposure(**{**synthetic, "datasets": ("sim-other@1.0.0",)}), [first]) == {"SAME_DATA"}  # même flux
    other_feed = {**synthetic, "datasets": ("sim-other@1.0.0",), "instruments": (ref("sim-other-seed-8", "SYNTH"),)}
    assert rules(exposure(**other_feed), [first]) == set()


# --- déclaration obligatoire et refus ------------------------------------------------------------------------------


def test_undeclared_instruments_of_real_data_are_refused() -> None:
    unknown = exposure(role="EXPLORATION", instruments=(ref("xm-demo", "SILVER"), ref("xm-demo", "XAUUSD")))
    assert [item.symbol for item in undeclared_instruments(unknown, INDEX)] == ["SILVER"]
    with pytest.raises(ExposureRefusedError, match="équivalence non déclarée"):
        check_exposure(unknown, [], INDEX)
    simulated = exposure(
        role="EXPLORATION", data_origins=("SIMULATED",), instruments=(ref("sim-regime-gbm-bars-seed-1", "SYNTH"),)
    )
    assert undeclared_instruments(simulated, INDEX) == ()


def test_check_exposure_names_the_conflicts() -> None:
    explored = exposure(role="EXPLORATION")
    with pytest.raises(ExposureRefusedError, match=str(explored.exposure_id)) as caught:
        check_exposure(exposure(), [explored], INDEX)
    assert [c.rule for c in caught.value.conflicts] == ["SAME_MARKET"]
    check_exposure(exposure(role="EXPLORATION"), [explored], INDEX)  # admise et consignée


# --- jeux dérivés ----------------------------------------------------------------------------------------------------


def lineage(child: str, parent: str, transformation: str = "RESAMPLE") -> DatasetLineage:
    child_id, child_version = child.split("@")
    parent_id, parent_version = parent.split("@")
    return DatasetLineage.model_validate(
        {
            "dataset_id": child_id,
            "version": child_version,
            "parent_id": parent_id,
            "parent_version": parent_version,
            "transformation": transformation,
        }
    )


def test_lineage_closure_includes_every_ancestor() -> None:
    links = [
        lineage("feat@1.0.0", "h1@1.0.0", "FEATURES"),
        lineage("h1@1.0.0", "m1@1.0.0"),
        lineage("xx@1.0.0", "yy@1.0.0"),
    ]
    assert lineage_closure(["feat@1.0.0"], links) == ("feat@1.0.0", "h1@1.0.0", "m1@1.0.0")
    assert lineage_closure(["m1@1.0.0"], links) == ("m1@1.0.0",)


def test_lineage_refuses_self_parenting_and_cycles() -> None:
    with pytest.raises(ValidationError, match="lui-même"):
        lineage("aa@1.0.0", "aa@1.0.0")
    with pytest.raises(ValueError, match="cycle"):
        lineage_closure(["aa@1.0.0"], [lineage("aa@1.0.0", "bb@1.0.0"), lineage("bb@1.0.0", "aa@1.0.0")])


def test_a_derived_dataset_shares_the_data_of_its_ancestors() -> None:
    confirmed = exposure(claim="TECHNICAL", datasets=("m1@1.0.0",))
    derived = exposure(claim="TECHNICAL", datasets=("h1@1.0.0", "m1@1.0.0"))  # closure calculée par le registre
    assert rules(derived, [confirmed]) == {"SAME_DATA"}


# --- cohérence d'une exposition ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"end": day(100)}, "période vide"),
        ({"scope": "COSTS_ONLY"}, "TECHNICAL"),
        ({"role": "DECLARED"}, "déclarée"),
        ({"role": "DECLARED", "experiment_id": None, "run_id": None}, "preuve"),
        ({"run_id": None}, "exécution"),
        ({"role": "EXPLORATION", "batch_id": uuid4()}, "batch_id"),
        ({"role": "PROSPECTIVE", "data_origins": ("EXTERNAL_HISTORICAL",)}, "XM"),
        ({"claim": "SYNTHETIC"}, "SIMULATED"),
        ({"instruments": (ref("xm-demo", "XAUUSD"), ref("xm-demo", "XAUUSD"))}, "en double"),
        ({"datasets": ("not a key",)}, "pattern"),
        ({"data_origins": ()}, "at least 1"),
    ],
)
def test_exposure_refusals(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        exposure(**changes)


def test_exposure_exposes_dataset_ids_and_weakest_origin() -> None:
    item = exposure(datasets=("aa@1.0.0", "aa@2.0.0", "bb@1.0.0"), data_origins=("XM_DEMO", "EXTERNAL_HISTORICAL"))
    assert item.dataset_ids == frozenset({"aa", "bb"})
    assert item.data_origin is DataOrigin.EXTERNAL_HISTORICAL
    assert isinstance(item.exposure_id, UUID)
