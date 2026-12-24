"""Paramètres d'un backtest tirés du rapport d'une lecture HISTO-XM (``docs/lab/backtest.md``, § 6) : ce que le rapport
donne, ce qu'il ne donne pas, et chaque refus. Rapports fictifs : l'étiquette XM_DEMO est construite ici pour éprouver
la règle de provenance, aucune valeur n'est une mesure du courtier.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from tests.unit.test_mt5_histo_launch import Launch
from tests.unit.test_mt5_histo_symbol import VALUES, WRITTEN
from traderia.core.contracts import DataOrigin
from traderia.lab.backtest import (
    InstrumentParameters,
    InstrumentParametersError,
    MeasuredXmCosts,
    Sourced,
    check_parameters_for_origin,
    declared,
    from_histo_report,
)
from traderia.lab.backtest.histo_report import REQUIRED_CHARACTERISTICS
from traderia.mt5 import histo_launch as histo

pytestmark = pytest.mark.unit

D = Decimal
XM = DataOrigin.XM_DEMO
WINDOW = [1_798_000_000_000, 1_798_000_000_500]  # 2026-12-23T04:26:40Z, instant fictif
REFUSED = InstrumentParametersError


def costs(**changes: object) -> MeasuredXmCosts:
    def value(amount: str) -> Sourced:
        return Sourced(value=D(amount), basis="XM_MEASURED_COSTS", reference="mesure fictive de test")

    values: dict[str, object] = {
        "account_ref": "xm-demo-a",
        "symbol": "EURUSD#",
        "margin_rate": value("0.01"),
        "spread_floor_points": value("12"),
        "commission_per_lot_per_side": value("0"),
        "rollover_utc_minute": value("1320"),
    }
    return MeasuredXmCosts.model_validate(values | changes)


class Reading:
    """Un rapport et son manifeste, écrits comme HISTO-XM les écrit ; chaque test change un seul point."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.manifest: dict[str, Any] = {
            "data_origin": XM.value,
            "symbol": "EURUSD#",
            "digits": 5,
            "account_ref": "xm-demo-a",
            "price_source": "xm-demo-a-bid",
        }
        self.report: dict[str, Any] = {
            "data_origin": XM.value,
            "result": "publié",
            "symbol": "EURUSD#",
            "digits": 5,
            "characteristics": dict(WRITTEN),
            "characteristics_window_ms": list(WINDOW),
        }

    def convert(
        self,
        measured: MeasuredXmCosts | None = None,
        assumptions: dict[str, Sourced] | None = None,
        *,
        digest: str | None = None,
    ) -> InstrumentParameters:
        manifest, report = self.folder / "manifest.json", self.folder / "histo-a.json"
        manifest.write_text(json.dumps(self.manifest), encoding="utf-8")
        cited = {"manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()}
        report.write_text(json.dumps(cited | self.report), encoding="utf-8")
        self.digest = hashlib.sha256(report.read_bytes()).hexdigest()
        return from_histo_report(
            report,
            manifest,
            costs() if measured is None else measured,
            report_sha256=self.digest if digest is None else digest,
            parameters_id="eurusd-xm-demo",
            version="1.0.0",
            account_currency="USD",
            execution_assumptions=assumptions or {"slippage_points": declared(5, "hypothèse prudente v1")},
        )


@pytest.fixture
def reading(tmp_path: Path) -> Reading:
    return Reading(tmp_path)


def test_the_report_gives_the_characteristics_and_the_measurements_give_the_costs(reading: Reading) -> None:
    found = reading.convert()
    assert (found.symbol, found.price_source, found.digits) == ("EURUSD#", "xm-demo-a-bid", 5)
    assert {name: item.value for name, item in found.sourced().items() if item.basis == "XM_SYMBOL_SPEC"} == {
        "point": D("0.00001"),
        "tick_size": D("0.00001"),
        "tick_value": D(1),
        "contract_size": D(100000),
        "volume_min": D("0.01"),
        "volume_max": D(50),
        "volume_step": D("0.001"),
        "stops_level_points": D(0),
        "swap_long_points": D("-7.35"),
        "swap_short_points": D("2.4"),
        "swap_triple_weekday": D(3),
    }
    measured = {name for name, item in found.sourced().items() if item.basis == "XM_MEASURED_COSTS"}
    assert measured == {"margin_rate", "spread_floor_points", "commission_per_lot_per_side", "rollover_utc_minute"}
    assert found.declared_fields() == ("slippage_points",)
    check_parameters_for_origin(found, XM, measured=costs())


def test_each_reference_names_the_symbol_the_account_the_time_and_the_report(reading: Reading) -> None:
    reference = reading.convert().tick_value.reference
    for part in ("EURUSD#", "xm-demo-a", "2026-12-23T04:26:40.500000+00:00", reading.digest):
        assert part in reference


# --- le rapport ------------------------------------------------------------------------------------------------------


def test_a_report_other_than_the_cited_one_is_refused(reading: Reading) -> None:
    with pytest.raises(REFUSED, match="empreinte du rapport"):
        reading.convert(digest="0" * 64)


def test_a_manifest_other_than_the_one_the_report_cites_is_refused(reading: Reading) -> None:
    reading.report["manifest_sha256"] = "0" * 64
    with pytest.raises(REFUSED, match="empreinte du manifeste"):
        reading.convert()


@pytest.mark.parametrize("where", ["report", "manifest"])
@pytest.mark.parametrize("origin", ["SIMULATED", "EXTERNAL_HISTORICAL", "XM_REAL", None])
def test_only_an_xm_demo_reading_gives_xm_characteristics(reading: Reading, where: str, origin: str | None) -> None:
    getattr(reading, where)["data_origin"] = origin
    with pytest.raises(REFUSED, match="provenance"):
        reading.convert()


def test_a_refused_reading_is_refused_even_with_its_characteristics(reading: Reading) -> None:
    reading.report["result"] = "refus"
    with pytest.raises(REFUSED, match="publié"):
        reading.convert()


@pytest.mark.parametrize("source", ["xm-demo-a", "xm-demo-a-ask", "xm-demo-b-bid", "ext-x-bid", None])
def test_the_price_source_is_the_bid_of_the_account_that_was_read(reading: Reading, source: str | None) -> None:
    reading.manifest["price_source"] = source
    with pytest.raises(REFUSED, match="source de prix"):
        reading.convert()


@pytest.mark.parametrize("account", ["sim-histo-a", "xm-real-a", "", None])
def test_the_account_is_a_demo_account(reading: Reading, account: str | None) -> None:
    reading.manifest |= {"account_ref": account, "price_source": f"{account}-bid"}
    with pytest.raises(REFUSED, match="compte"):
        reading.convert()


@pytest.mark.parametrize(("name", "value"), [("symbol", "EURUSD"), ("digits", 4)])
def test_the_report_and_its_manifest_agree(reading: Reading, name: str, value: object) -> None:
    reading.manifest[name] = value
    with pytest.raises(REFUSED, match=name):
        reading.convert()


@pytest.mark.parametrize("window", [None, [], [1], [2, 1], [0, 1], ["1", "2"], [True, 2], [1, 10**18]])
def test_a_reading_without_a_usable_time_is_refused(reading: Reading, window: object) -> None:
    reading.report["characteristics_window_ms"] = window
    with pytest.raises(REFUSED, match="heure du relevé"):
        reading.convert()


@pytest.mark.parametrize("content", [b"", b"[]", b"\xff\xfe", b'{"result": '])
def test_an_unreadable_report_is_refused(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "histo-a.json"
    path.write_bytes(content)
    with pytest.raises(REFUSED, match="illisible"):
        from_histo_report(
            path,
            path,
            costs(),
            report_sha256=hashlib.sha256(content).hexdigest(),
            parameters_id="eurusd-xm-demo",
            version="1.0.0",
            account_currency="USD",
        )


# --- les caractéristiques : jamais de valeur de remplacement ---------------------------------------------------------


@pytest.mark.parametrize("name", REQUIRED_CHARACTERISTICS)
@pytest.mark.parametrize("value", ["absent", None, True, "", "NaN", "Infinity", "abc", 0.5, []])
def test_an_unusable_characteristic_is_refused_by_name(reading: Reading, name: str, value: object) -> None:
    if value == "absent":
        del reading.report["characteristics"][name]
    else:
        reading.report["characteristics"][name] = value
    with pytest.raises(REFUSED, match=name):
        reading.convert()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        *((name, value) for name in ("point", "trade_tick_size", "trade_tick_value") for value in ("0.0", "-1.0")),
        *((name, "0.0") for name in ("trade_contract_size", "volume_min", "volume_max", "volume_step")),
        ("volume_min", "60.0"),  # au-dessus de volume_max
        ("trade_stops_level", -1),
        ("trade_stops_level", "1.5"),
        ("digits", 11),
        ("digits", 4),  # différent des décimales de la lecture
        ("swap_rollover3days", 7),
        ("swap_rollover3days", -1),
        ("swap_mode", 0),
        ("swap_mode", 2),
    ],
)
def test_a_characteristic_out_of_bounds_is_refused_by_name(reading: Reading, name: str, value: object) -> None:
    reading.report["characteristics"][name] = value
    with pytest.raises(REFUSED, match=name):
        reading.convert()


def test_the_required_characteristics_are_all_copied_by_the_reading() -> None:
    assert set(REQUIRED_CHARACTERISTICS) <= set(histo.CHARACTERISTICS)


# --- les coûts : un coût non mesuré reste inconnu, jamais nul --------------------------------------------------------


@pytest.mark.parametrize(
    "name", ["margin_rate", "spread_floor_points", "commission_per_lot_per_side", "rollover_utc_minute"]
)
def test_a_cost_that_was_not_measured_is_refused_never_taken_as_zero(reading: Reading, name: str) -> None:
    with pytest.raises(ValidationError, match=name):
        costs(**{name: None})
    values = costs().model_dump()
    del values[name]
    with pytest.raises(ValidationError, match=name):
        MeasuredXmCosts.model_validate(values)
    with pytest.raises(ValidationError, match="XM_MEASURED_COSTS"):
        costs(**{name: declared(0, "supposé")})
    with pytest.raises(REFUSED, match=name):
        reading.convert(None, {name: declared(0, "supposé")})


def test_an_unknown_slippage_is_refused(reading: Reading) -> None:
    with pytest.raises(REFUSED, match="jamais deviné"):
        reading.convert(None, {"liquidity_lots_per_fill": declared(1, "hypothèse prudente v1")})


@pytest.mark.parametrize(("name", "value"), [("account_ref", "xm-demo-b"), ("symbol", "EURUSD")])
def test_the_costs_of_another_account_or_symbol_are_refused(reading: Reading, name: str, value: str) -> None:
    with pytest.raises(REFUSED, match=value):
        reading.convert(costs(**{name: value}))


# --- du rapport écrit par la lecture jusqu'aux paramètres ------------------------------------------------------------


@pytest.mark.parametrize("official", [True, False], ids=["official", "simulated"])
def test_the_report_of_the_reading_itself_is_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], official: bool
) -> None:
    launch = Launch(tmp_path, monkeypatch, capsys)
    for name, value in VALUES.items():
        setattr(launch.module.symbol, name, value)
    monkeypatch.setattr(histo, "is_official_module", lambda _module: official)
    code, report = launch.run()
    assert code == 0
    path = tmp_path / "histo-a.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    def convert() -> InstrumentParameters:
        return from_histo_report(
            path,
            launch.folder / histo.MANIFEST_NAME,
            costs(),
            report_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            parameters_id="eurusd-xm-demo",
            version="1.0.0",
            account_currency="USD",
            execution_assumptions={"slippage_points": declared(5, "hypothèse prudente v1")},
        )

    if not official:
        with pytest.raises(REFUSED, match="provenance"):
            convert()
        return
    assert (convert().symbol, convert().price_source) == ("EURUSD#", "xm-demo-a-bid")
