"""Normalisation des horodatages : convention UTC documentée sans double conversion, valeurs brutes conservées, mesure
seulement sur tick vivant (jamais sur une cotation ancienne), contradiction bloquante, heure d'été sous SERVER_LOCAL."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.mt5_support import ACCOUNT_REF
from traderia.mt5.timestamps import (
    DOCUMENTED_CONVENTION,
    ClockError,
    LiveTickEvidence,
    LiveTickProbe,
    ProbeStatus,
    TimestampConvention,
    TimestampNormalizer,
    measure_offset,
)

pytestmark = pytest.mark.unit

T0 = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)


def msc(utc: datetime, offset_seconds: int = 0) -> int:
    return round((utc.timestamp() + offset_seconds) * 1000)


def live(created: datetime, offset_seconds: int = 0, *, poll_gap: float = 0.25) -> LiveTickEvidence:
    """Tick créé à ``created`` (UTC), vu au relevé suivant ; le relevé précédent ne l'avait pas."""
    seen = created + timedelta(seconds=0.1)
    return LiveTickEvidence(
        raw_msc=msc(created, offset_seconds),
        not_before_utc=seen - timedelta(seconds=poll_gap),
        seen_at_utc=seen,
    )


def test_documented_convention_is_utc_and_applies_no_conversion() -> None:
    assert DOCUMENTED_CONVENTION is TimestampConvention.UTC
    clock = TimestampNormalizer(ACCOUNT_REF, TimestampConvention.UTC)
    raw = msc(T0) + 123
    stamped = clock.stamp(raw, received_at_utc=T0 + timedelta(seconds=1))
    assert stamped.raw_msc == raw  # valeur brute conservée
    assert stamped.utc == T0 + timedelta(milliseconds=123)  # aucune double conversion
    assert stamped.received_at_utc == T0 + timedelta(seconds=1)
    assert stamped.convention is TimestampConvention.UTC
    assert clock.to_utc(int(T0.timestamp())) == T0
    assert clock.to_raw(T0) == int(T0.timestamp())  # bornes en entiers, jamais un datetime naïf


def test_naive_times_are_refused() -> None:
    clock = TimestampNormalizer(ACCOUNT_REF, TimestampConvention.UTC)
    naive = datetime(2027, 3, 10, 9, 0)  # noqa: DTZ001 - cas refusé
    with pytest.raises(ClockError):
        clock.to_raw(naive)
    with pytest.raises(ClockError):
        clock.stamp(1, received_at_utc=naive)
    with pytest.raises(ClockError):
        LiveTickProbe().poll(1, naive)


def test_probe_needs_a_new_tick_between_two_polls() -> None:
    probe = LiveTickProbe()
    raw = msc(T0)
    assert probe.poll(raw, T0) is None  # premier relevé : aucune borne inférieure
    assert probe.poll(raw, T0 + timedelta(seconds=1)) is None  # tick inchangé (marché fermé, symbole inactif)
    assert probe.poll(raw - 5, T0 + timedelta(seconds=2)) is None  # valeur qui recule : rien
    evidence = probe.poll(raw + 2500, T0 + timedelta(seconds=3))
    assert evidence is not None
    assert evidence.not_before_utc == T0 + timedelta(seconds=2) and evidence.seen_at_utc == T0 + timedelta(seconds=3)


def test_stale_quote_never_yields_an_offset() -> None:
    """Marché fermé : la cotation date de vendredi ; aucun relevé ne la voit apparaître, donc aucune mesure."""
    friday_close = datetime(2027, 3, 5, 21, 59, 58, tzinfo=UTC)
    probe = LiveTickProbe()
    for minutes in range(0, 600, 5):
        assert probe.poll(msc(friday_close), T0 + timedelta(minutes=minutes)) is None


def test_wide_arrival_window_is_too_imprecise() -> None:
    assert measure_offset(live(T0, poll_gap=30.0)) is None


def test_live_tick_confirms_the_utc_convention() -> None:
    clock = TimestampNormalizer(ACCOUNT_REF, TimestampConvention.UTC)
    measurement = measure_offset(live(T0))
    assert measurement is not None and measurement.low_seconds <= 0 <= measurement.high_seconds
    result = clock.assess(measurement)
    assert result.status is ProbeStatus.CONSISTENT and result.measured_offset_seconds == 0
    sample = clock.sample(measurement, result)
    assert sample.offset_seconds == 0 and sample.account_ref == ACCOUNT_REF


def test_contradiction_blocks_normalisation_without_switching_convention() -> None:
    clock = TimestampNormalizer(ACCOUNT_REF, TimestampConvention.UTC)
    measurement = measure_offset(live(T0, offset_seconds=7200))  # valeurs en heure murale du serveur (UTC+2)
    assert measurement is not None
    result = clock.assess(measurement)
    assert result.status is ProbeStatus.CONTRADICTED and result.measured_offset_seconds == 7200
    assert clock.convention is TimestampConvention.UTC and clock.contradiction == result
    with pytest.raises(ClockError):
        clock.to_utc_msc(msc(T0))
    with pytest.raises(ClockError):
        clock.to_raw(T0)
    consistent = measure_offset(live(T0 + timedelta(minutes=1)))
    assert consistent is not None
    clock.assess(consistent)
    with pytest.raises(ClockError):  # une mesure concordante ultérieure ne lève pas le blocage
        clock.to_utc(int(T0.timestamp()))


def test_incoherent_measurement_is_inconclusive() -> None:
    clock = TimestampNormalizer(ACCOUNT_REF, TimestampConvention.UTC, tolerance_seconds=60)
    measurement = measure_offset(live(T0, offset_seconds=450))  # entre deux quarts d'heure : incohérent
    assert measurement is not None
    result = clock.assess(measurement)
    assert result.status is ProbeStatus.INCONCLUSIVE and result.measured_offset_seconds is None
    assert clock.contradiction is None
    with pytest.raises(ClockError):
        clock.sample(measurement, result)


def test_server_local_convention_tracks_a_confirmed_dst_change() -> None:
    clock = TimestampNormalizer(ACCOUNT_REF, TimestampConvention.SERVER_LOCAL, confirmations=2)
    with pytest.raises(ClockError):
        clock.to_utc(0)  # décalage inconnu tant qu'aucune mesure vivante
    winter = measure_offset(live(T0, offset_seconds=7200))
    assert winter is not None
    assert clock.assess(winter).status is ProbeStatus.INCONCLUSIVE  # le premier écart aussi demande deux mesures
    winter_again = measure_offset(live(T0 + timedelta(minutes=1), offset_seconds=7200))
    assert winter_again is not None
    assert clock.assess(winter_again).changed
    summer_day = T0 + timedelta(days=5)
    first = measure_offset(live(summer_day, offset_seconds=10800))
    assert first is not None
    assert clock.assess(first).status is ProbeStatus.INCONCLUSIVE  # une seule mesure ne suffit pas
    second = measure_offset(live(summer_day + timedelta(minutes=1), offset_seconds=10800))
    assert second is not None
    assert clock.assess(second).changed
    assert [c.offset_seconds for c in clock.history] == [7200, 10800]
    assert clock.to_utc(int(T0.timestamp()) + 7200) == T0  # heures antérieures : ancien décalage
    later = summer_day + timedelta(minutes=10)
    assert clock.to_utc_msc(msc(later, 10800) + 500) == later + timedelta(milliseconds=500)
    assert clock.to_raw(later) == int(later.timestamp()) + 10800


def test_invalid_parameters_are_refused() -> None:
    with pytest.raises(ValueError, match="confirmation"):
        TimestampNormalizer(ACCOUNT_REF, TimestampConvention.UTC, confirmations=0)
    with pytest.raises(ClockError):
        LiveTickEvidence(raw_msc=1, not_before_utc=T0, seen_at_utc=T0)
