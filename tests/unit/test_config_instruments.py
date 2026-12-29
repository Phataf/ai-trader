"""Instrument déclaré d'un symbole MT5 : comptes de démo (``config/demo/symbols.yaml``) et marché simulé
(``config/ops/simulation-market.yaml``). Jamais deviné, jamais facultatif, un seul nom par instrument."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from traderia.config import ConfigError, symbols
from traderia.config.simulation_market import load_simulation_market
from traderia.config.symbols import EUR_USD, load_declared_symbols

pytestmark = pytest.mark.unit

MARKET = Path(__file__).resolve().parents[2] / "config" / "ops" / "simulation-market.yaml"
SEEN = {"observed_on": "2026-12-21", "evidence": "constat visuel de test"}


def market(tmp_path: Path, *instruments: dict[str, Any]) -> Path:
    values = yaml.safe_load(MARKET.read_text(encoding="utf-8"))
    path = tmp_path / MARKET.name
    path.write_text(yaml.safe_dump({**values, "instruments": list(instruments)}), encoding="utf-8", newline="\n")
    return path


def one(**over: Any) -> dict[str, Any]:
    return {"symbol": "EURUSD", "point": "0.00001", "instrument": EUR_USD, **over}


# --- comptes de démo --------------------------------------------------------------------------------------------------


def test_the_demo_declaration_reads_from_the_symbol_to_the_instrument() -> None:
    declared = load_declared_symbols()
    accounts = ("xm-demo-a", "xm-demo-b", "xm-demo-c", "xm-demo-r")
    assert declared.by_symbol == {ref: {"EURUSD#": EUR_USD} for ref in accounts}


def test_one_symbol_for_two_instruments_of_an_account_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "symbols.yaml"
    monkeypatch.setattr(symbols, "SYMBOLS_FILE", path)

    def write(**accounts: dict[str, str]) -> None:
        body = {
            f"xm-demo-{ref}": {instrument: {"symbol": name, **SEEN} for instrument, name in names.items()}
            for ref, names in accounts.items()
        }
        path.write_text(yaml.safe_dump({"version": 1, "accounts": body}), encoding="utf-8", newline="\n")

    write(a={EUR_USD: "EURUSD#", "metal:XAU/USD": "GOLD#"}, b={"metal:XAU/USD": "EURUSD#"})  # deux comptes : permis
    assert load_declared_symbols().by_symbol["xm-demo-b"] == {"EURUSD#": "metal:XAU/USD"}
    write(a={EUR_USD: "EURUSD#", "metal:XAU/USD": "EURUSD#"})
    with pytest.raises(ConfigError):
        load_declared_symbols()


# --- marché simulé ----------------------------------------------------------------------------------------------------


def test_the_shipped_market_declares_the_instrument_of_its_symbol() -> None:
    assert load_simulation_market(MARKET).by_symbol == {"EURUSD": EUR_USD}


def test_a_complete_market_is_accepted(tmp_path: Path) -> None:
    """Témoin des refus qui suivent : la même déclaration, sans défaut."""
    second = one(symbol="GBPUSD", instrument="fx:GBP/USD")
    assert load_simulation_market(market(tmp_path, one(), second)).by_symbol == {
        "EURUSD": EUR_USD,
        "GBPUSD": "fx:GBP/USD",
    }


@pytest.mark.parametrize(
    "instruments",
    [
        ({"symbol": "EURUSD", "point": "0.00001"},),
        (one(instrument=None),),
        (one(instrument=""),),
        (one(instrument="EURUSD"),),
        (one(instrument="fx:EURUSD"),),
        (one(instrument="fx:eur/usd"),),
        (one(point="0"),),
        (one(), one()),
        (one(), one(instrument="fx:GBP/USD")),
        (one(), one(symbol="EURUSD#")),
    ],
    ids=[
        "absent",
        "null",
        "empty",
        "bare-name",
        "no-pair",
        "lower-case",
        "zero-point",
        "twice",
        "one-symbol-two-instruments",
        "one-instrument-two-symbols",
    ],
)
def test_a_market_without_exactly_one_instrument_per_symbol_is_refused(
    tmp_path: Path, instruments: tuple[dict[str, Any], ...]
) -> None:
    with pytest.raises(ConfigError):
        load_simulation_market(market(tmp_path, *instruments))
