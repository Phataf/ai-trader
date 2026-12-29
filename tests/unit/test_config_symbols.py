"""Symbole MT5 exact d'un instrument, déclaré par compte de démo (``config/demo/symbols.yaml``) : lecture stricte.

Le fichier livré ne déclare que des constats à l'œil du propriétaire ; aucun terminal n'est lu ici.
"""

from __future__ import annotations

import hashlib
import inspect
from pathlib import Path

import pytest

from traderia.config import ConfigError, symbols
from traderia.config.symbols import EUR_USD, load_declared_symbols

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "traderia"
VALID = """version: 1
accounts:
  xm-demo-a:
    "fx:EUR/USD":
      symbol: "EURUSD#"
      observed_on: "2026-12-21"
      evidence: "constat visuel de test"
"""


@pytest.fixture
def written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "symbols.yaml"
    monkeypatch.setattr(symbols, "SYMBOLS_FILE", path)
    return path


# --- fichier livré ---------------------------------------------------------------------------------------------------


def test_the_shipped_file_declares_a_b_c_and_r_and_no_other_account() -> None:
    declared = load_declared_symbols()
    assert set(declared.accounts) == {"xm-demo-a", "xm-demo-b", "xm-demo-c", "xm-demo-r"}
    for account_ref, instruments in declared.accounts.items():
        assert set(instruments) == {EUR_USD}
        assert declared.name(account_ref, EUR_USD) == "EURUSD#"
        assert instruments[EUR_USD].evidence.startswith("constat visuel")  # jamais une lecture du terminal


def test_an_undeclared_account_or_instrument_has_no_name() -> None:
    declared = load_declared_symbols()
    assert declared.name("xm-demo-lab", EUR_USD) is None
    assert declared.name("xm-demo-a", "fx:GBP/USD") is None


def test_the_file_is_fixed_and_no_parameter_changes_it() -> None:
    assert ROOT / "config" / "demo" / "symbols.yaml" == symbols.SYMBOLS_FILE
    assert not inspect.signature(load_declared_symbols).parameters


def test_the_digest_is_that_of_the_bytes_read(written: Path) -> None:
    written.write_bytes(VALID.encode())
    assert load_declared_symbols().sha256 == hashlib.sha256(VALID.encode()).hexdigest()


# --- refus -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("version: 1", "version: 2"),
        ("version: 1\n", ""),
        ("version: 1", "version: 1\nextra: 1"),
        ('      symbol: "EURUSD#"\n', '      symbol: "EURUSD#"\n      suffix: "#"\n'),
        ('      evidence: "constat visuel de test"\n', ""),
        ('evidence: "constat visuel de test"', 'evidence: ""'),
        ('"2026-12-21"', '"hier"'),
        ('"EURUSD#"', '"EURUSD #"'),
        ('"EURUSD#"', '" EURUSD#"'),
        ('"EURUSD#"', '""'),
        ('"fx:EUR/USD"', '"EURUSD"'),
        ('"fx:EUR/USD"', '"fx:eur/usd"'),
        ("xm-demo-a", "xm-real-a"),
        ("xm-demo-a", "sim-histo-a"),
        ("xm-demo-a", "xm-demo-A"),
        ('      symbol: "EURUSD#"\n', '      symbol: "EURUSD#"\n      symbol: "EURUSD"\n'),
    ],
)
def test_a_file_that_is_not_entirely_valid_is_refused(written: Path, old: str, new: str) -> None:
    text = VALID.replace(old, new)
    assert text != VALID
    written.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_declared_symbols()


@pytest.mark.parametrize(
    "repeated",
    ['  xm-demo-a:\n    "fx:EUR/USD": {symbol: "EURUSD", observed_on: "2026-12-21", evidence: "autre"}\n'],
)
def test_an_account_declared_twice_is_refused(written: Path, repeated: str) -> None:
    written.write_text(VALID + repeated, encoding="utf-8")
    with pytest.raises(ConfigError, match="double"):
        load_declared_symbols()


@pytest.mark.parametrize("content", [b"", b"version: 1\naccounts: {}\n", b"version: 1\naccounts: []\n", b"\xff\xfe"])
def test_an_empty_or_unreadable_file_is_refused(written: Path, content: bytes) -> None:
    written.write_bytes(content)
    with pytest.raises(ConfigError):
        load_declared_symbols()


def test_an_absent_file_is_refused_without_its_full_path(written: Path) -> None:
    with pytest.raises(ConfigError) as refused:
        load_declared_symbols()
    assert "symbols.yaml" in str(refused.value) and str(written.parent) not in str(refused.value)


# --- jamais de nom rapproché -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "module",
    ["config/symbols.py", "mt5/histo_launch.py", "lab/data/external/histo_xm.py"],
    ids=["loader", "read", "lab"],
)
def test_no_reader_of_the_declaration_normalizes_a_name(module: str) -> None:
    assert "normalize_symbol_name" not in (SRC / module).read_text(encoding="utf-8")
