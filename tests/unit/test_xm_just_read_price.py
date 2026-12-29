"""Le prix qu'on vient de lire, repris par la passe d'une entrée (ADR 0058, § 8). Rien d'autre ne le reprend."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from tests.unit.test_xm_prices import EUR, GBP, PASSING, Bench, failing
from traderia.core.ports import BrokerSymbolError
from traderia.mt5.errors import Mt5Error

pytestmark = pytest.mark.unit

SECOND = timedelta(seconds=1)
SOURCES = Path(__file__).resolve().parents[2] / "src" / "traderia"


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_a_price_read_less_than_a_second_ago_is_given_without_asking(bench: Bench) -> None:
    tick = bench.guard.last_tick(EUR)
    bench.time.now += 0.9
    assert bench.guard.just_read(EUR, SECOND) == tick and len(bench.asked) == 1


def test_a_second_later_it_is_given_no_more(bench: Bench) -> None:
    bench.guard.last_tick(EUR)
    bench.time.now += 1
    assert bench.guard.just_read(EUR, SECOND) is None


def test_its_age_counts_from_before_the_reading(bench: Bench) -> None:
    bench.quota_wait = 1.5
    bench.guard.last_tick(EUR)
    assert bench.guard.just_read(EUR, SECOND) is None


def test_a_symbol_never_read_has_none(bench: Bench) -> None:
    bench.guard.last_tick(EUR)
    assert bench.guard.just_read(GBP, SECOND) is None


def test_asking_for_the_last_price_always_reads(bench: Bench) -> None:
    bench.guard.last_tick(EUR)
    bench.guard.last_tick(EUR)
    assert len(bench.asked) == 2


def test_a_failed_reading_leaves_none(bench: Bench) -> None:
    bench.guard.last_tick(EUR)
    bench.failures[EUR] = BrokerSymbolError("aucun prix")
    with pytest.raises(BrokerSymbolError):
        bench.guard.last_tick(EUR)
    assert bench.guard.just_read(EUR, SECOND) is None


def test_a_paused_symbol_has_none(bench: Bench) -> None:
    """Deux symboles en pause arrêtent tous les prix, même celui qu'on vient de lire."""
    bench.guard.last_tick(EUR)
    for name in ("AAA", "BBB"):
        bench.failures[name] = failing(PASSING)
        with pytest.raises(Mt5Error):
            bench.guard.last_tick(name)
    assert bench.guard.paused(EUR) and bench.guard.just_read(EUR, SECOND) is None


def test_a_new_session_forgets_it_and_keeps_the_newest_hour(bench: Bench) -> None:
    bench.guard.last_tick(EUR)
    newest = bench.guard.newest_msc
    bench.guard.forget_prices()
    assert bench.guard.just_read(EUR, SECOND) is None and bench.guard.newest_msc == newest is not None


def test_only_the_facts_of_an_entry_take_it() -> None:
    """Une fermeture et un envoi lisent toujours le terminal."""
    users = {path.name for path in SOURCES.rglob("*.py") if "just_read(" in path.read_text(encoding="utf-8")}
    assert users == {"xm_prices.py", "xm_facts.py"}
