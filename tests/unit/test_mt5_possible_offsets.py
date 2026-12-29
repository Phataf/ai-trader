"""Les écarts que l'heure du serveur peut avoir (``TimestampNormalizer.possible_offsets``), pour juger un marché fermé :
vide tant que rien n'est confirmé ; un écart discordant s'ajoute jusqu'à sa confirmation (ADR 0055)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.mt5_support import ACCOUNT_REF
from traderia.mt5.timestamps import LiveTickEvidence, TimestampConvention, TimestampNormalizer, measure_offset

pytestmark = pytest.mark.unit

T0 = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)


def assess(clock: TimestampNormalizer, created: datetime, offset_seconds: int) -> None:
    seen = created + timedelta(seconds=0.1)
    evidence = LiveTickEvidence(
        raw_msc=round((created.timestamp() + offset_seconds) * 1000),
        not_before_utc=seen - timedelta(seconds=0.25),
        seen_at_utc=seen,
    )
    measurement = measure_offset(evidence)
    assert measurement is not None
    clock.assess(measurement)


def test_the_documented_convention_allows_only_utc() -> None:
    assert TimestampNormalizer(ACCOUNT_REF, TimestampConvention.UTC).possible_offsets() == {0}


def test_a_contradicted_convention_allows_nothing() -> None:
    clock = TimestampNormalizer(ACCOUNT_REF, TimestampConvention.UTC)
    assess(clock, T0, 7200)
    assert clock.possible_offsets() == frozenset()


def test_a_server_offset_is_possible_only_once_confirmed_and_a_rival_stays_possible() -> None:
    clock = TimestampNormalizer(ACCOUNT_REF, TimestampConvention.SERVER_LOCAL)
    assert clock.possible_offsets() == frozenset()
    assess(clock, T0, 7200)
    assert clock.possible_offsets() == frozenset()
    assess(clock, T0 + timedelta(minutes=1), 7200)
    assert clock.possible_offsets() == {7200}
    summer = T0 + timedelta(days=5)
    assess(clock, summer, 10800)
    assert clock.possible_offsets() == {7200, 10800}
    assess(clock, summer + timedelta(minutes=1), 10800)
    assert clock.possible_offsets() == {10800}
