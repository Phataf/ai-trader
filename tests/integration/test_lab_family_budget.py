"""Garde atomique du budget de variantes (jalon 2.5, ``docs/lab/budget-variantes-garde.md``), sur des bases jetables :
une famille ne valide jamais une 25e variante, quels que soient le chemin d'écriture et la concurrence.

Les lignes sont écrites en SQL sous ``tia_lab``, sans la bibliothèque ni le registre : la base seule décide. Chaque test
a sa propre famille ; ils partagent donc une base.
"""

from __future__ import annotations

import hashlib
import importlib
import json
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from functools import cache
from types import ModuleType
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from tests.contract.test_lab_contracts import COMPONENTS, spec_data, strategy_data
from tests.integration.test_lab_registry_rules import Lab
from tests.integration.test_lab_validation_rules import grantees, in_thread
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.lab import ExperimentSpec, StrategySpec
from traderia.core.ports import SystemClock
from traderia.core.provenance import EnvironmentKind
from traderia.lab.library import LibraryRefusedError, StrategyLibrary, load_variant_budgets
from traderia.lab.registry import PgLabRegistry
from traderia.lab.registry.store import payload_of
from traderia.storage.db import migrate
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration

LIMIT = 24
CHECK_VIOLATION = "23514"
Row = dict[str, Any]
COLUMNS = {
    "strategies": (
        "strategy_id, version, family, approach, horizon, created_at, created_by, code_ref, payload, payload_sha256"
    ),
    "experiments": (
        "experiment_id, registered_at, registered_by, kind, purpose, claim, family, strategy_id, strategy_version, "
        "data_origins, data_origin, payload, payload_sha256"
    ),
}


def migration() -> ModuleType:
    """Numéro et parent ne sont écrits que dans la migration ; ce nom de fichier change avec eux."""
    return importlib.import_module("traderia.storage.db.migrations.versions.0013_lab_family_budget")


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as child:
        yield child


@pytest.fixture(scope="module")
def lab(db: PgTestDatabase) -> Engine:
    return db.as_role("tia_lab")


# --- lignes brutes --------------------------------------------------------------------------------------------------


@cache
def _document(table: str) -> str:
    item = (
        StrategySpec.model_validate(strategy_data(parent_version=None))
        if table == "strategies"
        else ExperimentSpec.model_validate(spec_data())
    )
    return json.dumps(payload_of(item)[2])


def _sealed(document: Row, **extra: Any) -> Row:
    payload = json.dumps(document, ensure_ascii=False)
    return {**document, **extra, "payload": payload, "payload_sha256": hashlib.sha256(payload.encode()).hexdigest()}


def strategy_row(family: str, strategy_id: str, version: str) -> Row:
    document = json.loads(_document("strategies"))
    return _sealed({**document, "family": family, "strategy_id": strategy_id, "version": version})


def experiment_row(family: str, strategy_id: str | None, version: str | None, kind: str = "STRATEGY_BACKTEST") -> Row:
    document = json.loads(_document("experiments"))
    changes: Row = {
        "experiment_id": str(uuid4()),
        "registered_at": datetime.now(UTC).isoformat(),
        "family": family,
        "kind": kind,
        "strategy_id": strategy_id,
        "strategy_version": version,
        "datasets": [],  # aucune liaison à écrire : seule la famille est éprouvée ici
    }
    return _sealed({**document, **changes}, data_origin="EXTERNAL_HISTORICAL")


def row(table: str, family: str, strategy_id: str, version: str) -> Row:
    return (strategy_row if table == "strategies" else experiment_row)(family, strategy_id, version)


def insert(connection: Connection, table: str, rows: Sequence[Row]) -> None:
    """Un seul ``INSERT ... SELECT``, dans l'ordre de ``rows``."""
    columns = COLUMNS[table]
    connection.execute(
        text(
            f"INSERT INTO lab.{table} ({columns}) SELECT {columns} "  # noqa: S608 - constantes du module
            f"FROM jsonb_populate_recordset(CAST(NULL AS lab.{table}), CAST(:rows AS jsonb))"
        ),
        {"rows": json.dumps(rows)},
    )


def write(engine: Engine, table: str, rows: Sequence[Row]) -> None:
    with engine.begin() as connection:
        insert(connection, table, rows)


def refusal(engine: Engine, table: str, rows: Sequence[Row]) -> str:
    with pytest.raises(DBAPIError) as caught:
        write(engine, table, rows)
    assert sqlstate(caught.value) == CHECK_VIOLATION
    return str(caught.value.orig)


def sqlstate(error: BaseException) -> str | None:
    return getattr(getattr(error, "orig", None), "sqlstate", None)


def new_name(prefix: str = "fam") -> str:
    return f"{prefix}-{uuid4().hex[:12]}"


def fill(engine: Engine, family: str, count: int) -> str:
    """Famille de ``count`` variantes : versions ``1.0.0`` à ``1.<count - 1>.0`` d'une même stratégie."""
    strategy_id = new_name("strat")
    write(engine, "strategies", [strategy_row(family, strategy_id, f"1.{n}.0") for n in range(count)])
    return strategy_id


def variants(engine: Engine, family: str) -> set[tuple[str, str]]:
    """Variantes validées de la famille, comptées sans la fonction éprouvée."""
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT strategy_id, version FROM lab.strategies WHERE family = :f UNION "
                "SELECT strategy_id, strategy_version FROM lab.experiments "
                "WHERE family = :f AND strategy_id IS NOT NULL AND strategy_version IS NOT NULL"
            ),
            {"f": family},
        ).all()
    return {(a, b) for a, b in rows}


# --- concurrence ----------------------------------------------------------------------------------------------------


def wait_for_a_blocked_writer(db: PgTestDatabase, writer: threading.Thread) -> None:
    """Rend la main dès qu'une session de cette base attend un verrou consultatif ; échoue si ``writer`` finit sans
    attendre, ou après 30 s."""
    deadline = time.monotonic() + 30
    while writer.is_alive() and time.monotonic() < deadline:
        with db.engine.connect() as connection:
            waiting = connection.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
                    "AND wait_event_type = 'Lock' AND wait_event = 'advisory'"
                )
            ).scalar_one()
        if waiting:
            return
        time.sleep(0.02)
    pytest.fail("aucune session n'attend un verrou consultatif : les deux écritures ne sont pas sérialisées")


def race(db: PgTestDatabase, first: tuple[str, Row], second: tuple[str, Row], *, kept: bool) -> list[BaseException]:
    """``first`` est écrit et sa transaction tenue ; ``second`` est écrit par une autre session, qui doit attendre ;
    ``first`` est alors validé ou annulé. Rend les erreurs de ``second``."""
    engine = db.as_role("tia_lab")
    with engine.connect() as holder:
        transaction = holder.begin()
        insert(holder, first[0], [first[1]])
        thread, errors = in_thread(lambda: write(engine, second[0], [second[1]]))
        try:
            wait_for_a_blocked_writer(db, thread)
            if kept:
                transaction.commit()
        finally:
            if transaction.is_active:
                transaction.rollback()
            thread.join(timeout=30)
    assert not thread.is_alive()
    return errors


@pytest.mark.parametrize("kept", [True, False], ids=["validée", "annulée"])
@pytest.mark.parametrize("second", ["strategies", "experiments"])
@pytest.mark.parametrize("first", ["strategies", "experiments"])
def test_the_last_place_goes_to_one_writer_only(
    db: PgTestDatabase, lab: Engine, first: str, second: str, kept: bool
) -> None:
    """Famille à 23, deux sessions veulent la 24e place, par chacun des chemins. Une annulation rend la place."""
    family = new_name()
    strategy_id = fill(lab, family, LIMIT - 1)
    errors = race(
        db,
        (first, row(first, family, strategy_id, "2.0.0")),
        (second, row(second, family, strategy_id, "3.0.0")),
        kept=kept,
    )
    if kept:
        assert [sqlstate(e) for e in errors] == [CHECK_VIOLATION]
        assert "24 au plus" in str(errors[0])
    else:
        assert errors == []
    found = variants(lab, family)
    assert len(found) == LIMIT
    assert ((strategy_id, "2.0.0") in found, (strategy_id, "3.0.0") in found) == (kept, not kept)


def test_a_burst_fills_the_family_exactly(lab: Engine) -> None:
    """Huit sessions proposent chacune cinq variantes distinctes à une famille vide : 24 passent, 16 sont refusées."""
    family = new_name()
    start = threading.Barrier(8)
    outcomes: list[str | None] = []

    def writer(number: int) -> Callable[[], None]:
        table, strategy_id = ("strategies", "experiments")[number % 2], new_name("strat")

        def run() -> None:
            start.wait(timeout=30)
            for n in range(5):
                try:
                    write(lab, table, [row(table, family, strategy_id, f"1.{n}.0")])
                except DBAPIError as error:
                    outcomes.append(sqlstate(error))
                else:
                    outcomes.append(None)

        return run

    running = [in_thread(writer(number)) for number in range(8)]
    for thread, _ in running:
        thread.join(timeout=60)
    assert all(not thread.is_alive() and errors == [] for thread, errors in running)
    assert (outcomes.count(None), outcomes.count(CHECK_VIOLATION), len(outcomes)) == (LIMIT, 40 - LIMIT, 40)
    assert len(variants(lab, family)) == LIMIT


@pytest.mark.parametrize("kept", [True, False], ids=["validée", "annulée"])
def test_a_strategy_enters_one_family_only_even_when_raced(db: PgTestDatabase, lab: Engine, kept: bool) -> None:
    strategy_id, left, right = new_name("strat"), new_name(), new_name()
    errors = race(
        db,
        ("strategies", strategy_row(left, strategy_id, "1.0.0")),
        ("strategies", strategy_row(right, strategy_id, "1.1.0")),
        kept=kept,
    )
    if kept:
        assert [sqlstate(e) for e in errors] == [CHECK_VIOLATION]
        assert "une seule famille" in str(errors[0])
    else:
        assert errors == []
    assert (len(variants(lab, left)), len(variants(lab, right))) == ((1, 0) if kept else (0, 1))


def test_two_families_do_not_wait_for_each_other(lab: Engine) -> None:
    left, right = new_name(), new_name()
    with lab.begin() as holder:
        insert(holder, "strategies", [strategy_row(left, new_name("strat"), "1.0.0")])
        with lab.begin() as other:
            other.execute(text("SET LOCAL lock_timeout = '10s'"))  # une attente échouerait au lieu de bloquer le test
            insert(other, "strategies", [strategy_row(right, new_name("strat"), "1.0.0")])
            insert(other, "experiments", [experiment_row(right, new_name("strat"), "1.0.0")])
        assert (len(variants(lab, left)), len(variants(lab, right))) == (0, 2)


# --- une seule session ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("table", ["strategies", "experiments"])
def test_a_single_statement_cannot_overfill_an_empty_family(lab: Engine, table: str) -> None:
    family, strategy_id = new_name(), new_name("strat")
    rows = [row(table, family, strategy_id, f"1.{n}.0") for n in range(LIMIT + 1)]
    assert "24 au plus" in refusal(lab, table, rows)
    assert variants(lab, family) == set()
    write(lab, table, rows[:LIMIT])
    assert len(variants(lab, family)) == LIMIT


@pytest.mark.parametrize("open_first", [True, False], ids=["ouverte puis pleine", "pleine puis ouverte"])
@pytest.mark.parametrize("table", ["strategies", "experiments"])
def test_a_statement_over_two_families_is_refused_as_a_whole(lab: Engine, table: str, open_first: bool) -> None:
    open_, full = new_name(), new_name()
    fill(lab, open_, LIMIT - 1)
    fill(lab, full, LIMIT)
    before = (variants(lab, open_), variants(lab, full))
    rows = [row(table, open_, new_name("strat"), "1.0.0"), row(table, full, new_name("strat"), "1.0.0")]
    assert full in refusal(lab, table, rows if open_first else rows[::-1])
    assert (variants(lab, open_), variants(lab, full)) == before
    write(lab, table, rows[:1])  # seule, la ligne de la famille ouverte était recevable
    assert len(variants(lab, open_)) == LIMIT


def test_a_variant_already_counted_stays_free_in_a_full_family(lab: Engine) -> None:
    family = new_name()
    strategy_id = fill(lab, family, LIMIT - 1)
    write(lab, "experiments", [experiment_row(family, strategy_id, "9.0.0")])  # 24e, jamais enregistrée
    write(lab, "experiments", [experiment_row(family, strategy_id, v) for v in ("1.0.0", "1.0.0", "9.0.0")])
    write(lab, "strategies", [strategy_row(family, strategy_id, "9.0.0")])  # enregistrée après coup
    assert len(variants(lab, family)) == LIMIT
    assert "24 au plus" in refusal(lab, "experiments", [experiment_row(family, strategy_id, "9.0.1")])


def test_a_second_family_for_a_strategy_is_refused_but_its_experiments_may_open_one(lab: Engine) -> None:
    """Après une confirmation, la règle de la 2.4 impose une nouvelle famille d'expériences à la même stratégie."""
    family, other = new_name(), new_name()
    strategy_id = fill(lab, family, 1)
    assert "une seule famille" in refusal(lab, "strategies", [strategy_row(other, strategy_id, "2.0.0")])
    write(lab, "experiments", [experiment_row(other, strategy_id, "1.0.0")])
    assert (len(variants(lab, family)), len(variants(lab, other))) == (1, 1)


@pytest.mark.parametrize(
    ("kind", "has_strategy", "has_version", "accepted"),
    [
        ("STRATEGY_BACKTEST", False, True, False),
        ("STRATEGY_BACKTEST", True, False, False),
        ("STRATEGY_BACKTEST", False, False, False),
        ("STRATEGY_FORWARD", False, True, False),
        ("STRATEGY_FORWARD", True, False, False),
        ("STRATEGY_FORWARD", False, False, False),
        ("REGIME", False, True, False),
        ("REGIME", True, False, True),  # admis par le contrat : aucune version, donc aucune variante
        ("REGIME", False, False, True),
    ],
)
def test_incomplete_strategy_references(
    lab: Engine, kind: str, has_strategy: bool, has_version: bool, accepted: bool
) -> None:
    family = new_name()
    item = experiment_row(family, "some-strategy" if has_strategy else None, "1.0.0" if has_version else None, kind)
    if accepted:
        write(lab, "experiments", [item])
    else:
        assert "incomplète" in refusal(lab, "experiments", [item])
    assert variants(lab, family) == set()


@pytest.mark.parametrize("table", ["strategies", "experiments"])
@pytest.mark.parametrize("family", ["Fam-x", "fam-x ", " fam-x", "fam-x\n", "fàm-x", "f", "f" * 65, ""])
def test_a_family_name_has_one_spelling(lab: Engine, table: str, family: str) -> None:
    assert "check constraint" in refusal(lab, table, [row(table, family, new_name("strat"), "1.0.0")])


def test_an_old_snapshot_cannot_count(lab: Engine) -> None:
    """Sous ``REPEATABLE READ``, la session verrait le compte d'avant l'attente : refusé."""
    family = new_name()
    with lab.connect().execution_options(isolation_level="REPEATABLE READ") as connection:
        with pytest.raises(DBAPIError, match="read committed"):
            insert(connection, "strategies", [strategy_row(family, new_name("strat"), "1.0.0")])
        connection.rollback()
    assert variants(lab, family) == set()


def test_the_guard_is_executable_by_its_owner_only(db: PgTestDatabase) -> None:
    assert grantees(db.engine, "lab.check_family_budget()") == {r.OWNER_ROLE}


# --- alignement avec la bibliothèque ----------------------------------------------------------------------------------


def test_python_and_the_database_count_the_same_variants(db: PgTestDatabase, lab: Engine) -> None:
    """Versions enregistrées, version citée sans être enregistrée, version citée deux fois, stratégie sans version :
    même compte et même verdict des deux côtés, à une place de la fin puis famille pleine."""
    world = Lab(PgLabRegistry(lab))
    clock = SystemClock()
    library = StrategyLibrary(world.registry, clock, {}, load_variant_budgets())
    family, strategy_id = new_name(), new_name("strat")
    # Son propre signal : les lignes brutes du module portent « opening-range » dans bien des familles, et la
    # bibliothèque refuse toute composition sur un signal déjà réparti entre plusieurs familles.
    signal = {**COMPONENTS[0], "component_id": f"signal-{family}"}

    def spec(version: str) -> StrategySpec:
        return StrategySpec.model_validate(
            strategy_data(
                strategy_id=strategy_id,
                version=version,
                family=family,
                components=(signal, *COMPONENTS[1:]),
                parent_version=None if version == "1.0.0" else "1.0.0",  # règle de la bibliothèque
                created_at=clock.now(),
            )
        )

    for n in range(LIMIT - 2):
        library.register(spec(f"1.{n}.0"), "variante")
    for version in ("1.0.0", "8.0.0", "8.0.0"):
        world.experiment(family=family, strategy_id=strategy_id, strategy_version=version)
    write(lab, "experiments", [experiment_row(new_name(), strategy_id, None, "REGIME")])  # hors famille, hors compte
    assert library.family_budget(family)[1] == variants(lab, family)
    assert len(variants(lab, family)) == LIMIT - 1

    library.register(spec("9.0.0"), "dernière place")
    assert len(library.family_budget(family)[1]) == LIMIT
    with pytest.raises(LibraryRefusedError, match="budget épuisé"):
        library.register(spec("9.1.0"), "de trop")
    assert "24 au plus" in refusal(lab, "strategies", [strategy_row(family, strategy_id, "9.1.0")])
    assert library.family_budget(family)[1] == variants(lab, family)


# --- migration ------------------------------------------------------------------------------------------------------

OBJECTS = """SELECT
    (SELECT count(*) FROM pg_proc WHERE pronamespace = 'lab'::regnamespace AND proname = 'check_family_budget'),
    (SELECT count(*) FROM pg_trigger WHERE tgname = 'a_family_budget'),
    (SELECT count(*) FROM pg_constraint WHERE conname = 'strategies_family_slug')"""


def objects(engine: Engine) -> tuple[int, ...]:
    with engine.connect() as connection:
        return tuple(connection.execute(text(OBJECTS)).one())


def rows_of(engine: Engine) -> tuple[int, ...]:
    with engine.connect() as connection:
        return tuple(
            connection.execute(
                text("SELECT (SELECT count(*) FROM lab.strategies), (SELECT count(*) FROM lab.experiments)")
            ).one()
        )


def test_the_migration_goes_up_down_and_up_over_a_full_family(pg_db: PgTestDatabase) -> None:
    number, parent = migration().revision, migration().down_revision
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, parent, environment_kind=EnvironmentKind.SIMULATION)
        assert objects(engine) == (0, 0, 0)
        fill(engine, new_name(), LIMIT)  # pleine, sans dépassement : la montée l'admet
        write(engine, "experiments", [experiment_row(new_name(), "some-strategy", None, "REGIME")])
        migrate.upgrade(engine, number)
        assert (migrate.current_revision(engine), objects(engine)) == (number, (1, 2, 1))
        migrate.downgrade(engine, parent)
        assert (migrate.current_revision(engine), objects(engine)) == (parent, (0, 0, 0))
        migrate.upgrade(engine, number)
        assert (objects(engine), rows_of(engine)) == ((1, 2, 1), (LIMIT, 1))


def overfull() -> dict[str, list[Row]]:
    family, strategy_id = new_name(), new_name("strat")
    return {
        "strategies": [strategy_row(family, strategy_id, f"1.{n}.0") for n in range(13)],
        "experiments": [experiment_row(family, strategy_id, f"2.{n}.0") for n in range(12)],
    }


def split_lineage() -> dict[str, list[Row]]:
    strategy_id = new_name("strat")
    return {"strategies": [strategy_row(new_name(), strategy_id, v) for v in ("1.0.0", "1.1.0")]}


def misspelled() -> dict[str, list[Row]]:
    return {"strategies": [strategy_row("Fam-x ", new_name("strat"), "1.0.0")]}


def unreferenced() -> dict[str, list[Row]]:
    return {"experiments": [experiment_row(new_name(), None, None)]}


def versioned_without_strategy() -> dict[str, list[Row]]:
    return {"experiments": [experiment_row(new_name(), None, "1.0.0", "REGIME")]}


@pytest.mark.parametrize(
    ("existing", "reason"),
    [
        (overfull, "plus de 24 variantes"),
        (split_lineage, "plusieurs familles"),
        (misspelled, "hors motif"),
        (unreferenced, "incomplète"),
        (versioned_without_strategy, "incomplète"),
    ],
)
def test_the_migration_refuses_to_rise_over_rows_it_would_forbid(
    pg_db: PgTestDatabase, existing: Callable[[], dict[str, list[Row]]], reason: str
) -> None:
    number, parent = migration().revision, migration().down_revision
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, parent, environment_kind=EnvironmentKind.SIMULATION)
        for table, rows in existing().items():
            write(engine, table, rows)
        before = rows_of(engine)
        with pytest.raises(DBAPIError, match=f"migration {number} .*{reason}"):
            migrate.upgrade(engine, number)
        assert (migrate.current_revision(engine), objects(engine), rows_of(engine)) == (parent, (0, 0, 0), before)


def test_the_guard_holds_on_an_operational_database(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as operational:
        engine = operational.as_role("tia_lab")
        family = new_name()
        strategy_id = fill(engine, family, LIMIT)
        assert "24 au plus" in refusal(engine, "strategies", [strategy_row(family, strategy_id, "2.0.0")])
