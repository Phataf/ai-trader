"""Tables cachées au rôle : la même réponse, quel que soit le plan choisi par PostgreSQL.

PostgreSQL ne garantit pas l'ordre des conditions d'un ``WHERE``. Selon les statistiques du catalogue, il peut demander
le droit sur une colonne à toutes les tables de la base, avant les jointures qui ne gardent que les contrats de ``tia``.
Demandé par nom, ce droit lève alors une erreur sur la première table sans la colonne : la vérification d'intégrité
n'aboutit pas et toute entrée est refusée. L'échec allait et venait avec les statistiques.

Les plans sont donc **forcés**. Sans boucle imbriquée, ``pg_class`` est lue seule, avec tous ses filtres, avant toute
jointure : l'erreur est certaine, quelles que soient les statistiques. L'essai témoin le prouve sur la forme par nom.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.exc import ProgrammingError

from tests.factories import NOW, intent
from tests.pg_support import PgTestDatabase
from traderia.control.risk.assemble import IntegrityReading
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.simulated_facts import UNVERIFIED_TABLES, SimulatedIntegrity
from traderia.storage.db.backup import verify_database
from traderia.storage.db.records import ContractStore
from traderia.storage.db.visibility import hidden_contract_tables

pytestmark = pytest.mark.integration

FILTER_FIRST = {
    "hash-joins": ("enable_nestloop", "enable_mergejoin"),
    "merge-joins": ("enable_nestloop", "enable_hashjoin"),
}
PLANS = {
    "free": (),
    **FILTER_FIRST,
    "nested-loops": ("enable_hashjoin", "enable_mergejoin"),
    "indexes": ("enable_seqscan",),
    "no-index": ("enable_indexscan", "enable_indexonlyscan", "enable_bitmapscan"),
}
every_plan = pytest.mark.parametrize("off", PLANS.values(), ids=PLANS.keys())
UNDEFINED_COLUMN = "42703"
BY_NAME = """
SELECT c.relname FROM pg_class AS c JOIN pg_namespace AS n ON n.oid = c.relnamespace
JOIN pg_attribute AS a ON a.attrelid = c.oid AND a.attname = 'payload_sha256' AND NOT a.attisdropped
WHERE n.nspname = 'tia' AND c.relkind IN ('r', 'p') AND NOT has_column_privilege(c.oid, 'payload_sha256', 'SELECT')
"""


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    """Base jetable à part : ces essais retirent des droits et ajoutent une table."""
    with pg_db.child(EnvironmentKind.SIMULATION) as child:
        ContractStore(child.as_role("tia_strategy")).put(intent())
        yield child


@contextmanager
def planned(db: PgTestDatabase, off: tuple[str, ...]) -> Iterator[Engine]:
    """Moteur sous ``tia_control`` dont chaque connexion écarte ces méthodes ; validé, sinon le retour l'annulerait."""
    engine = create_engine(db.url(), hide_parameters=True)

    @event.listens_for(engine, "connect")
    def _plan(dbapi_connection: Any, _record: Any) -> None:
        with dbapi_connection.cursor() as cursor:
            cursor.execute("SET ROLE tia_control")
            for method in off:
                cursor.execute(f"SET {method} = off")
        dbapi_connection.commit()

    try:
        yield engine
    finally:
        engine.dispose()


@contextmanager
def changed(db: PgTestDatabase, *statements: str, back: tuple[str, ...]) -> Iterator[None]:
    """Change la base, puis la remet comme elle était."""
    try:
        with db.engine.begin() as connection:
            for statement in statements:
                connection.execute(text(statement))
        yield
    finally:
        with db.engine.begin() as connection:
            for statement in back:
                connection.execute(text(statement))


@pytest.mark.parametrize("off", FILTER_FIRST.values(), ids=FILTER_FIRST.keys())
def test_these_plans_ask_every_table_before_the_joins(db: PgTestDatabase, off: tuple[str, ...]) -> None:
    """Témoin : par nom, l'erreur est certaine sous ces plans. Sans lui, les essais suivants ne prouveraient rien."""
    with planned(db, off) as engine, engine.connect() as connection, pytest.raises(ProgrammingError) as caught:
        connection.execute(text(BY_NAME)).all()
    assert getattr(caught.value.orig, "sqlstate", None) == UNDEFINED_COLUMN


@every_plan
def test_only_the_model_calls_are_hidden_from_the_control_role(db: PgTestDatabase, off: tuple[str, ...]) -> None:
    with planned(db, off) as engine:
        assert hidden_contract_tables(engine) == UNVERIFIED_TABLES == {"model_calls"}


@every_plan
def test_the_whole_check_answers(db: PgTestDatabase, off: tuple[str, ...]) -> None:
    with planned(db, off) as engine:
        integrity = SimulatedIntegrity(
            environment=EnvironmentKind.SIMULATION,
            verify=lambda: verify_database(engine),
            hidden_tables=lambda: hidden_contract_tables(engine),
            clock=FixedClock(NOW),
        )
        integrity.check()
    assert integrity.reading() == IntegrityReading(allows_new_risk=True, checked_at=NOW)


@every_plan
@pytest.mark.parametrize("readable", ["payload", "payload_sha256"])
def test_a_table_with_one_unreadable_column_is_hidden(db: PgTestDatabase, readable: str, off: tuple[str, ...]) -> None:
    whole = ("REVOKE SELECT ON tia.ledger_states FROM tia_control", "GRANT SELECT ON tia.ledger_states TO tia_control")
    one = f"GRANT SELECT ({readable}) ON tia.ledger_states TO tia_control"
    with changed(db, whole[0], one, back=whole), planned(db, off) as engine:
        assert hidden_contract_tables(engine) == UNVERIFIED_TABLES | {"ledger_states"}


@every_plan
def test_a_table_without_its_content_column_is_hidden(db: PgTestDatabase, off: tuple[str, ...]) -> None:
    """Une empreinte sans contenu ne se vérifie pas : le droit demandé vaut ``NULL``, donc la table est cachée."""
    made = ("CREATE TABLE tia.no_content (payload_sha256 text)", "GRANT SELECT ON tia.no_content TO tia_control")
    with changed(db, *made, back=("DROP TABLE IF EXISTS tia.no_content",)), planned(db, off) as engine:
        assert hidden_contract_tables(engine) == UNVERIFIED_TABLES | {"no_content"}
