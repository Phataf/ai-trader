"""Aucune relecture n'attend sans fin derrière les autres : une entrée retenue par le quota finit par passer."""

from __future__ import annotations

from itertools import pairwise

import pytest

from tests.dispatch_support import closing, entry
from tests.unit.test_mt5_xm_settling import Bench, Broker, asked_in, broker
from traderia.core.ports import BrokerDisconnectedError
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.mt5.xm_settling import HELD_TOO_LONG

__all__ = ["broker"]  # la fixture du même banc

pytestmark = pytest.mark.unit

SECOND = 1
LIMIT = int(HELD_TOO_LONG.total_seconds())


def later(bench: Bench, seconds: int = SECOND) -> None:
    bench.now += seconds
    bench.clock.advance(seconds)


def test_three_closes_without_answer_never_hide_an_entry(broker: Broker) -> None:
    """Deux places par passage, un passage par seconde : les fermetures les prennent toutes. L'entrée passe au bout
    d'une minute, puis chaque minute ; chaque fermeture passe au moins une fois en trois passages."""
    opened, closes = entry(), [closing() for _ in range(3)]
    bench = Bench(opened, *closes)
    asked = []
    for _ in range(4 * LIMIT):
        asked.append(asked_in(bench, broker, places=2))
        later(bench)
    turns = [rank for rank, seen in enumerate(asked) if opened.comment in seen]
    assert turns[0] == LIMIT and len(turns) >= 2
    for rank in range(len(asked) - 2):
        assert {one.comment for one in closes} <= set().union(*asked[rank : rank + 3])


def test_one_entry_at_a_time_and_never_at_two_passes_in_a_row(broker: Broker) -> None:
    """Une seule place par passage : l'entrée la prend toute. Le passage suivant est donc aux fermetures."""
    entries, closes = [entry() for _ in range(3)], [closing() for _ in range(3)]
    bench = Bench(*entries, *closes)
    names = {one.comment for one in entries}
    asked = []
    for _ in range(3 * LIMIT):
        asked.append(asked_in(bench, broker, places=1) & names)
        later(bench)
    assert set().union(*asked) == names
    assert not any(before and after for before, after in pairwise(asked))


def test_an_entry_the_quota_stops_in_front_waits_a_whole_minute_again(broker: Broker) -> None:
    """Sa première lecture a passé, pas la seconde. Sans cette attente, elle userait une place un passage sur deux."""
    opened, closes = entry(), [closing() for _ in range(2)]
    bench = Bench(opened, *closes)
    broker.errors[opened.comment] = QuotaBusyError("historique")
    turns = []
    for rank in range(5 * LIMIT):
        if opened.comment in asked_in(bench, broker, places=2):
            turns.append(rank)
        later(bench)
    assert turns[0] == LIMIT and len(turns) >= 4
    assert all(after - before >= LIMIT for before, after in pairwise(turns))


def test_a_failed_entry_in_front_never_says_that_a_close_was_not_read(broker: Broker) -> None:
    opened, closes = entry(), [closing() for _ in range(2)]
    bench = Bench(opened, *closes)
    broker.errors[opened.comment] = BrokerDisconnectedError("liaison")
    assert opened.comment not in asked_in(bench, broker, places=2)
    later(bench, LIMIT)
    broker.places = 3
    broker.asked.clear()
    found = bench.outcomes.run()
    assert broker.asked[0].comment == opened.comment and len(broker.asked) == 3
    assert found.unread == frozenset() and [type(error) for error in found.failures] == [BrokerDisconnectedError]


def test_a_clock_gone_back_does_not_make_the_entry_wait_longer(broker: Broker) -> None:
    opened, closes = entry(), [closing() for _ in range(2)]
    bench = Bench(opened, *closes)
    assert opened.comment not in asked_in(bench, broker, places=2)
    bench.clock.advance(-3_600)
    assert opened.comment in asked_in(bench, broker, places=2)
