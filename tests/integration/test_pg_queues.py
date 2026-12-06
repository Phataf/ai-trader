"""Files PostgreSQL : concurrence, doublons, interruptions, reprises, lettres mortes, redémarrage (jalon 1.2).

Ces tests prouvent une livraison **au moins une fois** avec exclusion par bail. Ils ne prouvent pas, et ne prétendent
pas prouver, qu'un ordre est exécuté au plus une fois chez XM : c'est le rôle de la passerelle (ADR 0011).
"""

from __future__ import annotations

import threading
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from tests.pg_support import PgTestDatabase
from traderia.core.ports import FixedClock
from traderia.storage.db.queues import (
    LeaseLostError,
    PgQueue,
    QueueConflictError,
    QueueListener,
    backoff,
)

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
LEASE = timedelta(seconds=30)


def queues(db: PgTestDatabase, clock: FixedClock) -> tuple[PgQueue, PgQueue]:
    """(producteur stratégie, consommateur contrôle) sur ``control.intents``."""
    return (
        PgQueue(db.as_role("tia_strategy"), "control.intents", clock, lease=LEASE),
        PgQueue(db.as_role("tia_control"), "control.intents", clock, lease=LEASE),
    )


def key() -> str:
    return "k-" + uuid.uuid4().hex


def drain(db: PgTestDatabase) -> None:
    """Chaque test part d'une file vide : les messages restants des tests précédents sont acquittés."""
    clock = FixedClock(NOW + timedelta(days=3650))
    consumer = PgQueue(db.as_role("tia_control"), "control.intents", clock, lease=LEASE)
    while batch := consumer.claim("drain", limit=500):
        for message in batch:
            consumer.ack(message)


@pytest.fixture
def clean(pg_db: PgTestDatabase) -> PgTestDatabase:
    drain(pg_db)
    return pg_db


def test_publishing_the_same_message_twice_is_harmless_and_a_different_body_is_refused(clean: PgTestDatabase) -> None:
    producer, consumer = queues(clean, FixedClock(NOW))
    k = key()
    first = producer.publish(k, {"intent_id": "a", "n": 1})
    again = producer.publish(k, {"n": 1, "intent_id": "a"})  # même contenu, autre ordre des clés
    assert not first.duplicate and again.duplicate and again.message_id == first.message_id
    with pytest.raises(QueueConflictError):
        producer.publish(k, {"intent_id": "b"})
    assert [m.dedup_key for m in consumer.claim("w1", limit=10)] == [k]


def test_concurrent_consumers_process_each_message_once_without_failures(clean: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    producer, _ = queues(clean, clock)
    keys = [key() for _ in range(120)]
    for k in keys:
        producer.publish(k, {"k": k})
    seen: Counter[str] = Counter()
    lock = threading.Lock()
    errors: list[BaseException] = []

    def worker(name: str) -> None:
        consumer = PgQueue(clean.as_role("tia_control"), "control.intents", clock, lease=LEASE)
        try:
            while batch := consumer.claim(name, limit=7):
                for message in batch:
                    with lock:
                        seen[message.dedup_key] += 1
                    consumer.ack(message)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(f"w{i}",)) for i in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert errors == []
    assert set(seen) == set(keys) and set(seen.values()) == {1}


def test_a_crashed_consumer_blocks_nothing_and_cannot_ack_after_losing_its_lease(clean: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    producer, consumer = queues(clean, clock)
    producer.publish(key(), {"x": 1})
    held = consumer.claim("crashed")[0]  # puis arrêt brutal : ni acquittement ni échec
    assert consumer.claim("other") == []  # bail en cours : personne d'autre
    clock.advance(LEASE.total_seconds() + 1)
    retaken = consumer.claim("other")[0]
    assert retaken.message_id == held.message_id and retaken.attempts == 2
    with pytest.raises(LeaseLostError):
        consumer.ack(held)  # jeton d'exclusion périmé
    consumer.ack(retaken)
    assert consumer.claim("third") == []


def test_extend_keeps_a_long_job_and_an_expired_lease_cannot_be_extended(clean: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    producer, consumer = queues(clean, clock)
    producer.publish(key(), {"x": 1})
    message = consumer.claim("w")[0]
    clock.advance(20)
    message = consumer.extend(message)
    clock.advance(20)  # au-delà du bail initial, dans le bail prolongé
    assert consumer.claim("other") == []
    consumer.ack(message)
    producer.publish(key(), {"x": 2})
    late = consumer.claim("w")[0]
    clock.advance(LEASE.total_seconds() + 1)
    with pytest.raises(LeaseLostError):
        consumer.extend(late)


def test_transient_failures_are_retried_with_backoff_then_dead_lettered(clean: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    producer, consumer = queues(clean, clock)
    dead_before = consumer.counts().get("dead", 0)
    producer.publish(key(), {"x": 1}, max_attempts=3)
    for attempt in (1, 2):
        message = consumer.claim("w")[0]
        assert message.attempts == attempt
        assert consumer.fail(message, "délai dépassé") is True
        assert consumer.claim("w") == []  # pas avant le délai
        clock.advance(backoff(attempt).total_seconds())
    message = consumer.claim("w")[0]
    assert consumer.fail(message, "délai dépassé") is False
    clock.advance(3600)
    assert consumer.claim("w") == []
    assert consumer.counts().get("dead", 0) == dead_before + 1


def test_a_lease_expiring_on_the_last_attempt_goes_to_dead_letters(clean: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    producer, consumer = queues(clean, clock)
    producer.publish(key(), {"x": 1}, max_attempts=1)
    consumer.claim("crashed")
    clock.advance(LEASE.total_seconds() + 1)
    assert consumer.claim("other") == []
    with clean.engine.connect() as connection:
        error = connection.execute(
            text("SELECT last_error FROM tia.queue_messages WHERE status = 'dead' ORDER BY message_id DESC LIMIT 1")
        ).scalar_one()
    assert "bail expiré" in error


def test_unprocessed_messages_survive_a_restart(clean: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    producer, _ = queues(clean, clock)
    keys = [key() for _ in range(5)]
    for k in keys:
        producer.publish(k, {"k": k})
    clean.dispose()  # toutes les connexions fermées : redémarrage des services
    restarted = PgQueue(clean.as_role("tia_control"), "control.intents", clock, lease=LEASE)
    claimed = restarted.claim("after-restart", limit=10)
    assert [m.dedup_key for m in claimed] == keys  # ordre de publication conservé


def test_publication_is_atomic_with_the_business_write(clean: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    producer, consumer = queues(clean, clock)
    intent = uuid.uuid4()
    with pytest.raises(RuntimeError), clean.as_role("tia_strategy").begin() as connection:
        connection.execute(text("INSERT INTO tia.intents (intent_id, kind) VALUES (:i, 'trade')"), {"i": intent})
        producer.publish(f"intent-{intent}", {"intent_id": str(intent)}, connection=connection)
        raise RuntimeError("interruption avant validation")
    assert consumer.claim("w") == []
    with clean.engine.connect() as connection:
        assert (
            connection.execute(
                text("SELECT count(*) FROM tia.intents WHERE intent_id = :i"), {"i": intent}
            ).scalar_one()
            == 0
        )


def test_wrong_roles_cannot_consume_or_produce(clean: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    producer, _ = queues(clean, clock)
    producer.publish(key(), {"x": 1})
    intruder = PgQueue(clean.as_role("tia_exec"), "control.intents", clock, lease=LEASE)
    assert intruder.claim("intruder") == []  # invisible pour l'exécution
    assert producer.claim("self") == []  # le producteur ne consomme pas
    with pytest.raises(Exception, match="row-level security"):
        PgQueue(clean.as_role("tia_agent"), "exec.commands", clock).publish(key(), {"order": "x"})


def test_a_listener_is_woken_by_a_publication(clean: PgTestDatabase) -> None:
    producer, _ = queues(clean, FixedClock(NOW))
    with QueueListener(clean.as_role("tia_control")) as listener:
        producer.publish(key(), {"x": 1})
        assert listener.wait(5.0) == ["control.intents"]
        assert listener.wait(0.2) == []
