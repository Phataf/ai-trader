"""Découverte des symboles (classe d'actif, différences de catalogue). Les horodatages : ``test_mt5_timestamps.py``."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from tests.fake_broker_support import FX, GOLD, LOGIN, PASSWORD, SERVER, fx_info, fx_symbol, gold_symbol, make_broker
from tests.mt5_support import make_adapter
from traderia.core.contracts.enums import AssetClass
from traderia.mt5.discovery import classify_asset, diff_catalogues, read_catalogue

pytestmark = pytest.mark.unit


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
