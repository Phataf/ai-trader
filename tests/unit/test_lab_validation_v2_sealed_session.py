"""Validation v2, incrément B : la séance du segment final scellé et R8 dans la décision de confirmation.

- ``decide(..., sealed=verdict)`` : le verdict de la séance (valeur p, valeur p de Holm, taille de la séance, R8)
  remplace la correction de la famille d'exploration. Sans la forme admise du témoin (``witness_form``), la
  confirmation v2 reste ``INCONCLUSIVE`` : « R7 : déclaration du témoin non structurée » (texte du propriétaire du
  2026-12-17 à 23:51, ADR 0047). Le verdict est consigné, jamais présenté comme une décision. La levée du verrou, avec
  la forme admise, est prouvée par ``test_lab_r7_lift.py``.
- ``_sealed_circuit``, le circuit de la séance (``run_sealed_session``, fermée, refuse toujours :
  ``test_lab_sealed_segment_closed.py``) : admission des finalistes avant toute lecture (Q3 : décision d'exploration
  ``SUPPORTED`` de la même stratégie, R7 jugé sur la forme structurée ; une finaliste par famille ; une graine de séance
  préenregistrée), puis une lecture ``CONFIRMATION`` par finaliste, ouvertes ensemble sous un même lot
  (``batch_id``), puis le jugement de la séance et une décision par finaliste. Une seconde séance sur le même segment
  est refusée par l'exposition.

Une confirmation ``MARKET`` ne repose jamais sur des données SIMULATED (contrat). La séance lit donc des barres
fictives, générées par le test, importées par le chemin de l'historique externe (``import_mt5_csv``, étiquettes
``ext-…``, licence de test), comme ``test_lab_data.py`` : ces tests prouvent le circuit, jamais un avantage de marché.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from tests.lab_backtest_support import (
    MONDAY,
    SIM_SYMBOL,
    MemoryRecorder,
    backtest_spec,
    fx_parameters,
    repository_root,
)
from tests.unit.test_lab_backtest_runner import BREAKOUT, Lab
from tests.unit.test_lab_backtest_walkforward_witnesses import V2_AT, V2_TEST
from tests.unit.test_lab_exposures import equivalence
from tests.unit.test_lab_validation_decision import executed
from tests.unit.test_lab_validation_v2 import GOOD, V1, V2, confirmation, spec
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import DatasetDescriptor, DatasetLicence, ExperimentResult, ExperimentSpec
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import FixedClock
from traderia.lab.backtest import (
    BacktestError,
    BacktestRequest,
    BreakoutWitness,
    Finalist,
    SealedSession,
    r_values,
    sealed,
)
from traderia.lab.data import CsvSource, DatasetCatalog, TimeBasis, generate_bars, import_mt5_csv
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime
from traderia.lab.registry import ExposureRefusedError
from traderia.lab.validation import (
    R7_UNSTRUCTURED,
    FamilyMember,
    SealedReading,
    SealedVerdict,
    ValidationRuleError,
    confirm_sealed_session,
    correct_family,
    decide,
    decision_result,
    load_validation_config,
    protocol_refusals,
)

SESSION_SEED = 11
WITNESS: dict[str, Any] = {  # témoin déclaré dans le champ structuré (ADR 0047)
    "timeframe": "M15",
    "lookback": 20,
    "probability": "0.1",
    "stop_ranges": "2",
    "target_ranges": "2",
}
BOUND = load_validation_config().for_registration(V2_AT)
HOLM_TEST = V2_TEST.model_copy(update={"correction": "HOLM"})


def _verdict(experiment: ExperimentSpec, values: Sequence[float], *, family: str = "trend-breakout") -> SealedVerdict:
    reading = SealedReading(
        family=family, experiment_id=experiment.experiment_id, spec_sha256="a" * 64, values=tuple(values)
    )
    (verdict,) = confirm_sealed_session([reading], bound=V2, seed=SESSION_SEED)
    return verdict


STRONG = [0.6, 0.4, 0.5, 0.7, 0.3] * 12  # 60 trades, R moyen 0,5
LOSING = [-0.6, 0.2, -0.4, 0.1, -0.3] * 8  # 40 trades, R moyen au plus nul
SHORT = [0.5] * 12  # sous les 30 trades du segment scellé


def _confirm(experiment: ExperimentSpec, verdict: SealedVerdict | None, **changes: Any) -> Any:
    values: dict[str, Any] = {"family": None, "sequential": None, "market": GOOD, "bound": V2, "sealed": verdict}
    return decide(experiment, **{**values, **changes})


# --- décision de confirmation ----------------------------------------------------------------------------------------


def test_a_supported_sealed_verdict_is_recorded_but_the_confirmation_waits_for_a_structured_r7() -> None:
    experiment = confirmation(strategy_id="trend-breakout")
    verdict = _verdict(experiment, STRONG)
    assert verdict.decision == "SUPPORTED"
    decision = _confirm(experiment, verdict)
    assert (decision.decision, decision.reasons) == ("INCONCLUSIVE", (R7_UNSTRUCTURED,))
    assert R7_UNSTRUCTURED == "R7 : déclaration du témoin non structurée"
    assert (decision.p_value, decision.adjusted_p_value) == (verdict.p_value, verdict.adjusted_p_value)
    assert (decision.correction, decision.family_size) == ("HOLM", 1)
    recorded = decision.metrics["sealed_verdict"]
    assert isinstance(recorded, dict)
    assert recorded["decision"] == "SUPPORTED"
    assert recorded["withheld"] == R7_UNSTRUCTURED
    assert (recorded["n"], recorded["family_size"], recorded["correction"]) == (60, 1, "HOLM")
    assert recorded["mean"] == pytest.approx(0.5)
    assert decision.metrics["decision_reasons"] == [R7_UNSTRUCTURED]


def test_r8_is_recorded_and_the_confirmation_stays_inconclusive() -> None:
    experiment = confirmation(strategy_id="trend-breakout")
    verdict = _verdict(experiment, LOSING)
    assert verdict.decision == "NOT_SUPPORTED"
    decision = _confirm(experiment, verdict)
    assert decision.decision == "INCONCLUSIVE"
    assert decision.reasons[0].startswith("R8 : R net moyen")
    assert decision.reasons[-1] == R7_UNSTRUCTURED
    recorded = decision.metrics["sealed_verdict"]
    assert isinstance(recorded, dict)
    assert (recorded["decision"], recorded["r8_rejected"]) == ("NOT_SUPPORTED", True)


def test_a_short_sealed_segment_is_inconclusive_with_its_reason() -> None:
    experiment = confirmation(strategy_id="trend-breakout")
    verdict = _verdict(experiment, SHORT)
    decision = _confirm(experiment, verdict)
    assert decision.decision == "INCONCLUSIVE"
    assert decision.p_value == 1.0
    assert any(reason.startswith("segment scellé : 12 trades") for reason in decision.reasons)
    assert decision.reasons[-1] == R7_UNSTRUCTURED


def test_the_exploration_family_correction_does_not_apply_to_a_sealed_confirmation() -> None:
    experiment = confirmation(strategy_id="trend-breakout")
    verdict = _verdict(experiment, STRONG)
    assert _confirm(experiment, verdict, family=None).correction == "HOLM"


def test_without_a_verdict_the_confirmation_waits_for_the_sealed_session() -> None:
    experiment = confirmation(strategy_id="trend-breakout")
    family = correct_family([FamilyMember(experiment.experiment_id, 0.001)], correction="HOLM", alpha=0.05)
    decision = decide(experiment, family=family, sequential=None, market=GOOD, bound=V2)
    assert decision.decision == "INCONCLUSIVE"
    assert "R8 : verdict de la séance scellée absent" in decision.reasons


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda: (spec(strategy_id="trend-breakout"), V2), "confirmation"),
        (lambda: (confirmation(strategy_id="trend-breakout", claim="TECHNICAL"), V2), "MARKET"),
        (lambda: (confirmation(strategy_id="trend-breakout"), V1), "version 2"),
    ],
)
def test_a_verdict_outside_a_v2_market_confirmation_is_refused(
    make: Callable[[], tuple[ExperimentSpec, Any]], message: str
) -> None:
    experiment, bound = make()
    verdict = _verdict(experiment, STRONG)
    with pytest.raises(ValidationRuleError, match=message):
        _confirm(experiment, verdict, bound=bound)


def test_a_verdict_of_another_experiment_is_refused() -> None:
    experiment = confirmation(strategy_id="trend-breakout")
    other = _verdict(confirmation(strategy_id="trend-breakout"), STRONG)
    with pytest.raises(ValidationRuleError, match="autre expérience"):
        _confirm(experiment, other)


# --- séance du segment scellé ----------------------------------------------------------------------------------------


class TrendLike(BreakoutWitness):
    """Le témoin de cassure sous l'identifiant ``trend-breakout`` : le circuit, pas la stratégie."""

    name = "trend-breakout"


class MeanLike(BreakoutWitness):
    """Le témoin de cassure sous l'identifiant ``mean-reversion`` : une seconde famille pour la séance."""

    name = "mean-reversion"


FACTORIES: dict[str, type[BreakoutWitness]] = {TrendLike.name: TrendLike, MeanLike.name: MeanLike}


EXTERNAL_FEED = "ext-sealed-feed"


def external_dataset(
    catalog: DatasetCatalog, root: Path, *, timeframe: Timeframe = "M15", bars: int = 3000
) -> DatasetDescriptor:
    """Barres fictives déterministes, écrites en CSV et importées comme historique externe de test."""
    params = SimulationParameters(
        symbol=SIM_SYMBOL,
        timeframe=timeframe,
        start=MONDAY,
        bars=bars,
        initial_price=Decimal("1.10000"),
        digits=5,
        spread_points=12,
        regimes=(
            VolatilityRegime(label="calm", annual_volatility=0.06, mean_duration_bars=400),
            VolatilityRegime(label="trend", annual_volatility=0.12, annual_drift=0.8, mean_duration_bars=300),
        ),
    )
    lines = [
        f"{b.open_time_utc:%Y-%m-%d %H:%M:%S},{b.open},{b.high},{b.low},{b.close},{b.tick_volume},{b.spread_points}"
        for b in generate_bars(params, seed=7)
    ]
    raw = root / "raw"
    raw.mkdir()
    path = raw / f"{SIM_SYMBOL}_m15.csv"
    path.write_text("\n".join(["datetime,open,high,low,close,volume,spread", *lines]) + "\n", encoding="utf-8")
    licence = DatasetLicence(
        licence="données fictives de test",
        evidence="tests/unit/test_lab_validation_v2_sealed_session.py",
        checked_at=V2_AT,
        checked_by="OWNER",
        research_use=True,
        storage=True,
    )
    descriptor, _ = import_mt5_csv(
        catalog,
        [CsvSource(path, SIM_SYMBOL)],
        dataset_id="ext-sealed-m15",
        version="1.0.0",
        title="Barres M15 fictives",
        timeframe=timeframe,
        account_ref="ext-sealed",
        price_source=EXTERNAL_FEED,
        time_basis=TimeBasis("UTC"),
        licence=licence,
        source_ref="fichier fictif généré par le test",
        clock=FixedClock(V2_AT),
    )
    assert descriptor.data_origin is DataOrigin.EXTERNAL_HISTORICAL
    return descriptor


class SealedLab(Lab):
    def __init__(self, root: Path, *, timeframe: Timeframe = "M15", bars: int = 3000) -> None:
        super().__init__(root)
        self.clock = FixedClock(V2_AT + timedelta(hours=1))
        self.descriptor = external_dataset(self.catalog, root, timeframe=timeframe, bars=bars)
        self.instrument = fx_parameters(EXTERNAL_FEED)
        declared = equivalence(
            EXTERNAL_FEED,
            SIM_SYMBOL,
            "fx:EUR/USD",
            evidence_fields={"currency_base": "EUR", "currency_profit": "USD"},
        )
        self.recorder = MemoryRecorder(self.catalog, [declared])

    def confirmation(self, strategy_id: str, **changes: Any) -> ExperimentSpec:
        values: dict[str, Any] = {
            "purpose": "CONFIRMATORY",
            "claim": "MARKET",
            "registered_at": V2_AT,
            "primary_test": HOLM_TEST,
            "min_sample": 30,
            "seed": SESSION_SEED,
            "data_origins": (DataOrigin.EXTERNAL_HISTORICAL,),
        }
        return backtest_spec(self.descriptor, [self.instrument], strategy_id=strategy_id, **{**values, **changes})

    def confirmation_request(self, experiment: ExperimentSpec, **changes: Any) -> BacktestRequest:
        factory = FACTORIES[experiment.strategy_id or ""]
        values: dict[str, Any] = {"phase": "CONFIRMATION", **changes}
        return self.request(spec=experiment, factory=lambda seed: factory(seed, BREAKOUT), **values)

    def finalist(
        self,
        strategy_id: str,
        *,
        explored: Callable[[ExperimentSpec], ExperimentResult] | None = None,
        exploration_changes: dict[str, Any] | None = None,
        **changes: Any,
    ) -> Finalist:
        values: dict[str, Any] = {"strategy_id": strategy_id, "strategy_version": "1.0.0", "random_witness": WITNESS}
        exploration = spec(**{**values, **(exploration_changes or {})})
        result = (explored or structured_supported)(exploration)
        request = self.confirmation_request(self.confirmation(strategy_id, **changes))
        return Finalist(request=request, exploration_spec=exploration, exploration=result)

    def session(self, finalists: Sequence[Finalist]) -> SealedSession:
        """Segments fictifs de quelques jours : la durée minimale, neutralisée ici seulement, a ses propres essais."""
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(sealed, "check_sealed_length", lambda _: None)
            patch.setattr(sealed, "SEALED_TRADING_DAYS_MIN", 1)
            return self.circuit(finalists)

    def circuit(self, finalists: Sequence[Finalist]) -> SealedSession:
        return sealed._sealed_circuit(
            finalists,
            recorder=self.recorder,
            catalog=self.catalog,
            clock=self.clock,
            repository=repository_root(),
            journal_root=self.journals,
            bound=BOUND,
        )


def supported(exploration: ExperimentSpec, **changes: Any) -> ExperimentResult:
    """Résultat de décision d'exploration ``SUPPORTED`` (il cite son résultat d'exécution)."""
    values: dict[str, Any] = {
        "decision": "SUPPORTED",
        "adjusted_p_value": 0.002,
        "correction": "BENJAMINI_HOCHBERG",
        "family_size": 2,
        "metrics": {"mean-r": 0.1, "decides_result_id": str(uuid4())},
        **changes,
    }
    return executed(exploration.experiment_id, 0.001, **values)


def structured_supported(exploration: ExperimentSpec) -> ExperimentResult:
    """Décision d'exploration ``SUPPORTED`` dont R7 a été jugé sur la forme structurée (ADR 0047 § 5)."""
    metrics: dict[str, Any] = {"mean-r": 0.1, "decides_result_id": str(uuid4())}
    metrics["witness_declaration"] = "random_witness"
    return supported(exploration, metrics=metrics)


@pytest.fixture
def lab(tmp_path: Path) -> SealedLab:
    return SealedLab(tmp_path)


def test_the_test_confirmation_conforms_to_the_v2_protocol(lab: SealedLab) -> None:
    assert protocol_refusals(lab.confirmation(TrendLike.name), BOUND) == ()


def _not_supported(exploration: ExperimentSpec) -> ExperimentResult:
    return supported(exploration, decision="NOT_SUPPORTED", metrics={"mean-r": 0.1, "decides_result_id": "x"})


def _inconclusive(exploration: ExperimentSpec) -> ExperimentResult:
    return supported(exploration, decision="INCONCLUSIVE")


def _execution_only(exploration: ExperimentSpec) -> ExperimentResult:
    return supported(exploration, metrics={"mean-r": 0.1})


def _foreign(exploration: ExperimentSpec) -> ExperimentResult:
    return supported(spec(strategy_id=exploration.strategy_id, strategy_version="1.0.0"))


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda lab: lab.finalist(TrendLike.name, explored=_not_supported), "SUPPORTED"),
        (lambda lab: lab.finalist(TrendLike.name, explored=_inconclusive), "SUPPORTED"),
        (lambda lab: lab.finalist(TrendLike.name, explored=_execution_only), "résultat de décision"),
        (lambda lab: lab.finalist(TrendLike.name, explored=_foreign), "même expérience"),
        (
            lambda lab: lab.finalist(TrendLike.name, exploration_changes={"strategy_version": "2.0.0"}),
            "même stratégie",
        ),
        (
            lambda lab: lab.finalist(TrendLike.name, exploration_changes={"claim": "TECHNICAL"}),
            "MARKET",
        ),
        (
            lambda lab: dataclasses.replace(
                lab.finalist(TrendLike.name), exploration_spec=confirmation(strategy_id=TrendLike.name)
            ),
            "exploration",
        ),
        (
            lambda lab: dataclasses.replace(
                lab.finalist(TrendLike.name),
                request=lab.confirmation_request(lab.confirmation(TrendLike.name), phase="EXPLORATION"),
            ),
            "CONFIRMATION",
        ),
        (lambda lab: lab.finalist(TrendLike.name, seed=SESSION_SEED + 1), "graine"),
    ],
)
def test_a_finalist_that_is_not_admitted_is_refused_before_any_reading(
    lab: SealedLab, make: Callable[[SealedLab], Finalist], message: str
) -> None:
    finalists = [lab.finalist(MeanLike.name), make(lab)]
    with pytest.raises(ValidationRuleError, match=message):
        lab.session(finalists)
    assert (lab.recorder.runs, lab.recorder.exposures) == ([], [])


def test_two_finalists_of_one_family_or_an_empty_session_are_refused_before_any_reading(lab: SealedLab) -> None:
    with pytest.raises(ValidationRuleError, match="une seule finaliste par famille"):
        lab.session([lab.finalist(TrendLike.name), lab.finalist(TrendLike.name)])
    with pytest.raises(ValidationRuleError, match="sans finaliste"):
        lab.session([])
    assert (lab.recorder.runs, lab.recorder.exposures) == ([], [])


def test_a_session_id_is_given_by_the_session_only(lab: SealedLab) -> None:
    finalist = lab.finalist(TrendLike.name)
    preset = dataclasses.replace(finalist, request=dataclasses.replace(finalist.request, session_id=uuid4()))
    with pytest.raises(ValidationRuleError, match="séance"):
        lab.session([preset])
    exploring_spec = lab.spec(data_origins=(DataOrigin.EXTERNAL_HISTORICAL,))
    exploring = dataclasses.replace(lab.request(spec=exploring_spec), session_id=uuid4())
    with pytest.raises(BacktestError, match="séance"):
        lab.run(exploring)
    assert lab.recorder.exposures == []


def test_a_session_reads_each_finalist_once_under_one_batch_and_judges_them_together(lab: SealedLab) -> None:
    finalists = [lab.finalist(TrendLike.name), lab.finalist(MeanLike.name)]
    session = lab.session(finalists)
    assert [report.result.experiment_id for report in session.reports] == [
        f.request.spec.experiment_id for f in finalists
    ]
    exposures = lab.recorder.exposures
    assert [e.role for e in exposures] == ["CONFIRMATION", "CONFIRMATION"]
    assert {e.batch_id for e in exposures} == {session.batch_id}
    assert session.batch_id is not None
    for report, verdict in zip(session.reports, session.verdicts, strict=True):
        assert report.exposure.batch_id == session.batch_id
        assert verdict.experiment_id == report.result.experiment_id
        assert verdict.n == len(r_values(report.outcomes["REALISTIC"].trades))
        assert (verdict.correction, verdict.family_size) == ("HOLM", 2)
    assert [v.family for v in session.verdicts] == [TrendLike.name, MeanLike.name]
    judged = zip(finalists, session.reports, session.verdicts, session.decisions, strict=True)
    for finalist, report, verdict, decision in judged:
        # R7 jugé sur la forme structurée : la décision suit le verdict ; sans preuves de marché, jamais SUPPORTED
        expected = "INCONCLUSIVE" if verdict.decision == "SUPPORTED" else verdict.decision
        assert decision.decision == expected
        assert R7_UNSTRUCTURED not in decision.reasons
        assert (decision.p_value, decision.family_size, decision.correction) == (verdict.p_value, 2, "HOLM")
        assert verdict.n >= 30  # valeur p calculée, pas comptée à 1
        assert decision.p_value == report.result.p_value
        # même graine, mêmes R : la valeur p de la décision est celle du résultat d'exécution qu'elle cite
        recorded = decision_result(
            finalist.request.spec, decision, base=report.result, result_id=uuid4(), completed_at=lab.clock.now()
        )
        assert recorded.decision == decision.decision


def test_a_second_session_on_the_same_sealed_segment_is_refused(lab: SealedLab) -> None:
    lab.session([lab.finalist(TrendLike.name)])
    with pytest.raises(ExposureRefusedError, match="déjà exposées"):
        lab.session([lab.finalist(MeanLike.name)])
