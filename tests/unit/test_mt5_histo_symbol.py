"""HISTO-XM : symbole déclaré par compte, séance normale, caractéristiques du symbole et heure de cotation.

Preuves hors ligne, sur le module simulé : aucun terminal, valeurs inventées.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest

from tests.fake_broker_support import LOGIN
from tests.unit.test_mt5_histo_launch import M15, OFFSET, QUOTE_TIME, T0, Launch
from tests.unit.test_mt5_observation import config_a
from traderia.config import symbols
from traderia.core.ports import FixedClock
from traderia.mt5 import d12_launch as d12
from traderia.mt5 import histo_launch as histo

pytestmark = pytest.mark.unit

VALUES: dict[str, Any] = {
    "digits": 5,
    "point": 1e-05,
    "trade_contract_size": 100_000.0,
    "trade_tick_size": 1e-05,
    "volume_min": 0.01,
    "volume_max": 50.0,
    "volume_step": 0.001,
    "trade_stops_level": 0,
    "trade_freeze_level": 0,
    "trade_mode": 4,
    "trade_exemode": 2,
    "filling_mode": 2,
    "order_mode": 127,
    "trade_calc_mode": 0,
    "currency_base": "EUR",
    "currency_profit": "USD",
    "currency_margin": "EUR",
    "swap_mode": 1,
    "swap_long": -7.35,
    "swap_short": 2.4,
    "swap_rollover3days": 3,
    "trade_tick_value": 1.0,
    "margin_initial": 0.0,
    "margin_maintenance": 0.0,
    "visible": True,
}
WRITTEN: dict[str, Any] = VALUES | {
    "point": "0.00001",
    "trade_contract_size": "100000.0",
    "trade_tick_size": "0.00001",
    "volume_min": "0.01",
    "volume_max": "50.0",
    "volume_step": "0.001",
    "swap_long": "-7.35",
    "swap_short": "2.4",
    "trade_tick_value": "1.0",
    "margin_initial": "0.0",
    "margin_maintenance": "0.0",
}
PRICES: dict[str, float] = {
    "bid": 1.23457,
    "ask": 1.23467,
    "last": 1.23461,
    "bidhigh": 1.23499,
    "asklow": 1.23401,
    "session_open": 1.23411,
    "session_close": 1.23422,
    "session_price_settlement": 1.23433,
    "price_change": 0.98765,
}


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Launch:
    return Launch(tmp_path, monkeypatch, capsys)


def _symbol(**changes: Any) -> SimpleNamespace:
    fields = {"name": "EURUSD#", "time": QUOTE_TIME, "path": "Forex\\EURUSD#", **PRICES, **VALUES}
    return SimpleNamespace(**(fields | changes))


def _declare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str) -> None:
    path = tmp_path / "symbols.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setattr(symbols, "SYMBOLS_FILE", path)


def _declaration(account_ref: str, symbol: str) -> str:
    return (
        f'version: 1\naccounts:\n  {account_ref}:\n    "fx:EUR/USD":\n      symbol: "{symbol}"\n'
        '      observed_on: "2026-12-21"\n      evidence: "constat visuel de test"\n'
    )


# --- déclaration du symbole ------------------------------------------------------------------------------------------


def test_the_declaration_is_read_under_the_lock_and_before_the_package(
    launch: Launch,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[tuple[str, list[str]]] = []

    def note(what: str, action: Any) -> Any:
        def noted() -> Any:
            seen.append((what, list(launch.lock.calls)))
            return action()

        return noted

    monkeypatch.setattr(histo, "load_declared_symbols", note("declaration", symbols.load_declared_symbols))
    monkeypatch.setattr(histo, "load_official_module", note("package", lambda: launch.spy))
    assert launch.run()[0] == 0
    held = ["session", "create", "wait"]
    assert seen == [("declaration", held), ("package", held)]


def test_the_name_comes_from_the_declaration(
    launch: Launch,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare(tmp_path, monkeypatch, _declaration("xm-demo-a", "EURUSDx"))
    launch.module.symbol = _symbol(name="EURUSDx")
    assert launch.run()[0] == 0
    assert {asked[0] for asked in launch.module.asked_bars} == {"EURUSDx"}
    assert launch.manifest()["symbol"] == "EURUSDx"
    assert (launch.folder / "EURUSDx_M15.csv").is_file()


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (_declaration("xm-demo-b", "EURUSD#"), "SYMBOL_NOT_DECLARED"),
        (_declaration("xm-demo-a", "EURUSD#").replace("fx:EUR/USD", "fx:GBP/USD"), "SYMBOL_NOT_DECLARED"),
        (_declaration("xm-real-a", "EURUSD#"), "SYMBOL_DECLARATION_REFUSED"),
        (_declaration("xm-demo-a", "EURUSD #"), "SYMBOL_DECLARATION_REFUSED"),
        ("", "SYMBOL_DECLARATION_REFUSED"),
    ],
)
def test_a_missing_or_invalid_declaration_refuses_before_the_package(
    launch: Launch,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    text: str,
    reason: str,
) -> None:
    _declare(tmp_path, monkeypatch, text)
    report = launch.refused()
    assert (report["palier"], report["reasons"], report["data_origin"]) == (None, [reason], None)
    assert launch.module.calls == [] and launch.process_reads == 0 and not report["mt5_called"]


@pytest.mark.parametrize("name", ["EURUSD", "EURUSDm", "EURUSD.", "EURUSD##", "eurusd#", "EURUSD# ", None, 7])
def test_a_terminal_that_returns_another_name_refuses(launch: Launch, name: object) -> None:
    launch.module.symbol = _symbol(name=name)
    report = launch.refused()
    assert (report["palier"], report["reasons"]) == ("symbole", ["SYMBOL_NAME_MISMATCH"])
    assert launch.module.asked_bars == [] and "characteristics" not in report


# --- B et C : déclarés, jamais lus par HISTO-XM ----------------------------------------------------------------------


@pytest.mark.parametrize("refs", [("xm-demo-b",), ("xm-demo-c",), ("xm-demo-a", "xm-demo-b")])
def test_a_declared_b_or_c_is_refused_before_the_package(launch: Launch, refs: tuple[str, ...]) -> None:
    declared = symbols.load_declared_symbols()
    assert all(declared.name(ref, symbols.EUR_USD) == "EURUSD#" for ref in refs)  # déclarés, et pourtant refusés
    launch.write(
        *(
            config_a(
                account_ref=ref,
                secret_ref=f"{ref}.password",
                login=LOGIN + rank,
                terminal_path=f"C:\\TraderIA\\terminals\\{ref}\\terminal64.exe",
            )
            for rank, ref in enumerate(refs)
        )
    )
    report = launch.refused()
    assert (report["reasons"], report["data_origin"]) == (["ACCOUNTS_NOT_ONLY_A"], None)
    assert launch.module.calls == [] and launch.process_reads == 0 and not report["mt5_called"]


def test_a_refusal_gives_the_lock_back_and_a_session_on_a_can_follow(launch: Launch) -> None:
    launch.write(config_a(account_ref="xm-demo-b", secret_ref="xm-demo-b.password"))
    assert launch.refused()["reasons"] == ["ACCOUNTS_NOT_ONLY_A"]
    cycle = ["session", "create", "wait", "release", "close"]
    assert launch.lock.calls == cycle
    launch.write(config_a())
    assert launch.run()[0] == 0  # même processus : un verrou resté tenu refuserait
    assert launch.lock.calls == cycle * 2


@pytest.mark.parametrize("option", ["--account", "--account-ref", "--symbol"])
def test_no_argument_chooses_an_account_or_a_symbol(launch: Launch, option: str) -> None:
    with pytest.raises(SystemExit) as stopped:
        histo.main([option, "xm-demo-b", *OFFSET])
    assert stopped.value.code == 2
    assert launch.lock.calls == [] and launch.module.calls == []


# --- séance normale --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("server", "expected"),
    [
        ("2027-01-04 00:29:59", False),  # lundi
        ("2027-01-04 00:30:00", True),
        ("2027-01-06 12:00:00", True),
        ("2027-01-07 23:40:00", True),  # jeudi
        ("2027-01-07 23:40:01", False),
        ("2027-01-08 00:29:59", False),  # vendredi
        ("2027-01-08 19:55:00", True),
        ("2027-01-08 19:55:01", False),
        ("2027-01-09 12:00:00", False),  # samedi
        ("2027-01-10 12:00:00", False),
        ("2026-12-23 23:40:00", True),
        ("2026-12-24 12:00:00", False),
        ("2026-12-25 12:00:00", False),
        ("2026-12-28 12:00:00", True),
        ("2026-12-31 12:00:00", False),
        ("2027-01-01 12:00:00", False),
    ],
)
@pytest.mark.parametrize("offset", [7200, 0, -18_000])
def test_the_normal_session_is_told_in_server_time(server: str, expected: bool, offset: int) -> None:
    moment = datetime.fromisoformat(server).replace(tzinfo=UTC).timestamp() - offset
    assert histo.in_normal_session(datetime.fromtimestamp(moment, tz=UTC), offset) is expected


@pytest.mark.parametrize(
    "instant",
    [
        datetime(2026, 12, 23, 22, 30, tzinfo=UTC),  # déjà le 24/12 à l'heure du serveur
        datetime(2026, 12, 26, 10, 0, tzinfo=UTC),
        datetime(2026, 12, 28, 21, 40, 1, tzinfo=UTC),
    ],
)
def test_outside_the_session_nothing_is_touched(launch: Launch, instant: datetime) -> None:
    launch.clock = launch.module.clock = FixedClock(instant)
    report = launch.refused()
    assert (report["palier"], report["reasons"]) == (None, ["OUTSIDE_NORMAL_SESSION"])
    assert launch.lock.calls == [] and launch.module.calls == [] and launch.process_reads == 0


# --- caractéristiques du symbole -------------------------------------------------------------------------------------


def test_the_report_copies_the_closed_list_of_characteristics_and_no_price(launch: Launch) -> None:
    launch.module.symbol = _symbol()
    code, report = launch.run()
    assert (code, report["result"], report["symbol"]) == (0, "publié", "EURUSD#")
    assert report["characteristics"] == WRITTEN and len(WRITTEN) == 25
    texts = json.dumps(report) + json.dumps(launch.logs, default=str)
    texts += "".join(path.read_text("utf-8") for path in launch.folder.iterdir())
    for price in PRICES.values():
        assert str(price) not in texts
    assert "Forex" not in texts
    assert not {"characteristics", "characteristics_window_ms"} & set(launch.manifest())
    assert launch.module.calls.count("symbol_info") == 1


def test_the_closed_list_is_that_of_d12_and_four_more() -> None:
    extra = ("trade_tick_value", "margin_initial", "margin_maintenance", "visible")
    assert (*d12.SYMBOL_FIELDS, *extra) == histo.CHARACTERISTICS
    assert set(VALUES) == set(histo.CHARACTERISTICS)


def test_a_symbol_without_any_readable_characteristic_still_publishes_the_bars(launch: Launch) -> None:
    class Bare:
        name = "EURUSD#"
        digits = 5

        def __getattr__(self, asked: str) -> Any:
            raise ValueError(asked)

    launch.module.symbol = Bare()
    code, report = launch.run()
    assert (code, report["result"]) == (0, "publié")
    assert report["characteristics"] == dict.fromkeys(histo.CHARACTERISTICS) | {"digits": 5}
    assert launch.manifest()["quote_time_server"] is None
    assert {path.name for path in launch.folder.iterdir()} == {"manifest.json", "EURUSD#_M15.csv", "EURUSD#_M1.csv"}


@pytest.mark.parametrize("value", [float("nan"), float("inf"), object(), [1], b"1"])
def test_an_unusable_characteristic_is_null(launch: Launch, value: object) -> None:
    launch.module.symbol = _symbol(swap_long=value)
    code, report = launch.run()
    assert code == 0 and report["characteristics"] == WRITTEN | {"swap_long": None}


def test_a_refusal_of_the_bars_keeps_the_characteristics(launch: Launch) -> None:
    launch.module.symbol = _symbol()
    launch.module.bars[M15] = None
    report = launch.refused()
    assert (report["palier"], report["reasons"]) == ("barres", ["HISTORY_UNAVAILABLE"])
    assert report["characteristics"] == WRITTEN and len(report["characteristics_window_ms"]) == 2


# --- heure de cotation -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", [QUOTE_TIME, np.int64(QUOTE_TIME)], ids=["python", "numpy"])
def test_the_quote_time_is_copied_raw_with_its_window(
    launch: Launch, monkeypatch: pytest.MonkeyPatch, value: Any
) -> None:
    launch.module.symbol = _symbol(time=value)
    asked = launch.module.symbol_info

    def slow(symbol: str) -> Any:
        launch.clock.advance(0.5)
        return asked(symbol)

    monkeypatch.setattr(launch.module, "symbol_info", slow)
    _, report = launch.run()
    manifest = launch.manifest()
    begin = int(T0.timestamp()) * 1000
    assert manifest["quote_time_server"] == QUOTE_TIME and type(manifest["quote_time_server"]) is int
    assert manifest["quote_window_ms"] == report["characteristics_window_ms"] == [begin, begin + 500]
    assert manifest["files"][0]["window_ms"][0] == begin + 500  # la lecture des barres vient après


@pytest.mark.parametrize("value", [None, 0, -1, True, 1.5, "1766484000"])
def test_an_unusable_quote_time_is_null_and_never_blocks(launch: Launch, value: object) -> None:
    launch.module.symbol = _symbol(time=value)
    assert launch.run()[0] == 0
    assert launch.manifest()["quote_time_server"] is None


# --- source de prix --------------------------------------------------------------------------------------------------


def test_the_price_source_is_built_from_the_account_only() -> None:
    source = Path(histo.__file__).read_text("utf-8")
    assert source.count("-bid") == 1 and "xm-demo-bid" not in source and "sim-histo-bid" not in source
