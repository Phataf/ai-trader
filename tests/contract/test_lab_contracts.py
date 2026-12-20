"""Contrats du laboratoire (brouillon v0 stabilisé au jalon 2.1) : invariants de provenance, de préenregistrement,
de reproductibilité, de bibliothèque et de gouvernance des statuts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from traderia.core.contracts import DataOrigin, ValidationStatus
from traderia.core.contracts.lab import (
    DataQualityReport,
    DatasetDescriptor,
    DatasetFile,
    ExperimentResult,
    ExperimentSpec,
    KnowledgeEntry,
    ParameterBound,
    QualityFinding,
    RegimeState,
    SealedSegment,
    StrategySpec,
    StrategyStatusChange,
    dataset_content_digest,
    knowledge_as_of,
    quality_verdict,
    segments_overlap,
    weakest_origin,
)

T0 = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
SHA = "a" * 64
COMMIT = "0123456789abcdef0123456789abcdef01234567"


def merged(base: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return {**base, **changes}


# --- provenance ---------------------------------------------------------------------------------------------------


def test_weakest_origin_orders_evidence_strength() -> None:
    assert weakest_origin([DataOrigin.XM_DEMO, DataOrigin.EXTERNAL_HISTORICAL]) is DataOrigin.EXTERNAL_HISTORICAL
    assert weakest_origin([DataOrigin.XM_REAL, DataOrigin.SIMULATED]) is DataOrigin.SIMULATED
    assert weakest_origin([DataOrigin.XM_REAL]) is DataOrigin.XM_REAL
    with pytest.raises(ValueError, match="au moins une"):
        weakest_origin([])


# --- catalogue ----------------------------------------------------------------------------------------------------

FILES = (
    {"path": "bars/XAUUSD/2024.parquet", "sha256": "b" * 64, "rows": 10, "size_bytes": 1000},
    {"path": "bars/EURUSD/2024.parquet", "sha256": "c" * 64, "rows": 5, "size_bytes": 500},
)
LICENCE = {
    "licence": "conditions du dépôt public lues le 2026-12-06",
    "evidence": "https://example.org/terms",
    "checked_at": T0,
    "checked_by": "OWNER",
    "research_use": True,
    "storage": True,
}


def dataset(**changes: Any) -> DatasetDescriptor:
    files = changes.pop("files", FILES)
    built = tuple(DatasetFile.model_validate(f) for f in files)
    base: dict[str, Any] = {
        "dataset_id": "ext-m1-metals-fx",
        "version": "1.0.0",
        "title": "Barres M1 externes",
        "data_origin": DataOrigin.EXTERNAL_HISTORICAL,
        "kind": "BARS",
        "symbols": ("XAUUSD", "EURUSD"),
        "timeframe": "M1",
        "period_start": T0 - timedelta(days=400),
        "period_end": T0 - timedelta(days=30),
        "acquired_at": T0,
        "adapter": "mt5-csv-export",
        "adapter_version": "1.0.0",
        "source_ref": "https://example.org/data",
        "account_ref": "ext-public",
        "price_source": "ext-public-feed",
        "time_basis": "heure du serveur source (New York + 7 h) convertie en UTC",
        "licence": LICENCE,
        "files": files,
        "row_count": sum(f.rows for f in built),
        "content_sha256": dataset_content_digest(built),
    }
    return DatasetDescriptor.model_validate(merged(base, **changes))


def simulated_dataset(**changes: Any) -> DatasetDescriptor:
    generator = {"generator": "gbm-bars", "generator_version": "1.0.0", "seed": 7, "parameters": {"sigma": 0.01}}
    return dataset(
        **merged(
            {"data_origin": DataOrigin.SIMULATED, "licence": None, "generator": generator, "price_source": "sim-gbm-7"},
            **changes,
        )
    )


def test_dataset_digest_is_order_independent_and_checked() -> None:
    first = dataset()
    files = tuple(DatasetFile.model_validate(f) for f in reversed(FILES))
    assert dataset_content_digest(files) == first.content_sha256
    with pytest.raises(ValidationError, match="content_sha256"):
        dataset(content_sha256="d" * 64)
    with pytest.raises(ValidationError, match="row_count"):
        dataset(row_count=99)


def test_dataset_external_requires_proven_rights() -> None:
    with pytest.raises(ValidationError, match="droits"):
        dataset(licence=None)
    with pytest.raises(ValidationError, match="droits"):
        dataset(licence=merged(LICENCE, storage=False))


def test_dataset_generator_only_for_simulated() -> None:
    assert simulated_dataset().generator is not None
    with pytest.raises(ValidationError, match="générateur"):
        simulated_dataset(generator=None)
    with pytest.raises(ValidationError, match="générateur"):
        dataset(generator=simulated_dataset().generator)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"period_end": T0 - timedelta(days=500)}, "période vide"),
        ({"acquired_at": T0 - timedelta(days=60)}, "disponibles à son acquisition"),
        ({"timeframe": None}, "unité de temps"),
        ({"kind": "CALENDAR"}, "unité de temps"),
        ({"symbols": ()}, "symboles"),
        ({"symbols": ("XAUUSD", "XAUUSD")}, "symbole en double"),
        ({"supersedes_version": "1.0.0"}, "version antérieure"),
    ],
)
def test_dataset_coherence(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        dataset(**changes)


@pytest.mark.parametrize("path", ["/abs/file.parquet", "bars/../secret.parquet", "C:\\data.parquet"])
def test_dataset_files_are_relative_without_escape(path: str) -> None:
    with pytest.raises(ValidationError):
        DatasetFile(path=path, sha256=SHA, rows=1, size_bytes=1)


def finding(severity: str, check: str = "GAP") -> QualityFinding:
    return QualityFinding.model_validate({"check": check, "severity": severity, "count": 1, "detail": "constat"})


def test_quality_verdict_follows_worst_severity() -> None:
    assert quality_verdict([]) == "PASS"
    assert quality_verdict([finding("INFO")]) == "PASS"
    assert quality_verdict([finding("INFO"), finding("WARNING")]) == "WARN"
    assert quality_verdict([finding("WARNING"), finding("ERROR")]) == "FAIL"


def test_quality_report_verdict_must_match_findings() -> None:
    base: dict[str, Any] = {
        "report_id": uuid4(),
        "dataset_id": "ext-m1-metals-fx",
        "dataset_version": "1.0.0",
        "content_sha256": SHA,
        "data_origin": DataOrigin.EXTERNAL_HISTORICAL,
        "checked_at": T0,
        "checker_version": "1.0.0",
        "rows_checked": 15,
        "thresholds": {"outlier_mad": 12},
        "findings": (finding("ERROR", "DUPLICATE"),),
        "verdict": "FAIL",
    }
    assert DataQualityReport.model_validate(base).verdict == "FAIL"
    with pytest.raises(ValidationError, match="verdict"):
        DataQualityReport.model_validate(merged(base, verdict="PASS"))


# --- préenregistrement --------------------------------------------------------------------------------------------

REF = {
    "dataset_id": "ext-m1-metals-fx",
    "version": "1.0.0",
    "content_sha256": SHA,
    "data_origin": "EXTERNAL_HISTORICAL",
    "price_source": "ext-public-feed",
    "symbols": ("XAUUSD", "EURUSD"),
}
SPLIT = {
    "holdout_id": "ext-m1-2026-test",
    "holdout_symbols": ("XAUUSD",),
    "start": T0 - timedelta(days=400),
    "train_end": T0 - timedelta(days=200),
    "validation_end": T0 - timedelta(days=100),
    "end": T0 - timedelta(days=30),
    "embargo_trading_days": 2,
}
TEST = {"metric": "mean-r", "statistic": "mean-r-t-test", "alternative": "GREATER", "alpha": 0.1}


def spec_data(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "experiment_id": uuid4(),
        "registered_at": T0,
        "registered_by": "LAB_AGENT",
        "title": "Cassure d'ouverture sur l'or",
        "kind": "STRATEGY_BACKTEST",
        "hypothesis": "La cassure du range d'ouverture de Londres a un gain net positif après coûts.",
        "hypothesis_origin": "REPLICATION",
        "family": "orb-2026",
        "purpose": "EXPLORATORY",
        "primary_test": merged(TEST, correction="BENJAMINI_HOCHBERG"),
        "metrics": ("mean-r", "win-rate", "max-drawdown-r"),
        "strategy_id": "xau-orb-london",
        "strategy_version": "1.0.0",
        "data_origins": ("EXTERNAL_HISTORICAL",),
        "datasets": (REF,),
        "split": SPLIT,
        "sample_description": "Toutes les séances de Londres de la période, coûts de base et majorés.",
        "min_sample": 150,
        "min_sample_unit": "TRADES",
        "success_criteria": "Gain net > 0 après coûts majorés, sur deux sous-périodes sur trois.",
        "failure_criteria": "Gain net <= 0 après coûts de base.",
        "futility_rule": "Après 100 trades, borne haute à 90 % sous zéro.",
        "cost_assumptions": "spread horaire observé, glissement 0,05, commission nulle",
        "cost_stress": {},
        "seed": 20261206,
    }
    return merged(base, **changes)


def test_valid_preregistration() -> None:
    spec = ExperimentSpec.model_validate(spec_data())
    assert spec.cost_stress is not None
    assert spec.cost_stress.spread_multiplier == Decimal("1.5")
    assert spec.cost_stress.cost_markup == Decimal("0.25")


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"primary_test": None}, "test principal"),
        ({"primary_test": merged(TEST, correction="HOLM")}, "Benjamini-Hochberg"),
        ({"purpose": "CONFIRMATORY"}, "Holm"),
        ({"primary_test": merged(TEST, metric="sharpe", correction="BENJAMINI_HOCHBERG")}, "figure dans metrics"),
        ({"purpose": "DESCRIPTIVE"}, "descriptive"),
        ({"metrics": ("mean-r", "mean-r")}, "indicateur en double"),
        ({"split": None}, "séparation chronologique"),
        ({"strategy_version": None}, "version précise"),
        ({"cost_stress": None}, "scénarios majorés"),
        ({"cost_assumptions": ""}, "scénarios majorés"),
        ({"min_sample_unit": "OBSERVATIONS"}, "en trades"),
        ({"cost_stress": {"spread_multiplier": "1.2"}}, "1,5 au moins"),
        ({"cost_stress": {"cost_markup": "0.1"}}, "25 % au moins"),
        ({"cost_stress": {"cost_markup": "NaN"}}, "finite"),
        ({"datasets": ()}, "versions exactes"),
        ({"data_origins": ("EXTERNAL_HISTORICAL", "XM_DEMO")}, "provenances des jeux"),
        ({"data_origins": ("XM_DEMO",)}, "provenance déclarée"),
        ({"datasets": (REF, REF)}, "jeu de données en double"),
        ({"split": merged(SPLIT, validation_end=SPLIT["end"])}, "segments chronologiques"),
        ({"min_sample": 0}, "greater than or equal"),
    ],
)
def test_preregistration_refusals(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ExperimentSpec.model_validate(spec_data(**changes))


def test_confirmation_never_rests_on_simulated_data_only() -> None:
    simulated_ref = merged(REF, data_origin="SIMULATED", price_source="sim-gbm-7")
    with pytest.raises(ValidationError, match="SIMULATED"):
        ExperimentSpec.model_validate(
            spec_data(
                purpose="CONFIRMATORY",
                primary_test=merged(TEST, correction="HOLM"),
                data_origins=("SIMULATED",),
                datasets=(simulated_ref,),
            )
        )


def test_descriptive_study_has_no_test_and_no_strategy() -> None:
    study = ExperimentSpec.model_validate(
        spec_data(
            kind="SEASONALITY",
            purpose="DESCRIPTIVE",
            primary_test=None,
            strategy_id=None,
            strategy_version=None,
            split=None,
            cost_stress=None,
            cost_assumptions="",
            min_sample_unit="OBSERVATIONS",
        )
    )
    assert study.primary_test is None


def test_forward_follow_up_is_xm_only_without_split() -> None:
    forward = spec_data(
        kind="STRATEGY_FORWARD",
        purpose="PROSPECTIVE",
        primary_test=merged(TEST, correction="HOLM"),
        data_origins=("XM_DEMO",),
        datasets=(),
        split=None,
    )
    assert ExperimentSpec.model_validate(forward).kind == "STRATEGY_FORWARD"
    with pytest.raises(ValidationError, match="données XM"):
        ExperimentSpec.model_validate(merged(forward, data_origins=("EXTERNAL_HISTORICAL",)))
    with pytest.raises(ValidationError, match="toutes ses données sont futures"):
        ExperimentSpec.model_validate(merged(forward, split=SPLIT))


def test_model_comparison_names_at_least_two_models() -> None:
    changes: dict[str, Any] = {
        "kind": "MODEL_COMPARISON",
        "strategy_id": None,
        "strategy_version": None,
        "split": None,
        "min_sample_unit": "OBSERVATIONS",
    }
    with pytest.raises(ValidationError, match="au moins deux"):
        ExperimentSpec.model_validate(spec_data(**changes, model_refs=("model-a",)))
    assert ExperimentSpec.model_validate(spec_data(**changes, model_refs=("model-a", "model-b"))).model_refs


# --- résultats ----------------------------------------------------------------------------------------------------

REPRO = {
    "spec_sha256": SHA,
    "code_ref": COMMIT,
    "code_dirty": False,
    "config_sha256": SHA,
    "dataset_sha256s": (SHA,),
    "seed": 20261206,
    "environment_sha256": SHA,
    "python_version": "3.13.1",
    "platform": "Windows-10",
}


def result_data(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "result_id": uuid4(),
        "experiment_id": uuid4(),
        "completed_at": T0,
        "status": "COMPLETED",
        "decision": "NOT_SUPPORTED",
        "n_observations": 180,
        "n_unit": "TRADES",
        # jour du serveur et qualité des données écrits explicitement
        "metrics": {"mean-r": -0.04, "server_day_measured": True, "data_quality_resolved": True},
        "estimate": {"value": -0.04, "ci_low": -0.12, "ci_high": 0.04, "ci_level": 0.9},
        "p_value": 0.71,
        "adjusted_p_value": 0.93,
        "correction": "BENJAMINI_HOCHBERG",
        "family_size": 6,
        "data_origins": ("EXTERNAL_HISTORICAL",),
        "reproducibility": REPRO,
        "analysis": "Gain brut absorbé par le spread aux heures de faible liquidité.",
    }
    return merged(base, **changes)


def test_negative_result_is_a_full_result() -> None:
    result = ExperimentResult.model_validate(result_data())
    assert result.decision == "NOT_SUPPORTED"
    assert result.evidence_origin is DataOrigin.EXTERNAL_HISTORICAL


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"decision": "SUPPORTED", "status": "FUTILE"}, "menée à terme"),
        ({"decision": "SUPPORTED", "reproducibility": merged(REPRO, code_dirty=True)}, "non versionné"),
        ({"decision": "SUPPORTED", "data_origins": ("SIMULATED",)}, "jamais une preuve"),
        ({"decision": "SUPPORTED", "data_origins": ("XM_DEMO", "SIMULATED")}, "jamais une preuve"),
        ({"status": "ABORTED"}, "ne conclut pas"),
        ({"status": "INVALIDATED", "decision": "INCONCLUSIVE"}, "invalidé cite"),
        ({"supersedes_result_id": uuid4()}, "invalidé cite"),
        ({"adjusted_p_value": 0.5}, "ne diminue jamais"),
        ({"family_size": None}, "taille de la famille"),
        ({"adjusted_p_value": None}, "sans p ajusté"),
        ({"analysis": ""}, "at least 1 character"),
        ({"estimate": {"value": 0.2, "ci_low": -0.1, "ci_high": 0.1, "ci_level": 0.9}}, "ci_low <= value"),
        ({"reproducibility": merged(REPRO, code_ref="abc1234")}, "pattern"),
    ],
)
def test_result_refusals(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ExperimentResult.model_validate(result_data(**changes))


def test_invalidation_keeps_the_trace() -> None:
    first = ExperimentResult.model_validate(result_data())
    invalidation = ExperimentResult.model_validate(
        result_data(
            status="INVALIDATED",
            decision="INCONCLUSIVE",
            supersedes_result_id=first.result_id,
            analysis="Biais d'anticipation découvert dans le calcul du range.",
        )
    )
    assert invalidation.supersedes_result_id == first.result_id
    with pytest.raises(ValidationError, match="lui-même"):
        ExperimentResult.model_validate(
            result_data(
                result_id=first.result_id,
                status="INVALIDATED",
                decision="INCONCLUSIVE",
                supersedes_result_id=first.result_id,
            )
        )


def test_supported_result_from_mixed_origins_inherits_the_weakest() -> None:
    result = ExperimentResult.model_validate(
        result_data(decision="SUPPORTED", data_origins=("XM_DEMO", "EXTERNAL_HISTORICAL"), adjusted_p_value=0.8)
    )
    assert result.evidence_origin is DataOrigin.EXTERNAL_HISTORICAL


# --- bibliothèque -------------------------------------------------------------------------------------------------

SPACE = (
    {"name": "range_minutes", "kind": "INT", "low": 15, "high": 120, "step": 15},
    {"name": "stop_atr", "kind": "FLOAT", "low": 0.5, "high": 3.0},
    {"name": "session", "kind": "CHOICE", "choices": ("london", "new_york")},
    {"name": "trail", "kind": "BOOL"},
)
COMPONENTS = (
    {
        "role": "SIGNAL",
        "component_id": "opening-range",
        "component_version": "1.0.0",
        "parameter_names": ("range_minutes",),
    },
    {"role": "ENTRY", "component_id": "breakout-stop-order", "component_version": "1.0.0"},
    {
        "role": "EXIT",
        "component_id": "atr-stop-and-close",
        "component_version": "1.0.0",
        "parameter_names": ("stop_atr",),
    },
)


def strategy_data(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "strategy_id": "xau-orb-london",
        "version": "1.1.0",
        "family": "orb",
        "approach": "DETERMINISTIC",
        "description": "Cassure du range d'ouverture.",
        "components": COMPONENTS,
        "parameter_space": SPACE,
        "parameters": {"range_minutes": 30, "stop_atr": 1.5, "session": "london", "trail": False},
        "universe_rule": "métaux éligibles du jour",
        "entry_rules": "ordre stop au-delà du range",
        "exit_rules": "stop serveur, sortie en fin de séance",
        "stop_rule": "stop serveur de l'autre côté du range, jamais élargi",
        "horizon": "INTRADAY",
        "typical_holding": "intrajournalier",
        "created_at": T0,
        "created_by": "LAB_AGENT",
        "parent_version": "1.0.0",
    }
    return merged(base, **changes)


def test_strategy_with_bounded_parameters() -> None:
    assert StrategySpec.model_validate(strategy_data()).parameters["range_minutes"] == 30


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"parameters": {"range_minutes": 20, "stop_atr": 1.5, "session": "london", "trail": False}}, "hors de"),
        ({"parameters": {"range_minutes": 135, "stop_atr": 1.5, "session": "london", "trail": False}}, "hors de"),
        ({"parameters": {"range_minutes": 30.0, "stop_atr": 1.5, "session": "london", "trail": False}}, "hors de"),
        ({"parameters": {"range_minutes": 30, "stop_atr": 1.5, "session": "tokyo", "trail": False}}, "hors de"),
        ({"parameters": {"range_minutes": 30, "stop_atr": 1.5, "session": "london", "trail": 1}}, "hors de"),
        ({"parameters": {"range_minutes": True, "stop_atr": 1.5, "session": "london", "trail": False}}, "hors de"),
        ({"parameters": {"range_minutes": 30, "stop_atr": 1.5, "session": "london"}}, "chaque paramètre"),
        ({"components": COMPONENTS[:2]}, "une sortie"),
        ({"components": (COMPONENTS[0], COMPONENTS[0], COMPONENTS[2])}, "composant en double"),
        (
            {"components": (merged(COMPONENTS[0], parameter_names=("unknown",)), *COMPONENTS[1:])},
            "non déclaré",
        ),
        ({"parameter_space": (*SPACE, SPACE[0])}, "deux fois"),
        ({"approach": "ACCEPTANCE_TEST"}, "recette"),
        ({"parent_version": "1.2.0"}, "précède"),
        ({"stop_rule": ""}, "at least 1 character"),
    ],
)
def test_strategy_refusals(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        StrategySpec.model_validate(strategy_data(**changes))


@pytest.mark.parametrize(
    "bound",
    [
        {"name": "x", "kind": "INT", "low": 2, "high": 1},
        {"name": "x", "kind": "INT", "low": 0.5, "high": 3},
        {"name": "x", "kind": "FLOAT", "low": 0, "high": 1, "choices": ("a", "b")},
        {"name": "x", "kind": "CHOICE", "choices": ("a",)},
        {"name": "x", "kind": "CHOICE", "choices": ("a", "a")},
        {"name": "x", "kind": "BOOL", "low": 0},
        {"name": "X-bad", "kind": "BOOL"},
    ],
)
def test_parameter_bound_refusals(bound: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ParameterBound.model_validate(bound)


def test_float_step_is_respected() -> None:
    bound = ParameterBound(name="x", kind="FLOAT", low=0.0, high=1.0, step=0.1)
    assert bound.admits(0.3)
    assert not bound.admits(0.35)
    assert not bound.admits(float("nan"))


def status_change(**changes: Any) -> StrategyStatusChange:
    base: dict[str, Any] = {
        "change_id": uuid4(),
        "strategy_id": "xau-orb-london",
        "version": "1.1.0",
        "from_status": "DRAFT",
        "to_status": "LAB_CANDIDATE",
        "decided_at": T0,
        "decided_by": "LAB_AGENT",
        "reason": "Critères de la porte 2 remplis sur historique externe.",
        "evidence_experiment_ids": (uuid4(),),
    }
    return StrategyStatusChange.model_validate(merged(base, **changes))


def test_lab_can_propose_a_candidate() -> None:
    assert status_change().to_status is ValidationStatus.LAB_CANDIDATE
    assert status_change(from_status=None, to_status="DRAFT", evidence_experiment_ids=()).from_status is None


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"to_status": "DEMO_ADMITTED"}, "acte du propriétaire"),
        ({"from_status": "LAB_CANDIDATE", "to_status": "OFFENSIVE_QUALIFIED"}, "acte du propriétaire"),
        ({"from_status": "DEMO_ADMITTED", "to_status": "SUSPENDED"}, "acte du propriétaire"),
        ({"from_status": "DEMO_ADMITTED", "to_status": "RETIRED"}, "acte du propriétaire"),
        ({"evidence_experiment_ids": ()}, "cite ses expériences"),
        ({"from_status": None}, "naît au statut DRAFT"),
        ({"from_status": "LAB_CANDIDATE"}, "sans effet"),
        ({"from_status": "RETIRED", "to_status": "DRAFT", "decided_by": "OWNER"}, "définitif"),
        (
            {"decided_by": "OWNER", "from_status": "LAB_CANDIDATE", "to_status": "OFFENSIVE_QUALIFIED"},
            "suit l'admission",
        ),
        (
            {"decided_by": "OWNER", "from_status": "DEMO_ADMITTED", "to_status": "OFFENSIVE_QUALIFIED"},
            "certificat",
        ),
        ({"certificate_ref": SHA}, "OFFENSIVE_QUALIFIED"),
    ],
)
def test_status_governance(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        status_change(**changes)


def test_owner_admits_and_qualifies_with_certificate() -> None:
    admitted = status_change(decided_by="OWNER", from_status="LAB_CANDIDATE", to_status="DEMO_ADMITTED")
    assert admitted.to_status is ValidationStatus.DEMO_ADMITTED
    qualified = status_change(
        decided_by="OWNER", from_status="DEMO_ADMITTED", to_status="OFFENSIVE_QUALIFIED", certificate_ref=SHA
    )
    assert qualified.certificate_ref == SHA


# --- connaissances et régimes -------------------------------------------------------------------------------------


def knowledge(**changes: Any) -> KnowledgeEntry:
    base: dict[str, Any] = {
        "knowledge_id": uuid4(),
        "revision": 2,
        "statement": "Le momentum M15 sur l'indice ne survit pas au spread de la séance asiatique.",
        "status": "REFUTED",
        "hypothesis_origin": "FAILURE",
        "confidence": 0.8,
        "scope": "US500, M15, séance asiatique, 2023-2025",
        "tags": ("momentum", "costs"),
        "evidence_experiment_ids": (uuid4(),),
        "data_origins": ("EXTERNAL_HISTORICAL",),
        "created_at": T0 - timedelta(days=3),
        "updated_at": T0,
        "updated_by": "LAB_AGENT",
        "evidence_data_until": T0 - timedelta(days=30),
    }
    return KnowledgeEntry.model_validate(merged(base, **changes))


def test_refuted_knowledge_is_kept_with_its_evidence() -> None:
    entry = knowledge()
    assert entry.status == "REFUTED"
    assert entry.evidence_origin is DataOrigin.EXTERNAL_HISTORICAL


def test_hypothesis_needs_no_evidence_yet() -> None:
    entry = knowledge(
        status="HYPOTHESIS",
        evidence_experiment_ids=(),
        data_origins=(),
        evidence_data_until=None,
        revision=1,
        created_at=T0,
    )
    assert entry.evidence_origin is None
    assert entry.usable_at(T0)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"evidence_experiment_ids": ()}, "cite ses expériences"),
        ({"status": "DECAYED", "evidence_experiment_ids": ()}, "cite ses expériences"),
        ({"data_origins": ()}, "provenance de ses preuves"),
        ({"status": "SUPPORTED", "data_origins": ("SIMULATED",)}, "jamais une preuve"),
        ({"status": "SUPPORTED", "data_origins": ("XM_DEMO", "SIMULATED")}, "jamais une preuve"),
        ({"evidence_data_until": None}, "dernière donnée"),
        ({"evidence_data_until": T0 + timedelta(seconds=1)}, "postérieures à la révision"),
        ({"updated_at": T0 - timedelta(days=4)}, "avant created_at"),
        ({"revision": 1}, "première révision"),
        ({"confidence": 1.2}, "less than or equal"),
    ],
)
def test_knowledge_refusals(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        knowledge(**changes)


def test_knowledge_cannot_supersede_itself() -> None:
    entry = knowledge()
    with pytest.raises(ValidationError, match="elle-même"):
        knowledge(knowledge_id=entry.knowledge_id, supersedes=(entry.knowledge_id,))


def test_no_retroactive_knowledge_enters_a_replay() -> None:
    first = knowledge(
        status="HYPOTHESIS",
        evidence_experiment_ids=(),
        data_origins=(),
        evidence_data_until=None,
        revision=1,
        created_at=T0 - timedelta(days=3),
        updated_at=T0 - timedelta(days=3),
    )
    second = knowledge(knowledge_id=first.knowledge_id, created_at=first.created_at)  # révision 2, réfutée à T0
    late_evidence = knowledge(
        knowledge_id=first.knowledge_id,
        revision=3,
        created_at=first.created_at,
        updated_at=T0 + timedelta(days=10),
        evidence_data_until=T0 + timedelta(days=5),
    )
    entries = [late_evidence, second, first]
    assert knowledge_as_of(entries, T0 - timedelta(days=4)) == {}
    assert knowledge_as_of(entries, T0 - timedelta(days=1))[first.knowledge_id] is first
    assert knowledge_as_of(entries, T0)[first.knowledge_id] is second
    assert knowledge_as_of(entries, T0 + timedelta(days=10))[first.knowledge_id] is late_evidence
    assert not late_evidence.usable_at(T0 + timedelta(days=6))


def regime(**changes: Any) -> RegimeState:
    base: dict[str, Any] = {
        "state_id": uuid4(),
        "scope": "SYMBOL",
        "symbol": "XAUUSD",
        "timeframe": "H1",
        "as_of": T0,
        "available_at": T0 + timedelta(seconds=30),
        "valid_until": T0 + timedelta(hours=4),
        "model_trained_until": T0 - timedelta(days=30),
        "observations": 500,
        "status": "ESTIMATED",
        "regime": "high-vol-trend",
        "confidence": 0.7,
        "dimensions": {"volatility_pct": 0.91, "trend_strength": 0.6},
        "probabilities": {"high-vol-trend": 0.7, "high-vol-range": 0.2, "low-vol": 0.1},
        "model_id": "vol-trend-hmm",
        "model_version": "0.1.0",
        "validation": "EXPERIMENTAL",
        "input_origins": ("XM_DEMO",),
        "data_origin": "XM_DEMO",
    }
    return RegimeState.model_validate(merged(base, **changes))


def test_regime_state_is_published_after_its_data() -> None:
    assert regime().regime == "high-vol-trend"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"available_at": T0 - timedelta(seconds=1)}, "après sa dernière donnée"),
        ({"regime": "calm"}, "parmi les probabilités"),
        ({"probabilities": {"high-vol-trend": 0.7, "low-vol": 0.2}}, "somme 1"),
        ({"probabilities": {"high-vol-trend": 0.5, "Bad Label": 0.5}}, "étiquette"),
        ({"validation": "VALIDATED"}, "cite son expérience"),
        (
            {
                "validation": "VALIDATED",
                "experiment_id": uuid4(),
                "input_origins": ("XM_DEMO", "SIMULATED"),
                "data_origin": "SIMULATED",
            },
            "jamais une preuve",
        ),
        ({"input_origins": ("XM_DEMO", "EXTERNAL_HISTORICAL")}, "provenance la plus faible"),
        ({"dimensions": {"volatility_pct": float("inf")}}, "finite"),
        ({"valid_until": T0}, "valid_until"),
        ({"model_trained_until": T0 + timedelta(minutes=1)}, "postérieures à la publication"),
        ({"confidence": None}, "porte sa confiance"),
        ({"scope": "MARKET"}, "portée"),
        ({"scope": "ASSET_CLASS"}, "portée"),
        ({"scope": "ASSET_CLASS", "symbol": None}, "portée"),
        ({"scope": "UNIVERSE", "symbol": None, "asset_class": "METAL"}, "portée"),
    ],
)
def test_regime_refusals(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        regime(**changes)


# --- retours du propriétaire du 2026-12-06 : trois buts distincts, essais abandonnés, coûts, régimes ---------------


def test_prospective_qualification_is_the_forward_follow_up_only() -> None:
    with pytest.raises(ValidationError, match="qualification prospective"):
        ExperimentSpec.model_validate(spec_data(purpose="PROSPECTIVE", primary_test=merged(TEST, correction="HOLM")))
    forward = spec_data(kind="STRATEGY_FORWARD", data_origins=("XM_DEMO",), datasets=(), split=None)
    with pytest.raises(ValidationError, match="qualification prospective"):
        ExperimentSpec.model_validate(forward)
    with pytest.raises(ValidationError, match="Holm"):
        ExperimentSpec.model_validate(merged(forward, purpose="PROSPECTIVE"))


def test_sealed_test_segment_is_named() -> None:
    without_id = {key: value for key, value in SPLIT.items() if key != "holdout_id"}
    with pytest.raises(ValidationError, match="holdout_id"):
        ExperimentSpec.model_validate(spec_data(split=without_id))


def test_abandoned_trial_is_kept_without_execution() -> None:
    abandoned = ExperimentResult.model_validate(
        result_data(
            status="ABANDONED",
            decision="INCONCLUSIVE",
            n_observations=0,
            metrics={},
            estimate=None,
            p_value=None,
            adjusted_p_value=None,
            correction="NONE",
            family_size=None,
            reproducibility=None,
            analysis="Hypothèse redondante avec une connaissance réfutée.",
        )
    )
    assert abandoned.status == "ABANDONED"
    with pytest.raises(ValidationError, match="aucune pour un abandon"):
        ExperimentResult.model_validate(result_data(status="ABANDONED", decision="INCONCLUSIVE"))
    with pytest.raises(ValidationError, match="tout essai exécuté"):
        ExperimentResult.model_validate(result_data(reproducibility=None))


REALISTIC = {
    "scenario": "REALISTIC",
    "spread_multiplier": "1",
    "cost_markup": "0",
    "n_observations": 180,
    "metrics": {},
}
COMBINED = {
    "scenario": "COMBINED_STRESS",
    "spread_multiplier": "1.5",
    "cost_markup": "0.25",
    "n_observations": 180,
    "metrics": {},
}


def test_realistic_and_stressed_costs_are_kept_together() -> None:
    result = ExperimentResult.model_validate(result_data(cost_scenarios=(REALISTIC, COMBINED)))
    assert [item.scenario for item in result.cost_scenarios] == ["REALISTIC", "COMBINED_STRESS"]


@pytest.mark.parametrize(
    ("scenarios", "message"),
    [
        ((REALISTIC,), "au moins un scénario majoré"),
        ((COMBINED,), "scénario réaliste"),
        ((REALISTIC, REALISTIC), "en double"),
        ((REALISTIC, merged(COMBINED, scenario="SPREAD_STRESS")), "multiplicateurs incohérents"),
        ((merged(REALISTIC, spread_multiplier="1.2"), COMBINED), "multiplicateurs incohérents"),
        ((REALISTIC, merged(COMBINED, spread_multiplier="0.5")), "greater than or equal"),
    ],
)
def test_cost_scenario_refusals(scenarios: tuple[dict[str, Any], ...], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ExperimentResult.model_validate(result_data(cost_scenarios=scenarios))


def test_regime_can_declare_insufficient_data() -> None:
    insufficient: dict[str, Any] = {
        "status": "INSUFFICIENT_DATA",
        "regime": None,
        "probabilities": {},
        "confidence": None,
        "observations": 12,
        "reason": "12 barres H1 depuis la reprise de la collecte, 200 exigées",
    }
    unknown = regime(**insufficient)
    assert unknown.regime is None
    with pytest.raises(ValidationError, match="motif"):
        regime(**merged(insufficient, reason=""))
    with pytest.raises(ValidationError, match="données insuffisantes"):
        regime(status="INSUFFICIENT_DATA", reason="trop peu de données")
    with pytest.raises(ValidationError, match="régime estimé"):
        regime(regime=None, probabilities={})
    with pytest.raises(ValidationError, match="régime estimé"):
        regime(observations=0)


def test_regime_scopes() -> None:
    assert regime(horizon="SWING", timeframe="D1").horizon is not None
    assert regime(scope="ASSET_CLASS", symbol=None, asset_class="METAL").asset_class is not None
    assert regime(scope="UNIVERSE", symbol=None, universe="xm-demo-liquid").universe == "xm-demo-liquid"
    assert regime(scope="MARKET", symbol=None).symbol is None


def test_regime_replay_rule() -> None:
    live = regime()
    assert not live.usable_at(T0 - timedelta(seconds=1))  # avant sa dernière donnée
    assert live.usable_at(T0)  # recalculable : modèle entraîné avant as_of
    assert live.usable_at(T0 + timedelta(seconds=30))
    assert not live.usable_at(T0 + timedelta(hours=4))  # expiré : traité comme absent
    late_model = regime(model_trained_until=T0 + timedelta(seconds=10))  # modèle entraîné après as_of
    assert not late_model.usable_at(T0 + timedelta(seconds=20))  # ni publié, ni recalculable sans anticipation
    assert late_model.usable_at(T0 + timedelta(seconds=30))  # publié


# --- ADR 0035 §2.5 : segments scellés identifiés par leur contenu --------------------------------------------------


def segment(**changes: Any) -> SealedSegment:
    base: dict[str, Any] = {
        "holdout_id": "ext-m1-2026-test",
        "dataset_ids": ("ext-m1-metals-fx",),
        "price_sources": ("ext-public-feed",),
        "symbols": ("XAUUSD",),
        "start": T0 - timedelta(days=100),
        "end": T0 - timedelta(days=30),
    }
    return SealedSegment.model_validate(merged(base, **changes))


def test_sealed_segment_is_derived_from_the_content_of_the_experiment() -> None:
    spec = ExperimentSpec.model_validate(spec_data())
    assert spec.sealed_segment() == segment()
    assert (
        ExperimentSpec.model_validate(
            spec_data(
                kind="SEASONALITY",
                purpose="DESCRIPTIVE",
                primary_test=None,
                strategy_id=None,
                strategy_version=None,
                split=None,
                cost_stress=None,
                cost_assumptions="",
                min_sample_unit="OBSERVATIONS",
            )
        ).sealed_segment()
        is None
    )


def test_a_renamed_or_shifted_segment_still_overlaps() -> None:
    opened = segment()
    assert segments_overlap(opened, segment(holdout_id="another-name"))  # le nom ne compte pas
    assert segments_overlap(opened, segment(dataset_ids=("ext-copy",)))  # même flux, autre jeu
    assert segments_overlap(opened, segment(price_sources=("ext-other-feed",)))  # même jeu, autre version
    assert segments_overlap(opened, segment(start=T0 - timedelta(days=40), end=T0))  # période commune
    assert segments_overlap(opened, segment(symbols=("EURUSD", "XAUUSD")))  # un instrument commun suffit


def test_distinct_segments_do_not_overlap() -> None:
    opened = segment()
    other_data = segment(dataset_ids=("ext-copy",), price_sources=("ext-other-feed",))
    assert not segments_overlap(opened, other_data)
    assert not segments_overlap(opened, segment(symbols=("EURUSD",)))
    assert not segments_overlap(opened, segment(start=T0 - timedelta(days=30), end=T0))  # bornes adjacentes
    assert not segments_overlap(opened, segment(start=T0 - timedelta(days=200), end=T0 - timedelta(days=100)))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"symbols": ("XAUUSD", "EURUSD")}, "forme canonique"),
        ({"dataset_ids": ("b-set", "a-set")}, "forme canonique"),
        ({"price_sources": ("ext-a", "ext-a")}, "forme canonique"),
        ({"end": T0 - timedelta(days=100)}, "segment scellé vide"),
        ({"symbols": ()}, "at least 1"),
    ],
)
def test_sealed_segment_refusals(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        segment(**changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"split": merged(SPLIT, holdout_symbols=("US500",))}, "figurent dans les jeux de données"),
        ({"split": merged(SPLIT, holdout_symbols=("XAUUSD", "XAUUSD"))}, "en double"),
        ({"split": merged(SPLIT, holdout_symbols=())}, "at least 1"),
        ({"datasets": (merged(REF, price_source="xm-demo"),)}, "préfixe"),
        ({"datasets": (merged(REF, symbols=("XAUUSD", "XAUUSD")),)}, "symbole en double"),
    ],
)
def test_sealed_segment_declaration_refusals(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ExperimentSpec.model_validate(spec_data(**changes))


def test_every_confirmation_needs_a_sealed_segment() -> None:
    confirmation = spec_data(
        kind="REPLICATION",
        purpose="CONFIRMATORY",
        primary_test=merged(TEST, correction="HOLM"),
        strategy_id=None,
        strategy_version=None,
        min_sample_unit="OBSERVATIONS",
    )
    assert ExperimentSpec.model_validate(confirmation).sealed_segment() is not None
    with pytest.raises(ValidationError, match="réplication comprise"):
        ExperimentSpec.model_validate(merged(confirmation, split=None))


@pytest.mark.parametrize(
    ("origin", "source"),
    [
        (DataOrigin.EXTERNAL_HISTORICAL, "xm-demo"),
        (DataOrigin.SIMULATED, "ext-public-feed"),
        (DataOrigin.XM_DEMO, "xm-real"),
    ],
)
def test_price_source_cannot_pose_as_another_origin(origin: DataOrigin, source: str) -> None:
    with pytest.raises(ValidationError, match="préfixe"):
        if origin is DataOrigin.SIMULATED:
            simulated_dataset(price_source=source)
        elif origin is DataOrigin.XM_DEMO:
            dataset(data_origin=origin, licence=None, account_ref="xm-demo-a", price_source=source)
        else:
            dataset(price_source=source)


def test_result_records_the_opened_segment_by_content() -> None:
    opened = ExperimentResult.model_validate(result_data(opened_holdout=segment().model_dump()))
    assert opened.opened_holdout == segment()
    with pytest.raises(ValidationError, match="ni ouvert"):
        ExperimentResult.model_validate(
            result_data(
                status="ABANDONED",
                decision="INCONCLUSIVE",
                n_observations=0,
                reproducibility=None,
                opened_holdout=segment().model_dump(),
            )
        )


# --- ADR 0035 §2.6 : portée des preuves simulées ------------------------------------------------------------------

SIM_REF = merged(REF, data_origin="SIMULATED", price_source="sim-gbm-7")


def test_simulated_data_can_confirm_a_technical_claim_only() -> None:
    technical = spec_data(
        kind="REGIME",
        purpose="CONFIRMATORY",
        claim="TECHNICAL",
        primary_test=merged(TEST, correction="HOLM"),
        strategy_id=None,
        strategy_version=None,
        min_sample_unit="OBSERVATIONS",
        data_origins=("SIMULATED",),
        datasets=(SIM_REF,),
    )
    assert ExperimentSpec.model_validate(technical).claim == "TECHNICAL"
    synthetic = ExperimentSpec.model_validate(merged(technical, claim="SYNTHETIC"))
    assert synthetic.claim == "SYNTHETIC"
    with pytest.raises(ValidationError, match="confirmation sur les marchés"):
        ExperimentSpec.model_validate(merged(technical, claim="MARKET"))


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"claim": "SYNTHETIC"}, "synthétique"),  # données externes
        (
            {
                "kind": "STRATEGY_FORWARD",
                "purpose": "PROSPECTIVE",
                "claim": "TECHNICAL",
                "primary_test": merged(TEST, correction="HOLM"),
                "data_origins": ("XM_DEMO",),
                "datasets": (),
                "split": None,
            },
            "affirmation sur les marchés",
        ),
    ],
)
def test_claim_refusals_on_preregistration(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        ExperimentSpec.model_validate(spec_data(**changes))


def test_result_claim_scope() -> None:
    supported = {"decision": "SUPPORTED", "data_origins": ("SIMULATED",), "adjusted_p_value": 0.8}
    assert ExperimentResult.model_validate(result_data(**supported, claim="TECHNICAL")).claim == "TECHNICAL"
    assert ExperimentResult.model_validate(result_data(**supported, claim="SYNTHETIC")).claim == "SYNTHETIC"
    with pytest.raises(ValidationError, match="sur les marchés"):
        ExperimentResult.model_validate(result_data(**supported))
    with pytest.raises(ValidationError, match="synthétique"):
        ExperimentResult.model_validate(result_data(claim="SYNTHETIC", data_origins=("XM_DEMO", "SIMULATED")))


def test_knowledge_claim_scope() -> None:
    simulated = {"status": "SUPPORTED", "data_origins": ("SIMULATED",)}
    assert knowledge(**simulated, claim="TECHNICAL").claim == "TECHNICAL"
    with pytest.raises(ValidationError, match="sur les marchés"):
        knowledge(**simulated)
    with pytest.raises(ValidationError, match="synthétique"):
        knowledge(claim="SYNTHETIC")  # preuves externes
