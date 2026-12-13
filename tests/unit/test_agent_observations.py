"""Fraîcheur, doublons et désaccords des enregistrements normalisés, sans anticipation."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from traderia.agent.intelligence.observations import (
    SeriesEquivalence,
    assess_series,
    compare_period,
    default_max_age,
    latest_known,
)
from traderia.core.contracts.financial import (
    FundamentalFact,
    MacroObservation,
    NormalizedProvenance,
    PositioningReport,
    SentimentReading,
)
from traderia.core.contracts.sources import LicenceRights, SourceItem
from traderia.core.ids import uuid7
from traderia.sources.dedup import cluster

pytestmark = pytest.mark.unit

T = datetime(2026, 12, 8, 12, tzinfo=UTC)
CPI = "fred:CPIAUCSL"
REVIEWED = date(2026, 12, 13)


def proof(available_at: datetime, source_id: str = "fred") -> NormalizedProvenance:
    return NormalizedProvenance(
        source_item_id=uuid7(),
        source_id=source_id,
        data_origin="SIMULATED",
        acquisition="SIMULATED",
        available_at=available_at,
        availability_basis="PROVIDER_CLAIM",
    )


def macro(value: str | None, *, period: date = date(2026, 10, 1), at: datetime = T, **other: Any) -> MacroObservation:
    fields: dict[str, Any] = {"series_id": CPI, "frequency": "MONTHLY"} | other
    source_id = fields.pop("source_id", "fred")
    number = None if value is None else Decimal(value)
    return MacroObservation(record_id=uuid7(), provenance=proof(at, source_id), period=period, value=number, **fields)


def test_only_the_latest_known_vintage_of_a_period_counts() -> None:
    first = macro("310.1", at=T - timedelta(days=20), vintage=date(2026, 11, 13))
    revised = macro("310.4", at=T, vintage=date(2026, 12, 4))
    before = latest_known([revised, first], T - timedelta(days=1))
    assert before.records == (first,) and before.repeated == 0  # la révision n'était pas encore connue
    after = latest_known([first, revised], T)
    assert after.records == (revised,) and after.repeated == 1


def test_an_old_vintage_collected_late_does_not_replace_the_newer_one() -> None:
    newer = macro("310.4", at=T - timedelta(days=4), vintage=date(2026, 12, 4))
    older_collected_late = macro("310.1", at=T, vintage=date(2026, 11, 13))
    assert latest_known([older_collected_late, newer], T).records == (newer,)


def test_two_different_values_of_the_same_rank_are_reported_not_chosen() -> None:
    same = latest_known([macro("1"), macro("1")], T)
    assert len(same.records) == 1 and same.repeated == 1 and same.ambiguous == ()
    different = latest_known([macro("1"), macro("2")], T)
    assert different.records == () and len(different.ambiguous[0]) == 2
    assert assess_series([macro("1"), macro("2")], T).status == "MISSING"


def test_a_withdrawn_value_is_missing_and_not_replaced_by_the_older_one() -> None:
    old = macro("310.1", at=T - timedelta(days=20), vintage=date(2026, 11, 13))
    withdrawn = macro(None, at=T, vintage=date(2026, 12, 4))
    assert assess_series([old, withdrawn], T - timedelta(days=1)).status == "FRESH"
    report = assess_series([old, withdrawn], T)
    assert report.status == "MISSING" and report.reason


def test_a_fresh_collection_of_an_old_period_is_still_stale() -> None:
    """Cœur du contrôle : une révision publiée aujourd'hui d'une vieille période ne rajeunit pas la série."""
    stopped = macro("300", period=date(2026, 3, 1), at=T, vintage=date(2026, 12, 4))
    assert assess_series([stopped], T).status == "STALE"
    assert assess_series([stopped, macro("310")], T).status == "FRESH"
    assert assess_series([macro("310")], T - timedelta(seconds=1)).status == "MISSING"  # pas encore disponible


def test_the_age_limit_is_exact_and_an_unknown_frequency_must_declare_one() -> None:
    start = datetime(2026, 10, 1, tzinfo=UTC)
    early = macro("1", at=start)
    limit = default_max_age(early)
    assert assess_series([early], start + limit).status == "FRESH"
    assert assess_series([early], start + limit + timedelta(seconds=1)).status == "STALE"
    other = macro("1", frequency="OTHER")
    with pytest.raises(ValueError, match="à déclarer"):
        assess_series([other], T)
    assert assess_series([other], T, max_age=timedelta(days=90)).status == "FRESH"


def test_two_series_are_never_assessed_as_one() -> None:
    with pytest.raises(ValueError, match="une seule série"):
        assess_series([macro("1"), macro("1", series_id="fred:GDPC1")], T)


def test_positions_facts_and_sentiment_follow_their_own_reference_date() -> None:
    release = datetime(2026, 12, 4, 20, 30, tzinfo=UTC)
    report = PositioningReport(
        record_id=uuid7(),
        provenance=proof(release, "cftc"),
        report_kind="COT_LEGACY_FUTURES",
        market_code="099741",
        market_name="EURO FX",
        as_of=date(2026, 12, 1),
        scheduled_release_at=release,
        open_interest=10,
        noncommercial_long=1,
        noncommercial_short=2,
        commercial_long=3,
        commercial_short=4,
    )
    assert assess_series([report], T).status == "FRESH"
    assert assess_series([report], T + timedelta(days=8)).status == "STALE"

    def fact(value: str, filed: date) -> FundamentalFact:
        return FundamentalFact(
            record_id=uuid7(),
            provenance=proof(datetime.combine(filed, datetime.max.time(), tzinfo=UTC), "sec"),
            cik="0000320193",
            entity_name="Example",
            taxonomy="us-gaap",
            concept="Revenues",
            unit="USD",
            period_start=date(2026, 7, 1),
            period_end=date(2026, 9, 30),
            value=Decimal(value),
            form="10-Q",
            accession="0000320193-26-000001",
            filed=filed,
        )

    original, restated = fact("100", date(2026, 10, 30)), fact("90", date(2026, 12, 1))
    assert latest_known([restated, original], T).records == (restated,)
    assert latest_known([restated, original], T - timedelta(days=10)).records == (original,)
    assert assess_series([original, restated], T).status == "FRESH"

    reading = SentimentReading(
        record_id=uuid7(), provenance=proof(T, "poll"), subject="EURUSD", measured_at=T, long_fraction=0.4
    )
    assert assess_series([reading], T + timedelta(hours=6)).status == "FRESH"
    assert assess_series([reading], T + timedelta(hours=7)).status == "STALE"


# --- désaccords -------------------------------------------------------------------------------------------------------

RELAY = "dbnomics:BLS/cu/CPI"
OCTOBER = date(2026, 10, 1)


def relay(value: str | None, **other: Any) -> MacroObservation:
    return macro(value, series_id=RELAY, source_id="dbnomics", **other)


def test_two_relays_of_one_producer_agree_without_being_two_proofs() -> None:
    same = SeriesEquivalence("us-cpi", {CPI: "BLS", RELAY: "BLS"}, 1, REVIEWED)
    result = compare_period([macro("310.1"), relay("310.10")], same, OCTOBER, T)
    assert result.status == "AGREED" and result.independent_producers == 1
    apart = SeriesEquivalence("us-cpi", {CPI: "BLS", RELAY: "OTHER"}, 1, REVIEWED)
    assert compare_period([macro("310.1"), relay("310.1")], apart, OCTOBER, T).independent_producers == 2


def test_a_disagreement_keeps_every_value() -> None:
    strict = SeriesEquivalence("us-cpi", {CPI: "BLS", RELAY: "BLS"}, 1, REVIEWED)
    rows = [macro("310.1"), relay("310.4")]
    result = compare_period(rows, strict, OCTOBER, T)
    assert result.status == "CONFLICTING" and set(result.records) == set(rows)
    loose = SeriesEquivalence("us-cpi", {CPI: "BLS", RELAY: "BLS"}, 1, REVIEWED, tolerance=Decimal("0.3"))
    assert compare_period(rows, loose, OCTOBER, T).status == "AGREED"
    assert compare_period([*rows, macro("311")], loose, OCTOBER, T).status == "CONFLICTING"  # source ambiguë


def test_one_value_is_single_and_none_is_missing() -> None:
    pair = SeriesEquivalence("us-cpi", {CPI: "BLS", RELAY: "BLS"}, 1, REVIEWED)
    assert compare_period([macro("1"), relay(None)], pair, OCTOBER, T).status == "SINGLE"
    assert compare_period([relay(None)], pair, OCTOBER, T).status == "MISSING"
    assert compare_period([macro("1")], pair, OCTOBER, T - timedelta(seconds=1)).status == "MISSING"
    unrelated = macro("1", series_id="fred:GDPC1")
    assert compare_period([unrelated], pair, OCTOBER, T).status == "MISSING"  # jamais deviné


def test_an_incoherent_equivalence_is_refused() -> None:
    with pytest.raises(ValueError, match="au moins deux"):
        SeriesEquivalence("x", {CPI: "BLS"}, 1, REVIEWED)
    with pytest.raises(ValueError, match="tolérance"):
        SeriesEquivalence("x", {CPI: "BLS", RELAY: "BLS"}, 1, REVIEWED, tolerance=Decimal("NaN"))
    pair = SeriesEquivalence("us-cpi", {CPI: "BLS", RELAY: "BLS"}, 1, REVIEWED)
    with pytest.raises(ValueError, match="unités"):
        compare_period([macro("1", unit="index"), relay("1", unit="percent")], pair, OCTOBER, T)


# --- actualités : deux chiffres contraires ne se confondent pas -------------------------------------------------------


def headline(title: str, source_id: str) -> SourceItem:
    return SourceItem(
        item_id=uuid7(),
        source_id=source_id,
        kind="NEWS",
        data_origin="SIMULATED",
        acquisition="SIMULATED",
        fetched_at=T,
        available_at=T,
        availability_basis="OBSERVED_FETCH",
        title=title,
        body=title,
        content_sha256=SourceItem.digest(title, title),
        rights=LicenceRights(automated_collection=True, storage=True, evidence="test", reviewed_on=date(2026, 12, 7)),
    )


def test_headlines_with_contradicting_figures_stay_apart() -> None:
    text = "US consumer prices rose {} percent in November from the month before, the Labor Department said"
    a, b = headline(text.format("0.3"), "wire-a"), headline(text.format("0.4"), "wire-b")
    assert len(cluster([a, b])) == 2
    c = headline(text.format("0.3") + " on Thursday", "wire-c")
    (story,) = cluster([a, c])
    assert story.independent_sources == 2
