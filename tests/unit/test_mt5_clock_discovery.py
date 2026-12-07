"""Horloge du serveur (décalage au quart d'heure, tick ancien rejeté, changement d'heure confirmé) et découverte des
symboles (classe d'actif, différences de catalogue)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tests.fake_broker_support import FX, GOLD, LOGIN, PASSWORD, SERVER, fx_info, fx_symbol, gold_symbol, make_broker
from tests.mt5_support import ACCOUNT_REF, make_adapter
from traderia.core.contracts.enums import AssetClass
from traderia.mt5.discovery import classify_asset, diff_catalogues, read_catalogue
from traderia.mt5.server_clock import ClockError, ServerClock

pytestmark = pytest.mark.unit

UTC_NOW = datetime(2027, 1, 4, 8, 0, tzinfo=UTC)


def server_msc(utc: datetime, offset: int, lag_seconds: float = 0) -> int:
    return round((utc.timestamp() + offset - lag_seconds) * 1000)


def test_offset_is_rounded_to_the_quarter_hour() -> None:
    clock = ServerClock(ACCOUNT_REF)
    obs = clock.observe(server_msc(UTC_NOW, 7200, lag_seconds=0.8), UTC_NOW)
    assert obs.accepted and obs.changed and clock.offset_seconds == 7200
    assert clock.to_utc(int(UTC_NOW.timestamp()) + 7200) == UTC_NOW
    assert clock.to_server(UTC_NOW) == int(UTC_NOW.timestamp()) + 7200
    sample = clock.sample(server_msc(UTC_NOW, 7200), UTC_NOW)
    assert sample.offset_seconds == 7200 and sample.account_ref == ACCOUNT_REF


def test_stale_tick_is_rejected() -> None:
    clock = ServerClock(ACCOUNT_REF)
    obs = clock.observe(server_msc(UTC_NOW, 7200, lag_seconds=400), UTC_NOW)  # marché fermé : tick ancien
    assert not obs.accepted and clock.offset_seconds is None
    with pytest.raises(ClockError):
        clock.to_utc(0)


def test_offset_change_needs_confirmation_and_is_dated() -> None:
    clock = ServerClock(ACCOUNT_REF, confirmations=2)
    clock.observe(server_msc(UTC_NOW, 7200), UTC_NOW)
    later = UTC_NOW + timedelta(days=80)
    first = clock.observe(server_msc(later, 10800), later)
    assert first.offset_seconds == 7200 and not first.changed  # une seule mesure ne suffit pas
    confirmed = clock.observe(server_msc(later + timedelta(minutes=1), 10800), later + timedelta(minutes=1))
    assert confirmed.changed and clock.offset_seconds == 10800
    before = int(UTC_NOW.timestamp()) + 7200
    after = int(later.timestamp()) + 10800 + 600
    assert clock.to_utc(before) == UTC_NOW  # heures antérieures : ancien décalage
    assert clock.to_utc(after) == later + timedelta(minutes=10)
    assert clock.to_utc_msc(after * 1000 + 500) == later + timedelta(minutes=10, milliseconds=500)


def test_naive_reception_time_is_refused() -> None:
    with pytest.raises(ClockError):
        ServerClock(ACCOUNT_REF).observe(1, datetime(2027, 1, 4))  # noqa: DTZ001 - cas refusé


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({}, AssetClass.FX_MAJOR),
        ({"currency_base": "EUR", "currency_profit": "GBP"}, AssetClass.FX_MINOR),
        ({"currency_base": "USD", "currency_profit": "TRY"}, AssetClass.FX_EXOTIC),
        ({"currency_base": "XAU"}, AssetClass.METAL),
        ({"currency_base": "BTC", "calc_mode_raw": 2}, AssetClass.CRYPTO),
        ({"path": "Energies\\OIL", "currency_base": "USD", "calc_mode_raw": 2}, AssetClass.ENERGY),
        ({"path": "Indices\\Cash", "currency_base": "USD", "calc_mode_raw": 2}, AssetClass.INDEX),
        ({"path": "Stocks\\US", "currency_base": "USD", "calc_mode_raw": 4}, AssetClass.STOCK),
        ({"path": "Other\\X", "currency_base": "USD", "currency_profit": "USD", "calc_mode_raw": 2}, AssetClass.OTHER),
    ],
)
def test_asset_classification(overrides: dict[str, object], expected: AssetClass) -> None:
    assert classify_asset(fx_info(**overrides)) is expected


def test_catalogue_is_read_dynamically_and_changes_are_reported() -> None:
    broker = make_broker(connect=False, symbols=(fx_symbol(), gold_symbol()))
    adapter, _, _ = make_adapter(broker)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    before = read_catalogue(adapter)
    assert set(before) == {FX, GOLD}
    broker.set_symbol(fx_symbol(volume_step=Decimal("0.1"), spread_points=99))
    after = read_catalogue(adapter)
    diff = diff_catalogues(before, after)
    assert [(c.symbol, c.field) for c in diff.changed] == [(FX, "volume_step")]  # le spread n'est pas une spécification
    removed = diff_catalogues(before, {FX: after[FX]})
    assert removed.removed == (GOLD,) and not removed.added
    assert diff_catalogues(before, before).empty
    assert diff_catalogues({}, {FX: replace(after[FX])}).added == (FX,)
    assert set(read_catalogue(adapter, [GOLD])) == {GOLD}
