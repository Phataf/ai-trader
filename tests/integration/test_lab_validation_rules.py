"""Règles de la migration 0010 (jalon 2.4, incrément 7), sur des bases jetables : preuves debout et prudence écrite
(parité avec ``conclusions.evidence_refusals`` cas par cas), interaction avec la marque de visibilité de la 0006,
preuve ajoutée après coup, familles fermées sous verrou (deux sessions, deux ordres), fenêtre d'horodatage de
l'enregistrement, base ``OPERATIONAL``."""

from __future__ import annotations

import importlib
import threading
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from tests.contract.test_lab_contracts import knowledge, regime
from tests.integration.test_lab_registry_rules import T0, Lab, extra_of
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.lab import ExperimentSpec, KnowledgeEntry, weakest_origin
from traderia.core.provenance import EnvironmentKind
from traderia.lab.registry import PgLabRegistry, RegistryRefusedError, evidence_refusals, spec_digest
from traderia.lab.registry.store import insert_row
from traderia.storage.db import migrate
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration

PAST = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)
LAB_HELPER_GRANTS: dict[str, tuple[str, ...]] = importlib.import_module(
    "traderia.storage.db.migrations.versions.0010_lab_validation_rules"
).LAB_HELPER_GRANTS
CONFIRMATION_PERIOD = (datetime(2025, 6, 1, tzinfo=UTC), datetime(2025, 9, 1, tzinfo=UTC))


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as child:
        yield child


@pytest.fixture
def world(db: PgTestDatabase) -> Lab:
    return Lab(PgLabRegistry(db.as_role("tia_lab")))


MISSING = "<absente>"
"""Sentinelle : la clé n'est pas écrite (``None`` l'écrit nulle)."""


def verified(prudence: Any, costs: Any = "PARTIALLY_DECLARED") -> dict[str, Any]:
    metrics: dict[str, Any] = {"mean-r": 0.1, "server_day_measured": True, "data_quality_resolved": True}
    if prudence != MISSING:
        metrics["execution_prudence"] = prudence
    if costs != MISSING:
        metrics["execution_costs"] = costs
    return {"metrics": metrics}


def concluded(
    world: Lab, decision: str = "SUPPORTED", prudence: Any = "VERIFIED", costs: Any = "PARTIALLY_DECLARED"
) -> tuple[ExperimentSpec, Any]:
    spec = world.experiment()
    run = world.run(spec)
    world.registry.record_exposure(world.exposure(spec, run, role="EXPLORATION"))
    return spec, world.result(spec, run, decision=decision, **verified(prudence, costs))


def db_standing(engine: Engine, experiment_id: UUID) -> bool:
    with engine.connect() as connection:
        return bool(connection.execute(text("SELECT lab.has_standing_support(:e)"), {"e": experiment_id}).scalar_one())


def python_standing(world: Lab, experiment_id: UUID) -> bool:
    return evidence_refusals([experiment_id], world.registry.results(experiment_id)) == []


# --- preuves : parité cas par cas -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("prudence", "costs", "expected"),
    [
        ("VERIFIED", "PARTIALLY_DECLARED", True),
        ("NOT_APPLICABLE", "MEASURED", True),
        ("NOT_APPLICABLE", "DECLARED", False),  # données simulées : rien n'a été jugé
        ("NOT_APPLICABLE", MISSING, False),
        ("VERIFIED", "MEASURED", False),  # incohérent : rien de déclaré à juger
        ("VERIFIED", "DECLARED", False),
        ("VERIFIED", None, False),
        (MISSING, MISSING, False),
        (MISSING, "MEASURED", False),
        (None, "MEASURED", False),
        ("verified", "PARTIALLY_DECLARED", False),
    ],
)
def test_written_prudence_parity(world: Lab, db: PgTestDatabase, prudence: Any, costs: Any, expected: bool) -> None:
    spec, _ = concluded(world, prudence=prudence, costs=costs)
    engine = db.as_role("tia_lab")
    assert python_standing(world, spec.experiment_id) is expected
    assert db_standing(engine, spec.experiment_id) is expected


def test_supersede_parity(world: Lab, db: PgTestDatabase) -> None:
    engine = db.as_role("tia_lab")
    spec, first = concluded(world)
    assert python_standing(world, spec.experiment_id) and db_standing(engine, spec.experiment_id)
    world.result(
        spec,
        None,
        status="INVALIDATED",
        decision="INCONCLUSIVE",
        supersedes_result_id=first.result_id,
        completed_at=T0 + timedelta(hours=3),
    )
    assert not python_standing(world, spec.experiment_id)
    assert not db_standing(engine, spec.experiment_id)  # le seul SUPPORTED est invalidé
    rerun = world.run(spec, T0 + timedelta(hours=4))
    world.result(spec, rerun, decision="SUPPORTED", completed_at=T0 + timedelta(hours=5), **verified("VERIFIED"))
    assert python_standing(world, spec.experiment_id) and db_standing(engine, spec.experiment_id)
    refuted, _ = concluded(world, decision="NOT_SUPPORTED")
    assert not python_standing(world, refuted.experiment_id)
    assert not db_standing(engine, refuted.experiment_id)
    never = world.experiment()
    assert not python_standing(world, never.experiment_id) and not db_standing(engine, never.experiment_id)


def grantees(engine: Engine, signature: str) -> set[str]:
    """Rôles qui ont ``EXECUTE`` sur la fonction d'après ses droits écrits (``PUBLIC`` s'y lit « - »)."""
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT a.grantee::regrole::text FROM pg_proc AS p, aclexplode(p.proacl) AS a "
                "WHERE p.oid = to_regprocedure(:s) AND a.privilege_type = 'EXECUTE'"
            ),
            {"s": signature},
        ).scalars()
        return set(rows)


def test_lab_functions_are_executable_by_their_owner_and_writers_only(db: PgTestDatabase) -> None:
    """Égalité exacte : un droit accordé en trop échoue, un autre rôle du serveur n'y change rien."""
    expected = {"lab.has_standing_support(uuid)": ("tia_lab",), **LAB_HELPER_GRANTS}
    for signature, writers in expected.items():
        assert grantees(db.engine, signature) == {r.OWNER_ROLE, *writers}, signature


# --- preuves écrites sans Python, visibilité de la 0006 -------------------------------------------------------------


def write_knowledge(connection: Connection, entry: KnowledgeEntry) -> None:
    """Comme ``PgLabRegistry.add_knowledge``, sans ``knowledge_refusals`` : la base seule décide."""
    insert_row(connection, "knowledge_revisions", entry, {"data_origin": "EXTERNAL_HISTORICAL"})
    for experiment_id in entry.evidence_experiment_ids:
        connection.execute(
            text("INSERT INTO lab.knowledge_evidence (knowledge_id, revision, experiment_id) VALUES (:k, :r, :e)"),
            {"k": entry.knowledge_id, "r": entry.revision, "e": experiment_id},
        )


def market_entry(*cited: UUID) -> KnowledgeEntry:
    return knowledge(status="SUPPORTED", revision=1, created_at=PAST, updated_at=PAST, evidence_experiment_ids=cited)


def counts(engine: Engine, entry: KnowledgeEntry) -> tuple[int, int, int]:
    with engine.connect() as connection:
        return tuple(
            connection.execute(
                text(f"SELECT count(*) FROM lab.{table} WHERE knowledge_id = :k"),  # noqa: S608 (tables fixes)
                {"k": entry.knowledge_id},
            ).scalar_one()
            for table in ("knowledge_revisions", "knowledge_evidence", "knowledge_visibility")
        )


def test_the_database_refuses_market_knowledge_without_standing_evidence_and_marks_the_rest(
    world: Lab, db: PgTestDatabase
) -> None:
    engine = db.as_role("tia_lab")
    supported, _ = concluded(world)
    missing, _ = concluded(world, prudence=MISSING)
    refused = market_entry(supported.experiment_id, missing.experiment_id)
    with pytest.raises(DBAPIError, match="sans résultat non invalidé SUPPORTED"), engine.begin() as connection:
        write_knowledge(connection, refused)
    assert counts(engine, refused) == (0, 0, 0)  # rien n'est resté, aucune marque de visibilité
    accepted = market_entry(supported.experiment_id)
    with engine.begin() as connection:
        write_knowledge(connection, accepted)
    assert counts(engine, accepted) == (1, 1, 1)  # acceptée et marquée visible (0006)


def test_the_database_refuses_unjudged_simulated_style_evidence(world: Lab, db: PgTestDatabase) -> None:
    """``NOT_APPLICABLE`` sur des coûts déclarés : rien n'a été jugé, jamais une preuve ; écrit sans Python."""
    engine = db.as_role("tia_lab")
    unjudged, _ = concluded(world, prudence="NOT_APPLICABLE", costs="DECLARED")
    refused = market_entry(unjudged.experiment_id)
    with pytest.raises(DBAPIError, match="sans résultat non invalidé SUPPORTED"), engine.begin() as connection:
        write_knowledge(connection, refused)
    assert counts(engine, refused) == (0, 0, 0)
    measured, _ = concluded(world, prudence="NOT_APPLICABLE", costs="MEASURED")
    accepted = market_entry(measured.experiment_id)
    with engine.begin() as connection:
        write_knowledge(connection, accepted)
    assert counts(engine, accepted) == (1, 1, 1)


def test_the_database_refuses_a_validated_regime_without_standing_evidence(world: Lab, db: PgTestDatabase) -> None:
    engine = db.as_role("tia_lab")
    missing, _ = concluded(world, prudence=None)
    with pytest.raises(DBAPIError, match="sans résultat non invalidé SUPPORTED"), engine.begin() as connection:
        insert_row(connection, "regime_states", regime(validation="VALIDATED", experiment_id=missing.experiment_id))
    supported, _ = concluded(world)
    with engine.begin() as connection:
        insert_row(connection, "regime_states", regime(validation="VALIDATED", experiment_id=supported.experiment_id))


def test_evidence_cannot_be_added_to_a_recorded_revision(world: Lab, db: PgTestDatabase) -> None:
    engine = db.as_role("tia_lab")
    supported, _ = concluded(world)
    other, _ = concluded(world)
    entry = market_entry(supported.experiment_id)
    with engine.begin() as connection:
        write_knowledge(connection, entry)
    insert = "INSERT INTO lab.knowledge_evidence (knowledge_id, revision, experiment_id) VALUES (:k, 1, :e)"
    with pytest.raises(DBAPIError, match="non citée par le contenu"), engine.begin() as connection:
        connection.execute(text(insert), {"k": entry.knowledge_id, "e": other.experiment_id})
    with pytest.raises(DBAPIError, match=r"duplicate key|clé dupliquée"), engine.begin() as connection:
        connection.execute(text(insert), {"k": entry.knowledge_id, "e": supported.experiment_id})


# --- familles fermées : deux sessions -------------------------------------------------------------------------------


def in_thread(action: Callable[[], object]) -> tuple[threading.Thread, list[BaseException]]:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            action()
        except BaseException as error:  # rapporté au test
            errors.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, errors


def confirmation(world: Lab, spec: ExperimentSpec) -> Any:
    run = world.run(spec, spec.registered_at + timedelta(minutes=1))
    return world.exposure(
        spec,
        run,
        role="CONFIRMATION",
        exposed_at=run.started_at + timedelta(minutes=1),
        start=CONFIRMATION_PERIOD[0],
        end=CONFIRMATION_PERIOD[1],
    )


def test_a_registration_waiting_behind_a_confirmation_sees_it_and_is_refused(world: Lab, db: PgTestDatabase) -> None:
    engine = db.as_role("tia_lab")
    first = world.experiment(family="race-a")
    exposure = confirmation(world, first)
    late = ExperimentSpec.model_validate(
        {**first.model_dump(), "experiment_id": uuid4(), "registered_at": datetime.now(UTC), "spec_sha256": None}
    )
    with engine.begin() as connection:
        insert_row(connection, "data_exposures", exposure, extra_of(exposure))  # verrou de famille tenu
        thread, errors = in_thread(lambda: world.registry.register_experiment(late))
        thread.join(timeout=2)
        assert thread.is_alive()  # en attente du verrou de famille
    thread.join(timeout=30)
    assert not thread.is_alive()
    assert len(errors) == 1 and "fermée" in str(errors[0])


def register_in(connection: Connection, spec: ExperimentSpec) -> ExperimentSpec:
    """Comme ``PgLabRegistry.register_experiment``, dans une transaction tenue par le test."""
    spec = spec.model_copy(update={"spec_sha256": spec_digest(spec)})
    insert_row(connection, "experiments", spec, {"data_origin": weakest_origin(spec.data_origins).value})
    for ref in spec.datasets:
        connection.execute(
            text(
                "INSERT INTO lab.experiment_datasets (experiment_id, dataset_id, version, content_sha256) "
                "VALUES (:e, :d, :v, :h)"
            ),
            {"e": spec.experiment_id, "d": ref.dataset_id, "v": ref.version, "h": ref.content_sha256},
        )
    return spec


def test_a_confirmation_waiting_behind_a_registration_lets_it_stand(world: Lab, db: PgTestDatabase) -> None:
    engine = db.as_role("tia_lab")
    first = world.experiment(family="race-b")
    exposure = confirmation(world, first)
    sibling = ExperimentSpec.model_validate(
        {**first.model_dump(), "experiment_id": uuid4(), "registered_at": datetime.now(UTC), "spec_sha256": None}
    )
    with engine.begin() as connection:
        register_in(connection, sibling)  # verrou de famille tenu, expérience pas encore visible
        thread, errors = in_thread(lambda: world.registry.record_exposure(exposure))
        thread.join(timeout=2)
        assert thread.is_alive()
    thread.join(timeout=30)
    assert errors == []
    assert world.registry.family_closed("race-b")
    assert {s.experiment_id for s in world.registry.family_experiments("race-b")} == {
        first.experiment_id,
        sibling.experiment_id,
    }


# --- horodatage de l'enregistrement -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("offset", "accepted"),
    [
        (timedelta(minutes=-6), False),
        (timedelta(minutes=-4), True),
        (timedelta(seconds=30), True),
        (timedelta(minutes=2), False),
    ],
)
def test_registration_must_be_stamped_near_the_server_clock(world: Lab, offset: timedelta, accepted: bool) -> None:
    def register() -> ExperimentSpec:
        return world.experiment(registered_at=datetime.now(UTC) + offset)

    if accepted:
        register()
    else:
        with pytest.raises(RegistryRefusedError, match="registered_at_near_recorded_at"):
            register()


def test_the_rules_hold_on_an_operational_database(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as operational:
        engine = operational.as_role("tia_lab")
        world = Lab(PgLabRegistry(engine))
        assert not db_standing(engine, uuid4())
        with pytest.raises(RegistryRefusedError, match="registered_at_near_recorded_at"):
            world.experiment(registered_at=datetime.now(UTC) - timedelta(hours=1))


# --- montée et descente à cibles explicites (COORDINATION, règle 6), droits des fonctions -----------------------------

OBJECTS_0010 = """SELECT
    (SELECT count(*) FROM pg_proc WHERE pronamespace = 'lab'::regnamespace
        AND proname IN ('has_standing_support', 'check_cited_evidence', 'lock_family')),
    (SELECT count(*) FROM pg_trigger WHERE tgname IN ('y_cited_evidence', 'a_family')),
    (SELECT count(*) FROM pg_constraint WHERE conname = 'registered_at_near_recorded_at')"""

PUBLIC_FUNCTIONS = """SELECT p.oid::regprocedure::text FROM pg_proc AS p
    WHERE p.pronamespace IN ('lab'::regnamespace, 'tia'::regnamespace)
      AND p.prorettype <> 'trigger'::regtype
      AND has_function_privilege('public', p.oid, 'EXECUTE')
    ORDER BY 1"""


def objects_0010(engine: Engine) -> tuple[int, int, int]:
    with engine.connect() as connection:
        row = connection.execute(text(OBJECTS_0010)).one()
    return (row[0], row[1], row[2])


def public_functions(engine: Engine) -> list[str]:
    with engine.connect() as connection:
        return list(connection.execute(text(PUBLIC_FUNCTIONS)).scalars())


def test_0010_goes_up_down_and_up_with_explicit_targets(pg_db: PgTestDatabase) -> None:
    helpers = sorted(signature.removeprefix("lab.") for signature in LAB_HELPER_GRANTS)
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0009", environment_kind=EnvironmentKind.SIMULATION)
        assert objects_0010(engine) == (0, 0, 0)
        before = public_functions(engine)
        migrate.upgrade(engine, "0010")
        assert migrate.current_revision(engine) == "0010"
        assert objects_0010(engine) == (3, 4, 1)  # y_cited_evidence x2, a_family x2
        assert public_functions(engine) == []
        migrate.downgrade(engine, "0009")
        assert migrate.current_revision(engine) == "0009"
        assert objects_0010(engine) == (0, 0, 0)
        assert public_functions(engine) == before  # droit par défaut de PUBLIC rendu, comme à la 0002
        assert {name.split("(")[0] for name in helpers} <= {f.removeprefix("lab.").split("(")[0] for f in before}
        migrate.upgrade(engine, "0010")
        assert objects_0010(engine) == (3, 4, 1)


def test_0010_refuses_to_rise_over_a_far_registration(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0009", environment_kind=EnvironmentKind.SIMULATION)
        world = Lab(PgLabRegistry(engine))
        world.experiment(registered_at=datetime.now(UTC) - timedelta(days=1))  # admis à la 0009
        with pytest.raises(DBAPIError, match="migration 0010"):
            migrate.upgrade(engine, "0010")
        assert migrate.current_revision(engine) == "0009"


def test_no_lab_or_tia_function_is_executable_by_public(db: PgTestDatabase) -> None:
    assert public_functions(db.engine) == []
