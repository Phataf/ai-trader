"""Walk-forward générique et test principal (plan 2.4, incrément 5) : contrôle des expositions antérieures avant la
consignation de chaque fenêtre, exposition avant lecture, purge, hors échantillon vierge ; règle des expositions de
la famille ; test principal préenregistré seul, jamais remplacé par un autre."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.contract.test_lab_contracts import spec_data
from traderia.core.contracts.lab import ExperimentSpec
from traderia.lab.registry import DataExposure, EquivalenceIndex, InstrumentEquivalence, InstrumentRef
from traderia.lab.validation import (
    Segment,
    TradingCalendar,
    ValidationRuleError,
    WalkForwardScheme,
    WalkForwardWindow,
    block_bootstrap_mean,
    family_exposure_check,
    load_validation_config,
    mean_t_test,
    paired_diff_t_test,
    primary_test_outcome,
    run_walk_forward,
    walk_forward,
)

START = datetime(2026, 1, 5, tzinfo=UTC)
CALENDAR = TradingCalendar(tuple(date(2026, 1, 5) + timedelta(days=i) for i in range(40)))
SCHEME = WalkForwardScheme(mode="ROLLING", train_trading_days=10, test_trading_days=5, embargo_trading_days=1)
EUR = InstrumentRef(price_source="src", symbol="EURUSD")
GBP = InstrumentRef(price_source="src", symbol="GBPUSD")


@dataclass(frozen=True, slots=True)
class Held:
    opened_at: datetime
    closed_at: datetime
    value: float


def windows() -> tuple[WalkForwardWindow, ...]:
    return walk_forward(CALENDAR, START, START + timedelta(days=40), SCHEME)


def inside(segment: Segment, value: float) -> list[Held]:
    """Deux positions terminées dans le test, une qui déborde (purgée)."""
    return [
        Held(segment.start, segment.start + timedelta(hours=5), value),
        Held(segment.start + timedelta(days=1), segment.start + timedelta(days=2), -value),
        Held(segment.end - timedelta(hours=1), segment.end + timedelta(hours=3), 99.0),
    ]


def test_the_exposure_check_runs_before_the_record_and_the_record_before_the_read() -> None:
    journal: list[str] = []

    def exposed(segment: Segment) -> bool:
        journal.append(f"check:{segment.start.date()}")
        return False

    def record(window: WalkForwardWindow) -> None:
        journal.append(f"record:{window.index}")

    def evaluate(window: WalkForwardWindow) -> list[Held]:
        journal.append(f"read:{window.index}")
        return inside(window.test, 1.0)

    found = windows()
    result = run_walk_forward(found, before_read=record, evaluate=evaluate, previously_exposed=exposed)
    expected = [
        entry
        for window in found
        for entry in (f"check:{window.test.start.date()}", f"record:{window.index}", f"read:{window.index}")
    ]
    assert journal == expected
    assert result.purged == len(found)
    assert len(result.out_of_sample) == 2 * len(found)
    assert all(item.value != 99.0 for item in result.out_of_sample)


def test_a_refused_record_stops_before_any_read() -> None:
    reads: list[int] = []

    def record(window: WalkForwardWindow) -> None:
        if window.index == 1:
            raise RuntimeError("exposition refusée")

    def evaluate(window: WalkForwardWindow) -> list[Held]:
        reads.append(window.index)
        return []

    with pytest.raises(RuntimeError, match="refusée"):
        run_walk_forward(windows(), before_read=record, evaluate=evaluate, previously_exposed=lambda _: False)
    assert reads == [0]


def test_previously_exposed_windows_leave_the_virgin_sample() -> None:
    found = windows()
    second = found[1].test
    result = run_walk_forward(
        found,
        before_read=lambda _: None,
        evaluate=lambda window: inside(window.test, float(window.index + 1)),
        previously_exposed=lambda segment: segment == second,
    )
    assert result.previously_exposed_windows == 1
    assert len(result.virgin_out_of_sample) == len(result.out_of_sample) - 2
    assert {item.value for item in result.virgin_out_of_sample} == {
        sign * float(w.index + 1) for w in found if w.index != 1 for sign in (1, -1)
    }


def exposure(
    start: datetime,
    end: datetime,
    *,
    experiment_id: UUID | None,
    instruments: tuple[InstrumentRef, ...] = (EUR,),
    **changes: Any,
) -> DataExposure:
    values: dict[str, Any] = {
        "exposure_id": uuid4(),
        "exposed_at": START,
        "role": "EXPLORATION",
        "experiment_id": experiment_id,
        "run_id": None if experiment_id is None else uuid4(),
        "instruments": instruments,
        "start": start,
        "end": end,
        "data_origins": ("EXTERNAL_HISTORICAL",),
        **changes,
    }
    return DataExposure.model_validate(values)


def underlying(ref: InstrumentRef, name: str) -> InstrumentEquivalence:
    """Sous-jacent déclaré d'un instrument fictif (``fx:EUR/USD`` : devises lues dans le nom déclaré)."""
    return InstrumentEquivalence(
        price_source=ref.price_source,
        symbol=ref.symbol,
        revision=1,
        underlying=name,
        declared_by="LAB_AGENT",
        declared_at=START,
        evidence_kind="SYMBOL_SPEC",
        evidence_ref=ref.key,
        evidence_fields={"currency_base": name[3:6], "currency_profit": name[7:]},
        justification="sous-jacent déclaré pour le test",
    )


DECLARED = EquivalenceIndex([underlying(EUR, "fx:EUR/USD"), underlying(GBP, "fx:GBP/USD")])


def test_the_family_rule_counts_siblings_and_declared_use_on_a_common_instrument() -> None:
    me, sibling, stranger = uuid4(), uuid4(), uuid4()
    segment = windows()[0].test
    during = (segment.start + timedelta(hours=2), segment.start + timedelta(hours=8))
    adjacent = (segment.end, segment.end + timedelta(days=1))

    def check(*exposures: DataExposure) -> bool:
        rule = family_exposure_check(
            exposures,
            experiment_id=me,
            family_experiment_ids=[me, sibling],
            instruments=[EUR],
            equivalences=DECLARED,
        )
        return rule(segment)

    assert check(exposure(*during, experiment_id=sibling))
    assert not check(exposure(*during, experiment_id=me))  # sa propre exposition ne compte pas
    assert not check(exposure(*during, experiment_id=stranger))  # autre famille
    assert not check(exposure(*during, experiment_id=sibling, instruments=(GBP,)))  # aucun instrument commun
    assert not check(exposure(*adjacent, experiment_id=sibling))  # fin exclue
    declared = exposure(*during, experiment_id=None, role="DECLARED", evidence="étude publiée 2019")
    assert check(declared)


def test_the_same_market_from_another_source_is_not_virgin() -> None:
    """ADR 0035, § 7 : ni un autre courtier ni un autre nom de symbole ne rendent une période vierge."""
    me, sibling, stranger = uuid4(), uuid4(), uuid4()
    segment = windows()[0].test
    during = (segment.start + timedelta(hours=2), segment.start + timedelta(hours=8))
    other_broker = InstrumentRef(price_source="other-broker", symbol="EURUSD.x")
    index = EquivalenceIndex(
        [underlying(EUR, "fx:EUR/USD"), underlying(other_broker, "fx:EUR/USD"), underlying(GBP, "fx:GBP/USD")]
    )

    def check(*exposures: DataExposure, read: InstrumentRef = EUR) -> bool:
        rule = family_exposure_check(
            exposures, experiment_id=me, family_experiment_ids=[me, sibling], instruments=[read], equivalences=index
        )
        return rule(segment)

    declared = exposure(*during, experiment_id=None, role="DECLARED", evidence="cadrage", instruments=(other_broker,))
    assert check(declared)
    assert check(exposure(*during, experiment_id=sibling, instruments=(other_broker,)))
    assert not check(exposure(*during, experiment_id=stranger, instruments=(other_broker,)))  # autre famille
    assert not check(declared, read=GBP)  # autre sous-jacent
    unrelated = InstrumentRef(price_source="other-broker", symbol="EURUSD")  # même nom, rien de déclaré
    assert not check(exposure(*during, experiment_id=sibling, instruments=(unrelated,), data_origins=("SIMULATED",)))


@pytest.mark.parametrize("role", ["DECLARED", "SIBLING"])
def test_an_undeclared_prior_instrument_is_refused_never_read_as_unexposed(role: str) -> None:
    """Une déclaration manquante ne veut jamais dire « pas exposé », et rien ne se déduit des noms : la règle refuse
    dès sa construction, avant toute lecture, et nomme l'instrument."""
    me, sibling, stranger = uuid4(), uuid4(), uuid4()
    segment = windows()[0].test
    during = (segment.start + timedelta(hours=2), segment.start + timedelta(hours=8))
    elsewhere = InstrumentRef(price_source="ext-other", symbol="EURUSD")
    index = EquivalenceIndex([underlying(EUR, "fx:EUR/USD")])

    def prior(**changes: Any) -> DataExposure:
        if role == "DECLARED":
            return exposure(
                *during, experiment_id=None, role="DECLARED", evidence="cadrage", instruments=(elsewhere,), **changes
            )
        return exposure(*during, experiment_id=sibling, instruments=(elsewhere,), **changes)

    def rule(*exposures: DataExposure) -> object:
        return family_exposure_check(
            exposures, experiment_id=me, family_experiment_ids=[me, sibling], instruments=[EUR], equivalences=index
        )

    with pytest.raises(ValidationRuleError, match=r"sous-jacent non déclaré.*ext-other:EURUSD"):
        rule(prior())
    rule(exposure(*during, experiment_id=stranger, instruments=(elsewhere,)))  # autre famille : hors de la règle
    rule(prior(data_origins=("SIMULATED",)))  # données simulées : n'exposent aucun marché


# --- test principal ---------------------------------------------------------------------------------------------

VALUES = [0.4, -0.1, 0.3, 0.2, -0.05, 0.6, 0.1, -0.2, 0.35, 0.15, 0.05, 0.25]
OTHER = [0.1, -0.2, 0.0, 0.1, -0.1, 0.2, 0.0, -0.3, 0.1, 0.0, -0.05, 0.1]
BOUND = load_validation_config().for_registration(datetime(2026, 12, 9, tzinfo=UTC))


def with_test(statistic: str, **changes: Any) -> ExperimentSpec:
    test = {"metric": "mean-r", "statistic": statistic, "alternative": "GREATER", "alpha": 0.1}
    return ExperimentSpec.model_validate(
        spec_data(primary_test={**test, "correction": "BENJAMINI_HOCHBERG"}, **changes)
    )


def test_the_primary_test_is_the_preregistered_one() -> None:
    outcome = primary_test_outcome(with_test("mean-r-t-test"), VALUES)
    assert outcome == mean_t_test(VALUES, null_value=0.0, alternative="GREATER")
    paired = primary_test_outcome(with_test("paired-diff-t-test"), VALUES, paired_with=OTHER)
    assert paired == paired_diff_t_test(VALUES, OTHER, null_value=0.0, alternative="GREATER")
    spec = with_test("block-bootstrap-mean")
    boot = primary_test_outcome(spec, VALUES, bootstrap=BOUND.thresholds.bootstrap)
    assert boot == block_bootstrap_mean(
        VALUES,
        null_value=0.0,
        alternative="GREATER",
        block_length=BOUND.thresholds.bootstrap.block_length,
        resamples=BOUND.thresholds.bootstrap.resamples,
        seed=spec.seed,
    )


@pytest.mark.parametrize(
    ("spec", "kwargs", "message"),
    [
        (with_test("paired-diff-t-test"), {}, "comparaison"),
        (with_test("block-bootstrap-mean"), {}, "préenregistrés"),
        (with_test("sharpe-z-test"), {}, "inconnue"),
    ],
)
def test_a_primary_test_lacking_its_inputs_is_refused(
    spec: ExperimentSpec, kwargs: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValidationRuleError, match=message):
        primary_test_outcome(spec, VALUES, **kwargs)


def test_missing_values_are_refused_never_dropped() -> None:
    with pytest.raises(ValidationRuleError, match="manquante"):
        primary_test_outcome(with_test("paired-diff-t-test"), [*VALUES[:-1], None], paired_with=OTHER)
    descriptive = with_test("mean-r-t-test").model_copy(update={"primary_test": None})
    with pytest.raises(ValidationRuleError, match="descriptive"):
        primary_test_outcome(descriptive, VALUES)
