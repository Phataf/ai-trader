"""Règles du registre du laboratoire appliquées par la base (migration 0002), sur des bases jetables.

Journal global des expositions (équivalences déclarées, règles (a) et (b), familles ouvertes ensemble, jeux dérivés,
accès concurrents), exécutions interrompues, ajout seul sur de vraies lignes, intégrité du contenu, gouvernance des
statuts (lignes OWNER avec enveloppe, consommée une fois, liée à la tête), preuves MARKET, lecture de l'AI Trader.
Parité : le module ``exposure`` et le déclencheur rendent le même verdict.
"""

from __future__ import annotations

import hashlib
import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.contract.test_lab_contracts import (
    REPRO,
    dataset,
    knowledge,
    regime,
    result_data,
    simulated_dataset,
    spec_data,
    strategy_data,
)
from tests.integration.admission_support import sound_experiment
from tests.pg_support import PgTestDatabase
from traderia.cli.lab import apply_plan, plan_declarations, read_declarations
from traderia.core.contracts import SignedEnvelope, StrategyStatusDecision, ValidationStatus
from traderia.core.contracts.lab import (
    DatasetDescriptor,
    ExperimentResult,
    ExperimentSpec,
    RegimeState,
    StrategySpec,
    StrategyStatusChange,
    weakest_origin,
)
from traderia.core.signing import open_envelope, seal
from traderia.lab.registry import (
    DataExposure,
    DatasetLineage,
    EquivalenceIndex,
    ExposureRefusedError,
    InstrumentEquivalence,
    InstrumentRef,
    LabRegistryError,
    OwnerDecisionRefusedError,
    PgLabRegistry,
    RegistryRefusedError,
    ResearchRun,
    find_conflicts,
    undeclared_instruments,
    unsigned_sha256,
)
from traderia.lab.registry.reproducibility import replay_check
from traderia.lab.registry.server_day import DEFAULT_ID, registered_server_day, required_engine_version
from traderia.lab.registry.store import insert_row

pytestmark = pytest.mark.integration

# Horloge des tests : deux minutes avant l'import. La base refuse un état enregistré avant sa publication :
# un test qui publie à T0 + 30 s ne doit pas dépendre du temps écoulé depuis l'import. Une expérience est enregistrée à
# l'heure courante (migration 0010 : registered_at à 5 minutes au plus de recorded_at, posé par la base) ; exécutions et
# résultats suivent T0.
T0 = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=2)
COMMIT = "0123456789abcdef0123456789abcdef01234567"
SHA = "e" * 64
SEGMENT = (datetime(2025, 6, 1, tzinfo=UTC), datetime(2025, 9, 1, tzinfo=UTC))


def engine_metrics(spec: ExperimentSpec, status: str) -> dict[str, Any]:
    """Version du moteur qu'un vrai backtest écrirait (``record_result`` la vérifie) : seulement pour un backtest de
    stratégie exécuté, jamais pour un essai abandonné ni une invalidation. Un test peut la remplacer par ``metrics``."""
    if spec.kind != "STRATEGY_BACKTEST" or status in ("ABANDONED", "INVALIDATED"):
        return {}
    default_day = registered_server_day(spec.cost_assumptions) == DEFAULT_ID
    return {"engine_version": required_engine_version(spec.registered_at, default_day=default_day)}


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as child:
        yield child


@pytest.fixture
def lab(db: PgTestDatabase) -> PgLabRegistry:
    return PgLabRegistry(db.as_role("tia_lab"))


def raw(engine: Engine, table: str, item: Any, extra: dict[str, Any] | None = None) -> None:
    """Écriture directe, sans les contrôles Python : la base seule décide."""
    with engine.begin() as connection:
        insert_row(connection, table, item, extra)


def extra_of(item: DataExposure) -> dict[str, Any]:
    """Colonnes d'une exposition que le contenu ne donne pas tel quel (comme ``PgLabRegistry.record_exposure``)."""
    return {"instruments": [i.key for i in item.instruments], "data_origin": item.data_origin.value}


def refusal(engine: Engine, table: str, item: Any, extra: dict[str, Any] | None = None) -> str:
    with pytest.raises(DBAPIError) as caught:
        raw(engine, table, item, extra)
    return str(caught.value.orig)


def equivalence(source: str, symbol: str, underlying: str, revision: int = 1, **over: Any) -> InstrumentEquivalence:
    base, _, profit = underlying.split(":", 1)[1].partition("/")
    data: dict[str, Any] = {
        "price_source": source,
        "symbol": symbol,
        "revision": revision,
        "underlying": underlying,
        "declared_by": "LAB_AGENT",
        "declared_at": T0,
        "evidence_kind": "SYMBOL_SPEC",
        "evidence_ref": f"spécification {source} {symbol}",
        "evidence_fields": {"currency_base": base, "currency_profit": profit},
        "justification": "devises de base et de cotation de la spécification",
    }
    return InstrumentEquivalence.model_validate({**data, **over})


def ref_of(item: DatasetDescriptor) -> dict[str, Any]:
    return {
        "dataset_id": item.dataset_id,
        "version": item.version,
        "content_sha256": item.content_sha256,
        "data_origin": item.data_origin,
        "price_source": item.price_source,
        "symbols": item.symbols,
    }


class Lab:
    """Un registre peuplé : un jeu externe XAUUSD/EURUSD déclaré, et des aides pour expérimenter."""

    def __init__(self, registry: PgLabRegistry) -> None:
        self.registry = registry
        self.data = dataset()
        registry.add_dataset(self.data)
        registry.declare_equivalence(equivalence("ext-public-feed", "XAUUSD", "metal:XAU/USD"))
        registry.declare_equivalence(equivalence("ext-public-feed", "EURUSD", "fx:EUR/USD"))

    def experiment(self, claim: str = "MARKET", **over: Any) -> ExperimentSpec:
        data = {
            "datasets": (ref_of(self.data),),
            "claim": claim,
            "family": f"fam-{uuid4().hex[:12]}",  # une famille par expérience : fermée après une confirmation (2.4)
            "registered_at": datetime.now(UTC),  # horodatage proche de celui de la base (0010)
            "futility_rule": "none",  # grammaire version 1 en vigueur depuis le 2026-12-08
            **over,
        }
        spec = ExperimentSpec.model_validate(spec_data(**data))
        return self.registry.register_experiment(spec)

    def run(self, spec: ExperimentSpec, at: datetime = T0 + timedelta(hours=1)) -> ResearchRun:
        item = ResearchRun(
            run_id=uuid4(),
            experiment_id=spec.experiment_id,
            claim=spec.claim,
            started_at=at,
            started_by="LAB_AGENT",
            code_ref=COMMIT,
            code_dirty=False,
            environment_sha256=SHA,
        )
        self.registry.start_run(item)
        return item

    def exposure(self, spec: ExperimentSpec, run: ResearchRun, role: str = "CONFIRMATION", **over: Any) -> DataExposure:
        datasets, instruments = self.registry.closure([f"{self.data.dataset_id}@{self.data.version}"])
        data: dict[str, Any] = {
            "exposure_id": uuid4(),
            "exposed_at": run.started_at + timedelta(minutes=1),
            "role": role,
            "claim": spec.claim,
            "experiment_id": spec.experiment_id,
            "run_id": run.run_id,
            "datasets": datasets,
            "instruments": instruments,
            "start": SEGMENT[0],
            "end": SEGMENT[1],
            "data_origins": ("EXTERNAL_HISTORICAL",),
        }
        return DataExposure.model_validate({**data, **over})

    def result(self, spec: ExperimentSpec, run: ResearchRun | None, **over: Any) -> ExperimentResult:
        data = result_data(
            experiment_id=spec.experiment_id,
            claim=spec.claim,
            completed_at=T0 + timedelta(hours=2),
            reproducibility={**REPRO, "spec_sha256": spec.spec_sha256},
        )
        metrics = {**engine_metrics(spec, over.get("status", data["status"])), **over.pop("metrics", data["metrics"])}
        item = ExperimentResult.model_validate({**data, **over, "metrics": metrics})
        self.registry.record_result(item, run.run_id if run else None)
        return item

    def confirm(self, spec: ExperimentSpec | None = None, **over: Any) -> DataExposure:
        spec = spec or self.experiment()
        item = self.exposure(spec, self.run(spec), **over)
        self.registry.record_exposure(item)
        return item


ABANDON: dict[str, Any] = {
    "status": "ABANDONED",
    "decision": "INCONCLUSIVE",
    "reproducibility": None,
    "n_observations": 0,
}


@pytest.fixture
def world(lab: PgLabRegistry) -> Lab:
    return Lab(lab)


def declared(instruments: tuple[InstrumentRef, ...], **over: Any) -> DataExposure:
    data: dict[str, Any] = {
        "exposure_id": uuid4(),
        "exposed_at": T0,
        "role": "DECLARED",
        "instruments": instruments,
        "start": datetime(2025, 1, 2, tzinfo=UTC),
        "end": datetime(2026, 5, 15, tzinfo=UTC),
        "data_origins": ("EXTERNAL_HISTORICAL",),
        "evidence": "research/sim_v2 (commit c00b903), étude du cadrage",
    }
    return DataExposure.model_validate({**data, **over})


# --- parcours complet et conservation de tous les essais --------------------------------------------------------------


def test_a_negative_result_is_kept_with_its_run_exposure_and_spec_digest(world: Lab) -> None:
    spec = world.experiment()
    assert spec.spec_sha256 is not None
    run = world.run(spec)
    world.registry.record_exposure(world.exposure(spec, run, role="EXPLORATION"))
    world.result(spec, run, decision="NOT_SUPPORTED")
    assert world.registry.open_runs() == []
    assert [r.decision for r in world.registry.results(spec.experiment_id)] == ["NOT_SUPPORTED"]


def test_an_interrupted_run_must_be_closed_by_an_aborted_result_before_any_new_trial(world: Lab) -> None:
    spec = world.experiment()
    first = world.run(spec)
    world.registry.record_exposure(world.exposure(spec, first, role="SELECTION"))  # acquise malgré l'interruption
    assert [r.run_id for r in world.registry.open_runs(spec.experiment_id)] == [first.run_id]
    with pytest.raises(RegistryRefusedError, match="ABORTED"):
        world.run(spec, T0 + timedelta(hours=3))
    world.result(spec, first, status="ABORTED", decision="INCONCLUSIVE", analysis="processus arrêté")
    with pytest.raises(RegistryRefusedError, match="close"):
        world.registry.record_exposure(world.exposure(spec, first, role="SELECTION"))
    second = world.run(spec, T0 + timedelta(hours=3))
    assert world.registry.open_runs() == [second]
    assert len(world.registry.exposures()) == 1


def test_a_result_cannot_predate_its_exposures_nor_open_a_segment_without_one(world: Lab) -> None:
    spec = world.experiment()
    run = world.run(spec)
    world.registry.record_exposure(world.exposure(spec, run, role="EXPLORATION", exposed_at=T0 + timedelta(hours=5)))
    with pytest.raises(RegistryRefusedError, match="antérieur"):
        world.result(spec, run)
    holdout = {
        "holdout_id": "ext-m1-2026-test",
        "dataset_ids": (world.data.dataset_id,),
        "price_sources": (world.data.price_source,),
        "symbols": ("XAUUSD",),
        "start": SEGMENT[0],
        "end": SEGMENT[1],
    }
    with pytest.raises(RegistryRefusedError, match="CONFIRMATION"):
        world.result(spec, run, completed_at=T0 + timedelta(hours=6), opened_holdout=holdout)


def test_abandon_only_before_any_run(world: Lab) -> None:
    untouched = world.experiment()
    world.result(untouched, None, **ABANDON)
    with pytest.raises(RegistryRefusedError, match="abandonnée"):
        world.run(untouched)
    started = world.experiment()
    world.run(started)
    with pytest.raises(RegistryRefusedError, match="ABORTED"):
        world.result(started, None, **ABANDON)


# --- expositions : règles (a) et (b) ----------------------------------------------------------------------------------


def test_a_second_confirmation_on_the_same_data_is_refused_by_python_and_by_the_database(world: Lab, db: Any) -> None:
    first = world.confirm()
    spec = world.experiment()
    second = world.exposure(spec, world.run(spec))
    with pytest.raises(ExposureRefusedError) as caught:
        world.registry.record_exposure(second)
    assert str(first.exposure_id) in str(caught.value)
    message = refusal(db.as_role("tia_lab"), "data_exposures", second, extra_of(second))
    assert "SAME_DATA" in message and "SAME_MARKET" in message


def test_explored_market_data_never_becomes_a_virgin_confirmation_sample_on_another_feed(world: Lab, db: Any) -> None:
    gold = InstrumentRef(price_source="ftmo-feed", symbol="XAUUSD")
    world.registry.declare_equivalence(equivalence("ftmo-feed", "XAUUSD", "metal:XAU/USD"))
    world.registry.record_exposure(declared((gold,)))  # étude du cadrage, autre courtier, autre unité de temps
    spec = world.experiment()
    run = world.run(spec)
    with pytest.raises(ExposureRefusedError, match="SAME_MARKET"):
        world.registry.record_exposure(world.exposure(spec, run))
    technical = world.experiment(claim="TECHNICAL")
    costs = world.exposure(technical, world.run(technical), scope="COSTS_ONLY")
    world.registry.record_exposure(costs)  # étude de spreads et de commissions : permise


def test_a_late_equivalence_hardens_the_control_and_undeclared_pairs_are_refused(world: Lab, db: Any) -> None:
    world.confirm()
    other = InstrumentRef(price_source="other-feed", symbol="GOLD.m")
    spec = world.experiment()
    run = world.run(spec)
    elsewhere = world.exposure(spec, run, role="EXPLORATION", datasets=(), instruments=(other,))
    with pytest.raises(ExposureRefusedError, match="équivalence non déclarée"):
        world.registry.record_exposure(elsewhere)
    assert "équivalence non déclarée" in refusal(
        db.as_role("tia_lab"), "data_exposures", elsewhere, extra_of(elsewhere)
    )
    world.registry.declare_equivalence(equivalence("other-feed", "GOLD.m", "metal:XAU/USD"))
    confirm = world.exposure(spec, run, datasets=(), instruments=(other,))
    with pytest.raises(ExposureRefusedError, match="SAME_MARKET"):
        world.registry.record_exposure(confirm)


def test_a_family_opened_together_shares_its_segment_and_no_one_else_does(world: Lab) -> None:
    batch = uuid4()
    members = [world.experiment(family="orb-2026-batch") for _ in range(2)]  # tous enregistrés avant la confirmation
    world.registry.record_session_exposures([world.exposure(spec, world.run(spec), batch_id=batch) for spec in members])
    with pytest.raises(ExposureRefusedError, match="SAME_DATA"):
        world.confirm()
    other = world.experiment()
    with pytest.raises(ExposureRefusedError, match="SAME_DATA"):
        world.registry.record_session_exposures([world.exposure(other, world.run(other), batch_id=uuid4())])


def test_a_derived_dataset_carries_its_ancestors_and_cannot_hide_them(world: Lab, db: Any) -> None:
    hourly = dataset(dataset_id="ext-h1-metals-fx", timeframe="H1")
    world.registry.add_dataset(hourly)
    world.registry.add_lineage(
        DatasetLineage(
            dataset_id=hourly.dataset_id,
            version="1.0.0",
            parent_id=world.data.dataset_id,
            parent_version="1.0.0",
            transformation="RESAMPLE",
        )
    )
    datasets, _ = world.registry.closure(["ext-h1-metals-fx@1.0.0"])
    assert datasets == ("ext-h1-metals-fx@1.0.0", "ext-m1-metals-fx@1.0.0")
    spec = world.experiment()
    hidden = world.exposure(spec, world.run(spec), role="EXPLORATION", datasets=("ext-h1-metals-fx@1.0.0",))
    assert "ancêtres" in refusal(db.as_role("tia_lab"), "data_exposures", hidden, extra_of(hidden))
    with pytest.raises(ValueError, match="cycle"):
        world.registry.add_lineage(
            DatasetLineage(
                dataset_id=world.data.dataset_id,
                version="1.0.0",
                parent_id=hourly.dataset_id,
                parent_version="1.0.0",
                transformation="OTHER",
            )
        )


def test_concurrent_confirmations_are_serialised_and_the_second_sees_the_first(world: Lab, db: Any) -> None:
    engine = db.as_role("tia_lab")
    first_spec, second_spec = world.experiment(), world.experiment()
    first = world.exposure(first_spec, world.run(first_spec))
    second = world.exposure(second_spec, world.run(second_spec))
    extra = extra_of(first)
    outcome: list[str] = []

    def contender() -> None:
        try:
            raw(engine, "data_exposures", second, extra)
            outcome.append("accepted")
        except DBAPIError as error:
            outcome.append(str(error.orig))

    with engine.connect() as holder:
        transaction = holder.begin()
        insert_row(holder, "data_exposures", first, extra)  # verrou consultatif tenu jusqu'à la validation
        thread = threading.Thread(target=contender)
        thread.start()
        thread.join(timeout=1.5)
        assert thread.is_alive(), "la seconde ouverture doit attendre la première"
        transaction.commit()
    thread.join(timeout=10)
    assert len(outcome) == 1 and "SAME_DATA" in outcome[0]


# --- parité entre le module Python et la base -------------------------------------------------------------------------

PARITY: dict[str, tuple[dict[str, Any], bool]] = {
    "same feed, overlapping": ({}, True),
    "same feed, adjacent": ({"start": SEGMENT[1], "end": SEGMENT[1] + timedelta(days=30)}, False),
    "technical over a confirmation": ({"claim_override": "TECHNICAL"}, True),
    "exploration after a confirmation": ({"role": "EXPLORATION"}, False),
    "simulated data": ({"simulated": True}, False),
}


@pytest.mark.parametrize("case", PARITY)
def test_python_and_database_reach_the_same_verdict(world: Lab, db: Any, case: str) -> None:
    changes, refused = PARITY[case]
    changes = dict(changes)
    prior = world.confirm()
    spec = world.experiment(claim=changes.pop("claim_override", "MARKET"))
    run = world.run(spec)
    if changes.pop("simulated", False):
        synthetic = simulated_dataset(dataset_id="sim-gbm-bars")
        world.registry.add_dataset(synthetic)
        spec = world.experiment(claim="SYNTHETIC", data_origins=("SIMULATED",), datasets=(ref_of(synthetic),))
        run = world.run(spec)
        datasets, instruments = world.registry.closure([f"{synthetic.dataset_id}@{synthetic.version}"])
        changes |= {"datasets": datasets, "instruments": instruments, "data_origins": ("SIMULATED",)}
    candidate = world.exposure(spec, run, **changes)
    index: EquivalenceIndex = world.registry.equivalences()
    python = bool(find_conflicts(candidate, [prior], index) or undeclared_instruments(candidate, index))
    try:
        raw(db.as_role("tia_lab"), "data_exposures", candidate, extra_of(candidate))
        database = False
    except DBAPIError:
        database = True
    assert python is database is refused


def test_a_replay_reads_only_what_the_original_run_exposed(world: Lab, db: Any) -> None:
    spec = world.experiment()
    run = world.run(spec)
    world.registry.record_exposure(world.exposure(spec, run, role="EXPLORATION"))
    seen = {**REPRO, "spec_sha256": spec.spec_sha256, "dataset_sha256s": (world.data.content_sha256,)}
    original = world.result(spec, run, reproducibility=seen)
    replayed = ExperimentResult.model_validate({**original.model_dump(), "result_id": uuid4()})
    check = replay_check(original, replayed, check_id=uuid4(), checked_at=T0 + timedelta(days=1))
    world.registry.record_replay(check)
    foreign = check.model_copy(
        update={"check_id": uuid4(), "replay": check.replay.model_copy(update={"dataset_sha256s": ("d" * 64,)})}
    )
    assert "non exposés" in refusal(db.as_role("tia_lab"), "replay_checks", foreign)
    other_seed = check.model_copy(update={"check_id": uuid4(), "replay": check.replay.model_copy(update={"seed": 1})})
    assert "graine" in refusal(db.as_role("tia_lab"), "replay_checks", other_seed)
    untouched = world.experiment()
    abandoned = world.result(untouched, None, **ABANDON)
    orphan = check.model_copy(update={"check_id": uuid4(), "result_id": abandoned.result_id})
    assert "résultat exécuté" in refusal(db.as_role("tia_lab"), "replay_checks", orphan)


def test_the_framing_declarations_apply_once_and_block_a_confirmation_from_another_broker(world: Lab) -> None:
    """Le fichier du cadrage (source FTMO abandonnée) passe par la CLI sous tia_lab ; relancer ne déclare rien ; une
    confirmation sur l'or d'un autre flux, dans la période déjà vue, est refusée (même sous-jacent déclaré)."""
    repository = Path(__file__).resolve().parents[2]
    data = read_declarations(repository / "research/declarations/cadrage-ftmo.yaml", repository)
    registry = world.registry
    plan = plan_declarations(data, registry.equivalences(), registry.exposures(), T0)
    apply_plan(registry, plan)
    again = plan_declarations(data, registry.equivalences(), registry.exposures(), T0 + timedelta(days=1))
    assert again.equivalences == () and again.exposures == () and len(again.skipped) == 5
    with pytest.raises(ExposureRefusedError) as refused:
        world.confirm()
    assert {c.rule for c in refused.value.conflicts} == {"SAME_MARKET"}
    assert {c.other_exposure_id for c in refused.value.conflicts} == {plan.exposures[0].exposure_id}


# --- ajout seul et intégrité du contenu -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE lab.data_exposures SET evidence = 'effacé'",
        "DELETE FROM lab.data_exposures",
        "UPDATE lab.results SET decision = 'SUPPORTED'",
        "DELETE FROM lab.instrument_equivalences",
        "UPDATE lab.data_exposures SET recorded_at = '2000-01-01T00:00:00Z'",  # la date d'enregistrement non plus
        "UPDATE lab.results SET recorded_at = clock_timestamp()",
    ],
)
def test_real_rows_cannot_be_changed_even_by_the_object_owner(world: Lab, db: Any, sql: str) -> None:
    spec = world.experiment()
    run = world.run(spec)
    world.registry.record_exposure(world.exposure(spec, run, role="EXPLORATION"))
    world.result(spec, run)
    with pytest.raises(DBAPIError, match="ajout seul"), db.engine.begin() as connection:
        connection.execute(text("SET ROLE tia_owner"))
        connection.execute(text(sql))


# --- date d'enregistrement posée par le serveur (lecture « connu à t », fenêtre des décisions, audit) ---------------

BACKDATED = datetime(2000, 1, 1, tzinfo=UTC)


def simulated_regime(at: datetime, **over: Any) -> RegimeState:
    return regime(
        as_of=at,
        available_at=at + timedelta(seconds=30),
        valid_until=at + timedelta(hours=4),
        model_trained_until=at - timedelta(days=30),
        input_origins=("SIMULATED",),
        data_origin="SIMULATED",
        **over,
    )


def stored_recorded_at(engine: Engine, table: str, column: str, key: Any) -> datetime:
    with engine.connect() as connection:
        value = connection.execute(
            text(f"SELECT recorded_at FROM lab.{table} WHERE {column} = :k"),  # noqa: S608 - noms fixes du test
            {"k": key},
        ).scalar_one()
    assert isinstance(value, datetime)
    return value


def test_the_server_sets_recorded_at_and_overwrites_a_client_value(world: Lab, db: Any) -> None:
    lab_engine = db.as_role("tia_lab")
    before = datetime.now(UTC) - timedelta(seconds=5)  # base locale : même horloge, à quelques secondes près
    state = simulated_regime(T0)
    raw(lab_engine, "regime_states", state, {"recorded_at": BACKDATED})
    assert stored_recorded_at(lab_engine, "regime_states", "state_id", state.state_id) >= before
    evidence = world.experiment()
    entry = knowledge(revision=1, created_at=T0, updated_at=T0, evidence_experiment_ids=(evidence.experiment_id,))
    with lab_engine.begin() as connection:
        insert_row(
            connection,
            "knowledge_revisions",
            entry,
            {"data_origin": "EXTERNAL_HISTORICAL", "recorded_at": BACKDATED},
        )
        connection.execute(
            text("INSERT INTO lab.knowledge_evidence (knowledge_id, revision, experiment_id) VALUES (:k, 1, :e)"),
            {"k": entry.knowledge_id, "e": evidence.experiment_id},
        )
    assert stored_recorded_at(lab_engine, "knowledge_revisions", "knowledge_id", entry.knowledge_id) >= before


def test_nothing_is_recorded_before_it_is_published(world: Lab, db: Any) -> None:
    """Un état de régime n'est pas enregistré avant sa publication, ni une connaissance avant sa date : ainsi
    ``recorded_at <= t`` implique la disponibilité (règle de lecture de LabReadPort, option C)."""
    lab_engine = db.as_role("tia_lab")
    future = datetime.now(UTC) + timedelta(hours=1)
    assert "check constraint" in refusal(lab_engine, "regime_states", simulated_regime(future))
    evidence = world.experiment()
    entry = knowledge(
        revision=1, created_at=future, updated_at=future, evidence_experiment_ids=(evidence.experiment_id,)
    )
    assert "check constraint" in refusal(
        lab_engine, "knowledge_revisions", entry, {"data_origin": "EXTERNAL_HISTORICAL"}
    )


def test_a_backdated_recorded_at_does_not_reopen_an_expired_decision_window(world: Lab, db: Any) -> None:
    """Le déclencheur a0_ s'exécute avant le contrôle de la fenêtre : une date d'enregistrement antidatée dans la
    fenêtre, insérée après sa fin, est remplacée par l'instant réel, et la décision est refusée."""
    candidate, spec_sha = candidate_strategy(world)
    now = datetime.now(UTC)
    late = change(
        from_status="LAB_CANDIDATE",
        to_status="DEMO_ADMITTED",
        decided_by="OWNER",
        decided_at=now - timedelta(hours=2),
        evidence_experiment_ids=candidate.evidence_experiment_ids,
    )
    window = {
        "issued_at": (now - timedelta(hours=3)).isoformat(),
        "valid_from": (now - timedelta(hours=3)).isoformat(),
        "valid_until": (now - timedelta(hours=1)).isoformat(),
    }
    extra = {
        "previous_change_id": candidate.change_id,
        "recorded_at": now - timedelta(hours=2),  # dans la fenêtre, mais antidatée
        **envelope(late, candidate.change_id, spec_sha, **window),
    }
    with pytest.raises(DBAPIError, match="fenêtre"), db.as_role("tia_ops").begin() as connection:
        insert_row(connection, "strategy_status_changes", late, extra)
        for experiment_id in late.evidence_experiment_ids:
            connection.execute(
                text("INSERT INTO lab.strategy_status_evidence VALUES (:c, :e)"),
                {"c": late.change_id, "e": experiment_id},
            )


def test_payload_digest_and_search_columns_must_match_the_content(world: Lab, db: Any) -> None:
    item = equivalence("x-feed", "XAUUSD", "metal:XAU/USD")
    with pytest.raises(DBAPIError, match="payload_sha256"), db.as_role("tia_lab").begin() as connection:
        insert_row(connection, "instrument_equivalences", item, {"payload_sha256": "0" * 64})
    with pytest.raises(DBAPIError, match="underlying"), db.as_role("tia_lab").begin() as connection:
        insert_row(connection, "instrument_equivalences", item, {"underlying": "metal:XAG/USD"})


def test_equivalence_revisions_follow_each_other_and_name_contradictions_need_a_reason(world: Lab, db: Any) -> None:
    engine = db.as_role("tia_lab")
    assert "révision 1 attendue" in refusal(
        engine, "instrument_equivalences", equivalence("y-feed", "XAUUSD", "metal:XAU/USD", 2)
    )
    contradicting = equivalence("y-feed", "XAUUSD.m", "metal:XAU/EUR")
    assert "name_match_override_reason" in refusal(engine, "instrument_equivalences", contradicting)
    raw(
        engine,
        "instrument_equivalences",
        equivalence("y-feed", "XAUUSD.m", "metal:XAU/EUR", name_match_override_reason="cotation en euros sur ce flux"),
    )


# --- statuts : propositions du laboratoire, décisions signées du propriétaire -----------------------------------------


def change(**over: Any) -> StrategyStatusChange:
    data: dict[str, Any] = {
        "change_id": uuid4(),
        "strategy_id": "xau-orb-london",
        "version": "1.1.0",
        "from_status": None,
        "to_status": "DRAFT",
        "decided_at": T0,
        "decided_by": "LAB_AGENT",
        "reason": "nouvelle version",
    }
    return StrategyStatusChange.model_validate({**data, **over})


def envelope(item: StrategyStatusChange, previous: UUID | None, spec_sha256: str, **over: Any) -> dict[str, Any]:
    """Enveloppe aux champs de ``StrategyStatusDecision``, falsifiable champ par champ (``over``) pour les variantes
    refusées ; signature factice : la base ne la vérifie pas (commande d'administration et lecteurs). Les cas
    acceptés passent par ``sealed`` (vrai contrat, vraie signature)."""
    now = datetime.now(UTC)
    decision = {
        "decision_id": str(uuid4()),
        "issued_at": (now - timedelta(hours=1)).isoformat(),
        "valid_from": (now - timedelta(hours=1)).isoformat(),
        "valid_until": (now + timedelta(hours=1)).isoformat(),
        "scope": "DEMO",
        "strategy_id": item.strategy_id,
        "version": item.version,
        "strategy_spec_sha256": spec_sha256,
        "previous_change_id": str(previous) if previous else None,
        "from_status": item.from_status,
        "to_status": item.to_status,
        "reason": item.reason,
        "evidence_experiment_ids": [str(e) for e in item.evidence_experiment_ids],
        "certificate_ref": item.certificate_ref,
        **over,
    }
    body = {
        "envelope_version": 1,
        "doc_type": "StrategyStatusDecision",
        "doc_version": 1,
        "algorithm": "ed25519",
        "key_id": "owner-2026",
        "signed_at": now.isoformat(),
        "payload": decision,
        "signature": "A" * 86,
    }
    text_ = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return {
        "owner_decision_id": decision["decision_id"],
        "owner_envelope": text_,
        "owner_envelope_sha256": hashlib.sha256(text_.encode()).hexdigest(),
    }


OWNER_KEY = Ed25519PrivateKey.generate()  # clé de test, créée à chaque session ; jamais une clé du propriétaire


def sealed(item: StrategyStatusChange, previous: UUID, spec_sha256: str) -> dict[str, Any]:
    """Vraie décision ``StrategyStatusDecision`` (contrat fusionné, ADR 0036), scellée comme le fait la CLI du
    propriétaire : la base accepte le document réel, pas seulement une imitation de ses champs."""
    now = datetime.now(UTC)
    decision = StrategyStatusDecision(
        decision_id=uuid4(),
        issued_at=now - timedelta(hours=1),
        valid_from=now - timedelta(hours=1),
        valid_until=now + timedelta(hours=1),
        strategy_id=item.strategy_id,
        version=item.version,
        strategy_spec_sha256=spec_sha256,
        previous_change_id=previous,
        from_status=item.from_status,
        to_status=item.to_status,
        reason=item.reason,
        evidence_experiment_ids=item.evidence_experiment_ids,
        certificate_ref=item.certificate_ref,
    )
    text_ = seal(decision, OWNER_KEY, "owner-2026", now).model_dump_json()
    return {
        "owner_decision_id": str(decision.decision_id),
        "owner_envelope": text_,
        "owner_envelope_sha256": hashlib.sha256(text_.encode()).hexdigest(),
    }


def test_status_governance_in_the_database(world: Lab, db: Any) -> None:
    lab_engine, ops = db.as_role("tia_lab"), db.as_role("tia_ops")
    strategy = StrategySpec.model_validate(strategy_data())
    world.registry.add_strategy(strategy)
    spec_sha = unsigned_sha256(strategy)  # empreinte au registre (ADR 0036)
    evidence = sound_experiment(world)
    born = change()
    world.registry.propose_status(born, None)
    candidate = change(
        from_status="DRAFT", to_status="LAB_CANDIDATE", evidence_experiment_ids=(evidence.experiment_id,)
    )
    with pytest.raises(RegistryRefusedError, match="tête du journal"):
        world.registry.propose_status(candidate, None)
    world.registry.propose_status(candidate, born.change_id)
    admitted = change(
        from_status="LAB_CANDIDATE",
        to_status="DEMO_ADMITTED",
        decided_by="OWNER",
        decided_at=datetime.now(UTC),
        evidence_experiment_ids=(evidence.experiment_id,),
    )

    def admit(engine: Engine, extra: dict[str, Any] | None) -> None:
        with engine.begin() as connection:
            insert_row(
                connection,
                "strategy_status_changes",
                admitted,
                {"previous_change_id": candidate.change_id, **(extra or {})},
            )
            connection.execute(
                text("INSERT INTO lab.strategy_status_evidence VALUES (:c, :e)"),
                {"c": admitted.change_id, "e": evidence.experiment_id},
            )

    owner = sealed(admitted, candidate.change_id, spec_sha)
    with pytest.raises(DBAPIError, match="row-level security"):
        admit(lab_engine, owner)  # le laboratoire n'écrit jamais une décision du propriétaire
    refused_variants = {
        "StrategyStatusDecision": None,  # aucune décision du propriétaire sans enveloppe
        "non concordante": envelope(admitted, born.change_id, spec_sha),  # décision prise sur une autre tête
        "spécification": envelope(admitted, candidate.change_id, "f" * 64),  # autre version de la spécification
        "fenêtre": envelope(admitted, candidate.change_id, spec_sha, valid_until=T0.isoformat()),
    }
    for field, value in (("scope", "REAL"), ("reason", "autre motif"), ("evidence_experiment_ids", [])):
        refused_variants[f"non concordante ({field})"] = envelope(
            admitted, candidate.change_id, spec_sha, **{field: value}
        )
    for expected, extra in refused_variants.items():
        with pytest.raises(DBAPIError, match=expected.split(" (")[0]):
            admit(ops, extra)
    admit(ops, owner)
    assert world.registry.status_head("xau-orb-london", "1.1.0") == admitted.change_id
    with ops.connect() as connection:  # un lecteur revérifie la signature et l'empreinte, sans croire la base
        stored = connection.execute(
            text("SELECT owner_envelope FROM lab.strategy_status_changes WHERE change_id = :c"),
            {"c": admitted.change_id},
        ).scalar_one()
    verified = open_envelope(
        SignedEnvelope.model_validate_json(stored), StrategyStatusDecision, {"owner-2026": OWNER_KEY.public_key()}
    )
    assert verified.document.strategy_spec_sha256 == spec_sha and verified.document.scope == "DEMO"
    suspended = change(
        from_status="DEMO_ADMITTED", to_status="SUSPENDED", decided_by="OWNER", decided_at=datetime.now(UTC)
    )
    replayed = envelope(suspended, admitted.change_id, spec_sha, decision_id=owner["owner_decision_id"])
    with pytest.raises(DBAPIError, match="duplicate key"):  # une décision ne se consomme qu'une fois
        raw(ops, "strategy_status_changes", suspended, {"previous_change_id": admitted.change_id, **replayed})
    raw(
        ops,
        "strategy_status_changes",
        suspended,
        {"previous_change_id": admitted.change_id, **sealed(suspended, admitted.change_id, spec_sha)},
    )
    retire = StrategyStatusChange.model_construct(  # refusé par le contrat ; ici la base seule décide
        **{**change().model_dump(), "from_status": ValidationStatus.SUSPENDED, "to_status": ValidationStatus.RETIRED}
    )
    with pytest.raises(DBAPIError, match="sortie du laboratoire"):
        raw(lab_engine, "strategy_status_changes", retire, {"previous_change_id": suspended.change_id})


OWNER_KEYS = {"owner-2026": OWNER_KEY.public_key()}
OTHER_KEY = Ed25519PrivateKey.generate()  # clé inconnue des lecteurs


def candidate_strategy(world: Lab) -> tuple[StrategyStatusChange, str]:
    """Une version au statut LAB_CANDIDATE, prête pour une décision du propriétaire."""
    strategy = StrategySpec.model_validate(strategy_data())
    world.registry.add_strategy(strategy)
    evidence = sound_experiment(world)
    born = change()
    world.registry.propose_status(born, None)
    candidate = change(
        from_status="DRAFT", to_status="LAB_CANDIDATE", evidence_experiment_ids=(evidence.experiment_id,)
    )
    world.registry.propose_status(candidate, born.change_id)
    return candidate, unsigned_sha256(strategy)


def admission(candidate: StrategyStatusChange, spec_sha256: str) -> StrategyStatusDecision:
    now = datetime.now(UTC)
    return StrategyStatusDecision(
        decision_id=uuid4(),
        issued_at=now - timedelta(hours=1),
        valid_from=now - timedelta(hours=1),
        valid_until=now + timedelta(hours=1),
        strategy_id=candidate.strategy_id,
        version=candidate.version,
        strategy_spec_sha256=spec_sha256,
        previous_change_id=candidate.change_id,
        from_status=ValidationStatus.LAB_CANDIDATE,
        to_status=ValidationStatus.DEMO_ADMITTED,
        reason="admission en démo",
        evidence_experiment_ids=candidate.evidence_experiment_ids,
    )


def test_a_valid_owner_decision_round_trips_through_the_verified_paths(world: Lab, db: Any) -> None:
    candidate, spec_sha = candidate_strategy(world)
    ops = PgLabRegistry(db.as_role("tia_ops"))
    decision = admission(candidate, spec_sha)
    envelope_ = seal(decision, OWNER_KEY, "owner-2026", datetime.now(UTC))
    assert world.registry.verified_status(candidate.strategy_id, candidate.version, OWNER_KEYS).status == (
        ValidationStatus.LAB_CANDIDATE
    )
    signed_sha = ops.record_owner_status(envelope_, OWNER_KEYS, datetime.now(UTC))
    assert signed_sha == open_envelope(envelope_, StrategyStatusDecision, OWNER_KEYS).envelope_sha256
    status = world.registry.verified_status(candidate.strategy_id, candidate.version, OWNER_KEYS)
    assert status.status == ValidationStatus.DEMO_ADMITTED and not status.critical
    with pytest.raises(OwnerDecisionRefusedError, match="journal a changé"):  # une décision ne sert qu'une fois
        ops.record_owner_status(envelope_, OWNER_KEYS, datetime.now(UTC))
    with pytest.raises(OwnerDecisionRefusedError, match="fenêtre"):
        ops.record_owner_status(
            seal(admission(candidate, spec_sha), OWNER_KEY, "owner-2026", datetime.now(UTC)),
            OWNER_KEYS,
            datetime.now(UTC) + timedelta(days=1),
        )


@pytest.mark.parametrize(
    ("label", "forge"),
    [
        (
            "signature invalide",
            lambda d, now: seal(d, OWNER_KEY, "owner-2026", now).model_copy(
                update={"signature": seal(d, OTHER_KEY, "owner-2026", now).signature}
            ),
        ),
        ("clé inconnue", lambda d, now: seal(d, OTHER_KEY, "owner-2027", now)),
    ],
)
def test_the_database_checks_structure_only_so_signatures_are_verified_on_write_and_read(
    world: Lab, db: Any, label: str, forge: Any
) -> None:
    """La base accepte une enveloppe bien formée à la signature fausse : c'est sa limite, connue. L'écriture vérifiée
    la refuse ; la lecture vérifiée l'ignore et la signale. Une clé de la porte, même connue, ne signe aucun statut."""
    candidate, spec_sha = candidate_strategy(world)
    readers_keys = {**OWNER_KEYS, "gate-2026": OTHER_KEY.public_key()}  # même offerte, la clé gate-* est écartée
    decision = admission(candidate, spec_sha)
    forged = forge(decision, datetime.now(UTC))
    ops_engine = db.as_role("tia_ops")
    with pytest.raises(OwnerDecisionRefusedError):
        PgLabRegistry(ops_engine).record_owner_status(forged, readers_keys, datetime.now(UTC))
    assert world.registry.status_head(candidate.strategy_id, candidate.version) == candidate.change_id
    written = decision.as_status_change(change_id=uuid4(), decided_at=datetime.now(UTC))
    text_ = forged.model_dump_json()
    with ops_engine.begin() as connection:  # écriture directe : la base, structurelle, l'accepte
        insert_row(
            connection,
            "strategy_status_changes",
            written,
            {
                "previous_change_id": candidate.change_id,
                "owner_decision_id": decision.decision_id,
                "owner_envelope": text_,
                "owner_envelope_sha256": hashlib.sha256(text_.encode()).hexdigest(),
            },
        )
        for experiment_id in written.evidence_experiment_ids:
            connection.execute(
                text("INSERT INTO lab.strategy_status_evidence VALUES (:c, :e)"),
                {"c": written.change_id, "e": experiment_id},
            )
    assert world.registry.status_head(candidate.strategy_id, candidate.version) == written.change_id
    status = world.registry.verified_status(candidate.strategy_id, candidate.version, readers_keys)
    assert status.status == ValidationStatus.LAB_CANDIDATE and status.change_id == candidate.change_id, label
    assert status.critical and [a.change_id for a in status.anomalies] == [written.change_id]


def test_a_gate_key_never_signs_a_status_even_when_offered(world: Lab, db: Any) -> None:
    """Refus à trois niveaux : le contrat ``SignedEnvelope``, l'écriture vérifiée (clés ``owner-*`` seulement, même
    si l'appelant passe une clé ``gate-*``), et la base (``key_id`` en ``owner-%``)."""
    candidate, spec_sha = candidate_strategy(world)
    decision = admission(candidate, spec_sha)
    now = datetime.now(UTC)
    with pytest.raises(ValidationError, match="owner"):
        seal(decision, OTHER_KEY, "gate-2026", now)
    genuine = seal(decision, OWNER_KEY, "owner-2026", now)
    gate_fields = {**genuine.model_dump(), "key_id": "gate-2026", "signature": genuine.signature}
    gate = SignedEnvelope.model_construct(**gate_fields)  # contourne le contrat, comme un appelant fautif
    with pytest.raises(OwnerDecisionRefusedError, match="clé"):
        PgLabRegistry(db.as_role("tia_ops")).record_owner_status(
            gate, {**OWNER_KEYS, "gate-2026": OWNER_KEY.public_key()}, now
        )
    text_ = json.dumps({**genuine.model_dump(mode="json"), "key_id": "gate-2026"})
    owner = {
        "previous_change_id": candidate.change_id,
        "owner_decision_id": decision.decision_id,
        "owner_envelope": text_,
        "owner_envelope_sha256": hashlib.sha256(text_.encode()).hexdigest(),
    }
    written = decision.as_status_change(change_id=uuid4(), decided_at=now)
    assert "non concordante" in refusal(db.as_role("tia_ops"), "strategy_status_changes", written, owner)


def test_market_evidence_cites_market_experiments_only(world: Lab) -> None:
    technical = world.experiment(claim="TECHNICAL")
    entry = knowledge(revision=1, created_at=T0, updated_at=T0, evidence_experiment_ids=(technical.experiment_id,))
    with pytest.raises(RegistryRefusedError, match="MARKET"):
        world.registry.add_knowledge(entry)


def test_the_ai_trader_reads_knowledge_and_regimes_only(world: Lab, db: Any) -> None:
    market = world.experiment()
    world.registry.add_knowledge(
        knowledge(revision=1, created_at=T0, updated_at=T0, evidence_experiment_ids=(market.experiment_id,))
    )
    agent = db.as_role("tia_agent")
    with agent.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM lab.knowledge_revisions")).scalar_one() == 1
    with pytest.raises(DBAPIError, match="permission denied"), agent.connect() as connection:
        connection.execute(text("SELECT count(*) FROM lab.experiments"))


# --- preuves d'une connaissance MARKET confirmée et d'un régime validé (coordination, 2026-12-07) ---------------------


JUSTIFIED: dict[str, Any] = {"execution_prudence": "VERIFIED", "execution_costs": "PARTIALLY_DECLARED"}


def concluded(world: Lab, decision: str, **metrics: Any) -> ExperimentSpec:
    """Résultat consigné ; par défaut de prudence justifiée (couple écrit explicitement, jalon 2.4)."""
    spec = world.experiment()
    run = world.run(spec)
    world.registry.record_exposure(world.exposure(spec, run, role="EXPLORATION"))
    # jour du serveur et qualité des données écrits explicitement
    measured = {"mean-r": 0.1, "server_day_measured": True, "data_quality_resolved": True}
    world.result(spec, run, decision=decision, metrics={**measured, **(metrics or JUSTIFIED)})
    return spec


def test_confirmed_market_knowledge_and_validated_regimes_need_a_supported_verified_result(world: Lab, db: Any) -> None:
    refuted = concluded(world, "NOT_SUPPORTED")
    supported = concluded(world, "SUPPORTED")
    # NOT_APPLICABLE sur des coûts déclarés : rien n'a été jugé, ce n'est jamais une preuve (jalon 2.4)
    unjudged = concluded(world, "SUPPORTED", execution_prudence="NOT_APPLICABLE", execution_costs="DECLARED")
    at = T0  # updated_at <= recorded_at (0002) : jamais dans le futur de la base

    def entry(*cited: ExperimentSpec) -> Any:
        ids = tuple(spec.experiment_id for spec in cited)
        return knowledge(status="SUPPORTED", revision=1, created_at=at, updated_at=at, evidence_experiment_ids=ids)

    with pytest.raises(LabRegistryError, match="aucun résultat non invalidé SUPPORTED"):
        world.registry.add_knowledge(entry(supported, refuted))
    with db.as_role("tia_lab").connect() as connection:  # refus en fin de transaction : rien n'est resté
        assert connection.execute(text("SELECT count(*) FROM lab.knowledge_revisions")).scalar_one() == 0
        assert connection.execute(text("SELECT count(*) FROM lab.knowledge_evidence")).scalar_one() == 0
    with pytest.raises(LabRegistryError, match="aucun résultat non invalidé SUPPORTED"):
        world.registry.add_knowledge(entry(supported, unjudged))
    world.registry.add_knowledge(entry(supported))

    with pytest.raises(LabRegistryError, match="aucun résultat non invalidé SUPPORTED"):
        world.registry.add_regime_state(regime(validation="VALIDATED", experiment_id=unjudged.experiment_id))
    with pytest.raises(LabRegistryError, match="aucun résultat non invalidé SUPPORTED"):
        world.registry.add_regime_state(regime(validation="VALIDATED", experiment_id=refuted.experiment_id))
    world.registry.add_regime_state(regime(validation="VALIDATED", experiment_id=supported.experiment_id))


def test_an_unverified_result_is_refused_as_a_market_conclusion_before_any_write(world: Lab) -> None:
    spec = world.experiment()
    run = world.run(spec)
    world.registry.record_exposure(world.exposure(spec, run, role="EXPLORATION"))
    unverified = {"metrics": {"execution_prudence": "UNVERIFIED"}}
    for decision in ("SUPPORTED", "NOT_SUPPORTED"):
        with pytest.raises(LabRegistryError, match="aucune conclusion MARKET"):
            world.result(spec, run, decision=decision, **unverified)
    world.result(spec, run, decision="INCONCLUSIVE", **unverified)
    assert [r.decision for r in world.registry.results(spec.experiment_id)] == ["INCONCLUSIVE"]


def test_the_database_refuses_an_unverified_market_conclusion_written_directly(world: Lab, db: Any) -> None:
    """Contrainte ``CHECK`` de la migration 0006 sur ``lab.results`` : insertion brute en ``tia_lab``, sans la règle
    Python (``conclusion_refusals``) ; un résultat de prudence non vérifiée reste consigné s'il ne conclut pas
    (``INCONCLUSIVE`` : les expériences inconclusives sont conservées)."""
    spec = world.experiment()
    run = world.run(spec)
    world.registry.record_exposure(world.exposure(spec, run, role="EXPLORATION"))
    base = result_data(
        experiment_id=spec.experiment_id,
        claim=spec.claim,
        completed_at=T0 + timedelta(hours=2),
        reproducibility={**REPRO, "spec_sha256": spec.spec_sha256},
    )
    assert spec.claim == "MARKET"
    lab_role = db.as_role("tia_lab")

    def item(decision: str, prudence: str) -> tuple[ExperimentResult, dict[str, Any]]:
        result = ExperimentResult.model_validate(
            {**base, "result_id": uuid4(), "decision": decision, "metrics": {"execution_prudence": prudence}}
        )
        return result, {"run_id": run.run_id, "data_origin": weakest_origin(result.data_origins).value}

    for decision in ("SUPPORTED", "NOT_SUPPORTED"):
        result, extra = item(decision, "UNVERIFIED")
        assert "market_conclusion_needs_verified_prudence" in refusal(lab_role, "results", result, extra)
    result, extra = item("INCONCLUSIVE", "UNVERIFIED")
    raw(lab_role, "results", result, extra)
