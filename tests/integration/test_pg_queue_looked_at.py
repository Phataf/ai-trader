"""``PgQueue`` : regarder le premier message, puis réclamer celui-là et aucun autre (ADR 0058, § 8).

La file des intentions XM laisse une intention en place pendant que ses faits se lisent. ``first`` doit donc montrer
exactement ce que ``claim`` prendrait, sans rien prendre ; ``claim_this`` suit les mêmes conditions que ``claim``.
"""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from sqlalchemy import text

from tests.integration.test_pg_queues import LEASE, NOW, clean, key, queues
from tests.pg_support import PgTestDatabase
from traderia.core.ports import FixedClock
from traderia.storage.db.queues import LeaseLostError, Message, PgQueue

__all__ = ["clean"]  # la file vide de ``test_pg_queues.py``

pytestmark = pytest.mark.integration

EXPIRED = LEASE.total_seconds() + 1


def test_looking_takes_nothing_and_shows_what_a_claim_would_take(clean: PgTestDatabase) -> None:
    producer, consumer = queues(clean, FixedClock(NOW))
    assert consumer.first() is None
    first, second = key(), key()
    producer.publish(first, {"n": 1})
    producer.publish(second, {"n": 2})
    seen = [consumer.first() for _ in range(3)]
    assert {(one.dedup_key, one.body["n"]) for one in seen if one} == {(first, 1)} and None not in seen
    taken = consumer.claim("w")[0]
    assert seen[0] is not None and (taken.message_id, taken.attempts) == (seen[0].message_id, 1)
    after = consumer.first()
    assert after is not None and after.dedup_key == second


def test_a_message_put_off_or_held_is_not_shown(clean: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    producer, consumer = queues(clean, clock)
    producer.publish(key(), {"n": 1})
    held = consumer.claim("w")[0]
    assert consumer.first() is None  # bail en cours
    consumer.fail(held, "à plus tard", retry_after=timedelta(seconds=60))
    assert consumer.first() is None  # rendue, mais pas avant une minute
    clock.advance(60)
    again = consumer.first()
    assert again is not None and again.message_id == held.message_id


def test_a_message_whose_lease_has_expired_is_shown_again(clean: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    producer, consumer = queues(clean, clock)
    producer.publish(key(), {"n": 1})
    held = consumer.claim("w")[0]
    clock.advance(EXPIRED)
    seen = consumer.first()
    assert seen is not None and seen.message_id == held.message_id
    retaken = consumer.claim_this("other", seen.message_id)
    assert retaken is not None and (retaken.attempts, retaken.claimed_by) == (2, "other")
    with pytest.raises(LeaseLostError):
        consumer.ack(held)
    consumer.ack(retaken)


def test_a_message_at_its_last_attempt_is_buried_instead_of_shown(clean: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    producer, consumer = queues(clean, clock)
    dead = consumer.counts().get("dead", 0)
    producer.publish(key(), {"n": 1}, max_attempts=1)
    held = consumer.claim("w")[0]
    clock.advance(EXPIRED)
    assert consumer.claim_this("other", held.message_id) is None  # plus aucun essai permis
    producer.publish(following := key(), {"n": 2})
    seen = consumer.first()
    assert seen is not None and seen.dedup_key == following
    assert consumer.counts()["dead"] == dead + 1


def test_the_message_named_is_claimed_and_no_other(clean: PgTestDatabase) -> None:
    producer, consumer = queues(clean, FixedClock(NOW))
    first, second = key(), key()
    producer.publish(first, {"n": 1})
    named = producer.publish(second, {"n": 2}).message_id
    taken = consumer.claim_this("w", named)
    assert taken is not None
    assert (taken.message_id, taken.dedup_key, taken.body["n"], taken.attempts) == (named, second, 2, 1)
    assert (taken.claimed_by, taken.lease_until, taken.queue) == ("w", NOW + LEASE, "control.intents")
    left = consumer.first()
    assert left is not None and left.dedup_key == first
    consumer.ack(taken)


def unavailable(name: str, consumer: PgQueue, message_id: int) -> None:
    """Le message n'est plus à prendre."""
    message = consumer.claim_this("other", message_id)
    assert message is not None
    if name == "servi":
        consumer.ack(message)
    if name == "remis":
        consumer.fail(message, "à plus tard", retry_after=timedelta(seconds=60))


@pytest.mark.parametrize("name", ["tenu", "servi", "remis"])
def test_a_message_no_longer_to_take_gives_nothing(name: str, clean: PgTestDatabase) -> None:
    producer, consumer = queues(clean, FixedClock(NOW))
    named = producer.publish(key(), {"n": 1}).message_id
    producer.publish(key(), {"n": 2})
    unavailable(name, consumer, named)
    assert consumer.claim_this("w", named) is None
    left = consumer.first()
    assert left is not None and left.body["n"] == 2


def test_a_number_from_another_queue_is_never_claimed(clean: PgTestDatabase) -> None:
    """``tia_control`` lit plusieurs files : le numéro seul ne suffit pas."""
    clock = FixedClock(NOW)
    producer, consumer = queues(clean, clock)
    named = producer.publish(key(), {"n": 1}).message_id
    elsewhere = PgQueue(clean.as_role("tia_control"), "control.reports", clock, lease=LEASE)
    assert elsewhere.first() is None and elsewhere.claim_this("w", named) is None
    assert consumer.first() is not None


def test_a_message_held_by_another_program_is_never_waited_for(clean: PgTestDatabase) -> None:
    """La boucle ferme aussi des positions : elle ne peut pas attendre la fin de la transaction d'un autre."""
    producer, consumer = queues(clean, FixedClock(NOW))
    named = producer.publish(key(), {"n": 1}).message_id
    answers: list[Message | None] = []
    asking = threading.Thread(target=lambda: answers.append(consumer.claim_this("w", named)))
    with clean.as_role("tia_control").begin() as other:
        row = text("SELECT message_id FROM tia.queue_messages WHERE message_id = :id FOR UPDATE")
        assert other.execute(row, {"id": named}).scalar_one() == named
        asking.start()
        asking.join(timeout=20)
        while_held = list(answers)
    asking.join(timeout=60)
    assert while_held == [None]
    assert consumer.claim_this("w", named) is not None


def test_only_one_of_two_programs_claims_the_message(clean: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    producer, _ = queues(clean, clock)
    named = producer.publish(key(), {"n": 1}).message_id
    together = threading.Barrier(6)
    taken: list[Message | None] = []

    def worker(name: str) -> None:
        consumer = PgQueue(clean.as_role("tia_control"), "control.intents", clock, lease=LEASE)
        together.wait(timeout=30)
        taken.append(consumer.claim_this(name, named))

    threads = [threading.Thread(target=worker, args=(f"w{place}",)) for place in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert len(taken) == 6 and len([one for one in taken if one is not None]) == 1
