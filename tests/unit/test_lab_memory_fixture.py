"""Fixtures ``SIMULATED`` du jalon 3.3 : à tout instant, rien de rendu ne repose sur une information postérieure."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta

import pytest

from tests.lab_backtest_support import SIM_SYMBOL
from tests.lab_memory_support import (
    DAY,
    EVERY,
    FIXTURE_TAG,
    H1,
    MOMENTS,
    LabMemory,
    fixture_id,
    simulated_bars,
    simulated_memory,
)
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import KnowledgeEntry, RegimeState
from traderia.core.ports import VISIBILITY_MARGIN, LabReadPort, LiveReadTooRecentError

MEMORY = simulated_memory()


def instants(memory: LabMemory) -> Iterator[datetime]:
    """Toutes les demi-heures, et chaque instant charnière à la microseconde près."""
    moment = memory.start
    while moment <= memory.end + DAY:
        yield moment
        moment += H1 / 2
    edges = [p.visible_from for p in (*memory.knowledge, *memory.regimes)]
    for edge in edges:
        yield from (edge - timedelta(microseconds=1), edge)


def read(memory: LabMemory, t: datetime, now: datetime | None = None) -> tuple[list[KnowledgeEntry], list[RegimeState]]:
    port: LabReadPort = memory.reader(now or t + VISIBILITY_MARGIN)
    known = sorted(port.knowledge_as_of(t).values(), key=lambda k: str(k.knowledge_id))
    return known, list(port.regime_states(t, scope="SYMBOL", timeframe="H1", symbol=SIM_SYMBOL))


def test_nothing_read_rests_on_later_information() -> None:
    seen: set[str] = set()
    for t in instants(MEMORY):
        known, regimes = read(MEMORY, t)
        for k in known:
            assert k.updated_at <= t and (k.evidence_data_until is None or k.evidence_data_until <= t)
            seen.add(k.status)
        for r in regimes:
            assert r.model_trained_until <= r.as_of <= r.available_at <= t < r.valid_until
            seen.add(r.regime or r.status)
    assert seen == {"HYPOTHESIS", "SUPPORTED", "DECAYED", "REFUTED", "calm", "agitated", "INSUFFICIENT_DATA"}


def test_another_future_changes_no_earlier_reading() -> None:
    bars = simulated_bars()
    cut = 150
    trapped = bars[:cut] + [
        b.model_copy(update={"open": b.open * 2, "high": b.high * 3, "low": b.low, "close": b.close * 2})
        for b in bars[cut:]
    ]
    changed = simulated_memory(trapped)
    limit = bars[cut].open_time_utc
    assert changed.regimes != MEMORY.regimes
    for t in instants(MEMORY):
        if t <= limit:
            assert read(changed, t) == read(MEMORY, t)


def test_a_replay_reads_what_the_live_read_saw() -> None:
    for t in (*MOMENTS.values(), MEMORY.start + 5 * DAY + H1):
        assert read(MEMORY, t) == read(MEMORY, t, now=MEMORY.end + 100 * DAY)


@pytest.mark.parametrize(
    ("name", "hidden", "shown"),
    [
        ("backdated", MOMENTS["backdated_updated"] + H1, MOMENTS["backdated_recorded"]),
        ("slow", MOMENTS["slow_recorded"], MOMENTS["slow_visible"]),
    ],
)
def test_late_rows_stay_hidden_until_they_are_visible(name: str, hidden: datetime, shown: datetime) -> None:
    key = fixture_id(f"knowledge:{name}")
    assert key not in {k.knowledge_id for k in read(MEMORY, hidden)[0]}
    assert key not in {k.knowledge_id for k in read(MEMORY, shown - timedelta(microseconds=1))[0]}
    assert key in {k.knowledge_id for k in read(MEMORY, shown)[0]}


def test_revisions_follow_one_another() -> None:
    key = fixture_id("knowledge:trend")
    for moment, status in (
        ("first_hypothesis", "HYPOTHESIS"),
        ("hypothesis_supported", "SUPPORTED"),
        ("hypothesis_decayed", "DECAYED"),
    ):
        found = {k.knowledge_id: k.status for k in read(MEMORY, MOMENTS[moment])[0]}
        assert found[key] == status


def test_an_expired_regime_is_absent_not_extended() -> None:
    """La fermeture de fin de semaine laisse expirer le dernier état : l'agent doit savoir qu'il ne sait pas."""
    opens = [b.open_time_utc for b in simulated_bars()]
    gap = next(i for i in range(1, len(opens)) if opens[i] - opens[i - 1] > DAY)
    assert read(MEMORY, opens[gap] - H1)[1] == []
    assert read(MEMORY, opens[gap - EVERY])[1] != []


def test_a_reading_inside_the_visibility_margin_is_refused() -> None:
    with pytest.raises(LiveReadTooRecentError):
        read(MEMORY, MEMORY.end, now=MEMORY.end)


def test_the_fixture_is_simulated_research_only() -> None:
    for k in (p.item for p in MEMORY.knowledge):
        assert k.data_origins == (DataOrigin.SIMULATED,) and k.claim != "MARKET" and FIXTURE_TAG in k.tags
    for r in (p.item for p in MEMORY.regimes):
        assert (r.data_origin, r.validation) == (DataOrigin.SIMULATED, "EXPERIMENTAL")
    for t in MOMENTS.values():
        assert MEMORY.reader(t + DAY).knowledge_as_of(t, claims=frozenset({"MARKET"})) == {}


def test_the_fixture_is_deterministic() -> None:
    assert simulated_memory() == MEMORY
