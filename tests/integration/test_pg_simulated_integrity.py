"""Vérification d'intégrité du service de contrôle simulé sur PostgreSQL, sous son vrai rôle ``tia_control``.

``verify_database`` lit ses tables de contrats dans ``information_schema``, qui ne montre que ce que le rôle peut lire :
une table cachée serait oubliée sans bruit. Le catalogue, lui, les montre toutes.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import text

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


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    """Base jetable à part : ces tests retirent un droit et altèrent un contrat."""
    with pg_db.child(EnvironmentKind.SIMULATION) as child:
        ContractStore(child.as_role("tia_strategy")).put(intent())
        yield child


def checked(db: PgTestDatabase) -> IntegrityReading | None:
    engine = db.as_role("tia_control")
    integrity = SimulatedIntegrity(
        environment=EnvironmentKind.SIMULATION,
        verify=lambda: verify_database(engine),
        hidden_tables=lambda: hidden_contract_tables(engine),
        clock=FixedClock(NOW),
    )
    integrity.check()
    return integrity.reading()


def test_the_control_role_reads_every_contract_but_the_model_calls(db: PgTestDatabase) -> None:
    assert hidden_contract_tables(db.as_role("tia_control")) == UNVERIFIED_TABLES == {"model_calls"}
    assert hidden_contract_tables(db.engine) == frozenset()
    assert "order_commands" in hidden_contract_tables(db.as_role("tia_ui"))


def test_a_sound_database_allows_new_risk_under_the_control_role(db: PgTestDatabase) -> None:
    assert checked(db) == IntegrityReading(allows_new_risk=True, checked_at=NOW)


def test_an_altered_contract_forbids_new_risk(db: PgTestDatabase) -> None:
    with db.engine.begin() as connection:
        connection.execute(text("ALTER TABLE tia.trade_intents DISABLE TRIGGER USER"))
        connection.execute(text("UPDATE tia.trade_intents SET payload = replace(payload, 'XAUUSD', 'EURUSD')"))
        connection.execute(text("ALTER TABLE tia.trade_intents ENABLE TRIGGER USER"))
    assert checked(db) == IntegrityReading(allows_new_risk=False, checked_at=NOW)


@pytest.mark.parametrize(
    ("table", "revoke"),
    [
        ("ledger_states", "REVOKE SELECT ON tia.ledger_states FROM tia_control"),
        ("ledger_entries", "REVOKE SELECT ON tia.ledger_entries FROM tia_control"),
    ],
)
def test_a_table_the_role_no_longer_reads_makes_the_result_unknown(db: PgTestDatabase, table: str, revoke: str) -> None:
    """La première serait oubliée par la vérification, la seconde la fait échouer : jamais « intègre »."""
    with db.engine.begin() as connection:
        connection.execute(text(revoke))
    assert table in hidden_contract_tables(db.as_role("tia_control"))
    assert checked(db) is None
