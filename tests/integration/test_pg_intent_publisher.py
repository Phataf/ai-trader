"""``PgIntentPublisher`` (port ``IntentPublisher``) : l'intention est enregistrée dans ``trade_intents`` et déposée dans
la file ``control.intents`` dans une seule transaction, sous ``tia_strategy``. Ensemble, ou pas du tout. Prouvé en CI
seulement, sur une base jetable de type ``SIMULATION``."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.factories import NOW, intent
from tests.pg_support import PgTestDatabase
from traderia.core.contracts import DataOrigin, TradeIntent
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import migrate
from traderia.storage.db.intents import PgIntentPublisher
from traderia.storage.db.queues import PgQueue, QueueConflictError
from traderia.storage.db.records import ContractStore, RecordConflictError
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.simulation import SimulationTarget, read_database_facts, simulation_refusals

pytestmark = pytest.mark.integration

QUEUE = "control.intents"


def simulated(**over: Any) -> TradeIntent:
    values: dict[str, Any] = {"intent_id": uuid7(), "account_ref": "sim-fake", "data_origin": DataOrigin.SIMULATED}
    return intent(**{**values, **over})


def publisher(pg_db: PgTestDatabase, role: str = "tia_strategy") -> PgIntentPublisher:
    return PgIntentPublisher(pg_db.as_role(role), FixedClock(NOW))


def counts(pg_db: PgTestDatabase, item: TradeIntent) -> tuple[int, int]:
    """Lignes et messages de cette intention."""
    with pg_db.engine.connect() as connection:
        rows = connection.execute(
            text("SELECT count(*) FROM tia.trade_intents WHERE intent_id = :i"), {"i": item.intent_id}
        ).scalar_one()
        messages = connection.execute(
            text("SELECT count(*) FROM tia.queue_messages WHERE queue = :q AND dedup_key = :k"),
            {"q": QUEUE, "k": str(item.intent_id)},
        ).scalar_one()
    return int(rows), int(messages)


def test_the_message_is_the_whole_intent_and_matches_its_row(pg_db: PgTestDatabase) -> None:
    with pg_db.child() as base:
        item = simulated()
        publisher(base).publish(item)
        assert counts(base, item) == (1, 1)
        control = base.as_role("tia_control")
        (message,) = PgQueue(control, QUEUE, FixedClock(NOW)).claim("test-control")
        assert message.dedup_key == str(item.intent_id)
        assert TradeIntent.model_validate_json(json.dumps(dict(message.body))) == item
        assert ContractStore(control).get(TradeIntent, intent_id=item.intent_id) == item


def test_publishing_twice_leaves_one_row_and_one_message(pg_db: PgTestDatabase) -> None:
    item = simulated()
    for _ in range(2):
        publisher(pg_db).publish(item)
    assert counts(pg_db, item) == (1, 1)


def test_another_content_under_the_same_identifier_is_refused(pg_db: PgTestDatabase) -> None:
    item = simulated()
    publisher(pg_db).publish(item)
    with pytest.raises(RecordConflictError):
        publisher(pg_db).publish(item.model_copy(update={"rationale": "autre motif"}))
    assert counts(pg_db, item) == (1, 1)


def test_a_refused_message_leaves_no_row(pg_db: PgTestDatabase) -> None:
    """La clé est déjà prise dans la file par un autre corps : la ligne écrite juste avant est annulée avec elle."""
    item = simulated()
    PgQueue(pg_db.as_role("tia_strategy"), QUEUE, FixedClock(NOW)).publish(str(item.intent_id), {"autre": "corps"})
    with pytest.raises(QueueConflictError):
        publisher(pg_db).publish(item)
    assert counts(pg_db, item) == (0, 1)


def test_an_intent_that_is_not_simulated_is_refused(pg_db: PgTestDatabase) -> None:
    """Le port refuse d'abord, avant toute transaction ; la garde de la migration 0003 reste la seconde barrière."""
    item = simulated()
    with pytest.raises(ValueError, match="SIMULATED"):
        publisher(pg_db).publish(item.model_copy(update={"data_origin": DataOrigin.EXTERNAL_HISTORICAL}))
    assert counts(pg_db, item) == (0, 0)


@pytest.mark.parametrize("role", ["tia_control", "tia_ui"])
def test_another_role_cannot_publish(pg_db: PgTestDatabase, role: str) -> None:
    item = simulated()
    with pytest.raises(DBAPIError):
        publisher(pg_db, role).publish(item)
    assert counts(pg_db, item) == (0, 0)


# --- garde de démarrage sur une vraie base --------------------------------------------------------------------------


def target_of(base: PgTestDatabase) -> tuple[DatabaseSettings, SimulationTarget]:
    settings = base.settings.model_copy(update={"database": base.name, "sslmode": "disable"})
    return settings, SimulationTarget(settings.host, settings.port, settings.database)


def test_the_facts_of_a_simulation_database_are_read_under_the_service_role(pg_db: PgTestDatabase) -> None:
    """Droit posé par le test sur sa base jetable, comme sur DEV-SIM : la révision se lit, elle ne s'écrit pas."""
    with pg_db.child() as base:
        with base.engine.begin() as connection:
            connection.execute(text("GRANT SELECT ON public.alembic_version TO tia_strategy"))
        settings, target = target_of(base)
        facts = read_database_facts(base.as_role("tia_strategy"))
        assert (facts.database, facts.current_role, facts.kind) == (
            base.name,
            "tia_strategy",
            EnvironmentKind.SIMULATION,
        )
        assert facts.revision == migrate.head_revision() == migrate.current_revision(base.engine)
        named = replace(facts, session_role="tia_strategy")  # le banc se connecte en administrateur puis SET ROLE
        assert simulation_refusals(settings, named, "tia_strategy", target=target) == ()
        assert any("rôle" in reason for reason in simulation_refusals(settings, facts, "tia_strategy", target=target))


def test_without_the_right_to_read_the_revision_the_start_is_refused(pg_db: PgTestDatabase) -> None:
    with pg_db.child() as base, pytest.raises(DBAPIError, match="alembic_version"):
        read_database_facts(base.as_role("tia_strategy"))


def test_an_operational_database_on_the_same_host_is_refused(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as base:
        with base.engine.begin() as connection:
            connection.execute(text("GRANT SELECT ON public.alembic_version TO tia_strategy"))
        settings, target = target_of(base)
        facts = replace(read_database_facts(base.as_role("tia_strategy")), session_role="tia_strategy")
        reasons = simulation_refusals(settings, facts, "tia_strategy", target=target)
        assert len(reasons) == 1 and "SIMULATION" in reasons[0]
