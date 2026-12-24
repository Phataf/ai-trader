"""Lecture unique HISTO-XM de l'historique de barres EURUSD#, sur le module simulé : preuves hors ligne.

Aucun terminal, aucune connexion, aucun processus réel ; les barres sont inventées et la racine de sortie est un dossier
temporaire. Ce que ces tests ne prouvent pas : le nombre de barres que le vrai terminal rend, ni l'échelle réelle des
heures du serveur XM.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import structlog
import yaml

from tests.fake_broker_support import LOGIN, SERVER, account, make_broker, quote
from tests.mt5_support import FakeTime
from tests.read_lock_support import ScriptedKernel, fresh_name
from tests.unit.test_mt5_d12_launch import FORBIDDEN, Limiter
from tests.unit.test_mt5_observation import FOLDER, Machine, Module, config_a
from traderia.core.contracts.enums import DataOrigin, RequestCategory
from traderia.core.ports import FixedClock
from traderia.mt5 import d12_launch as d12
from traderia.mt5 import histo_launch as histo
from traderia.mt5 import read_lock
from traderia.mt5.host import HostUnreadableError
from traderia.mt5.official import OfficialModuleUnavailableError
from traderia.mt5.process_lines import ProcessLine

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
COMPLIANCE = ROOT / "config" / "compliance.yaml"
T0 = datetime(2026, 12, 23, 10, 0, tzinfo=UTC)
START = int(datetime(2026, 12, 21, tzinfo=UTC).timestamp())  # lundi 00:00, lue comme une heure du serveur
QUOTE_TIME = int(T0.timestamp()) + 7200 - 3  # dernière cotation : trois secondes plus tôt, à l'heure du serveur
OWN_PID = 7000
M1, M15 = 1, 15
OFFSET = ("--server-utc-offset-seconds", "7200", "--server-offset-measured-at", "2026-12-21T20:01:30Z")
MANIFEST_KEYS = {
    "manifest_version",
    "module",
    "module_version",
    "data_origin",
    "symbol",
    "digits",
    "result",
    "account_ref",
    "price_source",
    "forming_bar_excluded",
    "server_utc_offset_seconds",
    "server_offset_measured_at",
    "quote_time_server",
    "quote_window_ms",
    "files",
}
FILE_KEYS = {"timeframe", "path", "sha256", "requested", "returned", "first_bar", "last_bar", "window_ms"}
CSV_M15 = (
    b"datetime,open,high,low,close,tick_volume,spread,real_volume\n"
    b"2026-12-21 00:00:00,1.10000,1.10020,1.09990,1.10010,5,17,0\n"
    b"2026-12-21 00:15:00,1.10010,1.10030,1.10000,1.10020,6,17,0\n"
    b"2026-12-21 00:30:00,1.10020,1.10040,1.10010,1.10030,7,17,0\n"
)


def rows(step: int, count: int = 3) -> list[dict[str, Any]]:
    """Barres inventées : prix à 5 décimales, volumes et spread entiers."""
    return [
        {
            "time": START + rank * step,
            "open": round(1.1 + rank / 10_000, 5),
            "high": round(1.1002 + rank / 10_000, 5),
            "low": round(1.0999 + rank / 10_000, 5),
            "close": round(1.1001 + rank / 10_000, 5),
            "tick_volume": 5 + rank,
            "spread": 17,
            "real_volume": 0,
        }
        for rank in range(count)
    ]


class HistoModule(Module):
    """Module simulé de HISTO-XM : note chaque demande de barres et fait avancer l'horloge du poste pendant l'appel."""

    clock: FixedClock
    symbol: Any
    bars: dict[int, Any]
    asked_bars: list[tuple[object, ...]]
    during_bars: Callable[[], None] | None = None

    def symbol_info(self, symbol: str) -> Any:
        self._enter("symbol_info")
        self.calls.append("symbol_info")
        return self.symbol

    def copy_rates_from_pos(self, symbol: str, timeframe: int, start: int, count: int) -> Any:
        self._enter("copy_rates_from_pos")
        self.calls.append("copy_rates_from_pos")
        self.asked_bars.append((symbol, timeframe, start, count))
        self.clock.advance(0.25)
        if self.during_bars is not None:
            self.during_bars()
        found = self.bars[timeframe]
        if found is None:
            self._set_error(-2, "history not ready")
        return found

    def last_error(self) -> tuple[int, str]:
        self.calls.append("last_error")
        return super().last_error()


class Spy:
    """Note chaque nom demandé au module."""

    def __init__(self, module: HistoModule) -> None:
        self.module = module
        self.asked: set[str] = set()

    def __getattr__(self, name: str) -> Any:
        self.asked.add(name)
        return getattr(self.module, name)


class Launch:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        self.capsys = capsys
        self.log: list[str] = []
        fake = make_broker(connect=False, account=account(), algo_trading_enabled=False)
        quote(fake, "1.10000", "1.10010")
        self.clock = FixedClock(T0)
        self.module = HistoModule(fake)
        self.module.terminal = {"tradeapi_disabled": True, "dlls_allowed": False, "path": FOLDER, "data_path": FOLDER}
        self.module.gone = frozenset()
        self.module.clock = self.clock
        self.module.symbol = SimpleNamespace(
            name="EURUSD#", digits=5, bid=1.23457, ask=1.23467, visible=True, time=QUOTE_TIME
        )
        self.module.bars = {M15: rows(900), M1: rows(60, 4)}
        self.module.asked_bars = []
        self.module.launched = lambda: self.log.append("initialize")
        self.spy = Spy(self.module)
        self.machine = Machine()
        self.time = FakeTime()
        self.limiter = Limiter(self.time, self.log)
        self.processes: list[ProcessLine] = []
        self.process_reads = 0
        self.elevated = False
        self.root = tmp_path.resolve() / "sortie" / "histo"
        self.accounts = tmp_path / "accounts.yaml"
        self.write(config_a())
        self.logs: list[Any] = []

        def processes() -> tuple[ProcessLine, ...]:
            self.process_reads += 1
            self.log.append("processes")
            return tuple(self.processes)

        monkeypatch.setattr(histo, "ROOT", self.root)
        monkeypatch.setattr(histo, "load_official_module", lambda: self.spy)
        monkeypatch.setattr(histo, "local_machine", lambda: self.machine)
        monkeypatch.setattr(histo, "local_processes", processes)
        monkeypatch.setattr(histo, "console_elevated", lambda: self.elevated)
        monkeypatch.setattr(histo, "own_pid", lambda: OWN_PID)
        monkeypatch.setattr(histo, "build_limiter", lambda _: self.limiter)
        monkeypatch.setattr(histo, "_clock", lambda: self.clock)
        self.lock = ScriptedKernel()
        monkeypatch.setattr(read_lock, "READ_LOCK_NAME", fresh_name())
        monkeypatch.setattr(read_lock, "_kernel", lambda: self.lock)

    @property
    def folder(self) -> Path:
        return self.root / "2026-12-23"

    def write(self, *configs: Any) -> None:
        entries = [c.model_dump(mode="json") for c in configs]
        self.accounts.write_text(yaml.safe_dump({"accounts": entries}), encoding="utf-8")

    def run(self, *offset: str) -> tuple[int, dict[str, Any]]:
        self.capsys.readouterr()
        with structlog.testing.capture_logs() as self.logs:
            code = histo.main(
                ["--accounts", str(self.accounts), "--compliance", str(COMPLIANCE), *(offset if offset else OFFSET)]
            )
        captured = self.capsys.readouterr()
        output = captured.out + captured.err + json.dumps(self.logs, default=str)
        for secret in (str(LOGIN), SERVER, "1.10", "1.23457"):  # ni compte, ni serveur, ni aucun prix
            assert secret not in output
        return code, json.loads(captured.out)

    def refused(self, *offset: str) -> dict[str, Any]:
        """Refus : code 1, aucun fichier, aucun dossier."""
        code, report = self.run(*offset)
        assert (code, report["result"]) == (1, "refus")
        assert not self.root.exists()
        return report

    def manifest(self) -> dict[str, Any]:
        found: dict[str, Any] = json.loads((self.folder / "manifest.json").read_text("utf-8"))
        return found


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Launch:
    return Launch(tmp_path, monkeypatch, capsys)


def _line(pid: int, image: str, line: str | None) -> ProcessLine:
    return ProcessLine(pid=pid, image=f"C:\\Windows\\System32\\{image}", command_line=line)


# --- 1 à 3 : liste blanche, un appel par unité, débits ---------------------------------------------------------------


def test_the_reading_calls_only_the_whitelist_and_publishes(launch: Launch) -> None:
    code, report = launch.run()
    assert (code, report["result"]) == (0, "publié")
    assert launch.spy.asked - {"__version__"} <= set(histo.MT5_FUNCTIONS)
    assert [c for c in launch.module.calls if c in {"symbol_info", "copy_rates_from_pos", "shutdown"}] == [
        "symbol_info",
        "copy_rates_from_pos",
        "copy_rates_from_pos",
        "shutdown",
    ]


def test_the_whitelist_is_closed() -> None:
    assert histo.MT5_FUNCTIONS == (
        "initialize",
        "last_error",
        "terminal_info",
        "account_info",
        "symbol_info",
        "copy_rates_from_pos",
        "shutdown",
    )


@pytest.mark.parametrize("name", [*FORBIDDEN, "symbol_info_tick", "login", "copy_rates_from"])
def test_a_forbidden_function_never_reaches_the_module(name: str) -> None:
    class Loud:
        def __getattr__(self, asked: str) -> Any:
            raise AssertionError(asked)

    with pytest.raises(d12.ForbiddenCallError):
        getattr(histo.Gate(Loud()), name)("EURUSD")


def test_one_call_per_unit_from_position_one_and_never_a_second_try(launch: Launch) -> None:
    launch.run()  # le terminal rend 3 et 4 barres sur 99 999 : aucune relance
    assert launch.module.asked_bars == [("EURUSD#", M15, 1, 99_999), ("EURUSD#", M1, 1, 99_999)]


def test_each_unit_stays_within_the_default_chart_limit() -> None:
    """Depuis la position 1, 99 999 barres vont jusqu'à la position 99 999 : 100 000 barres de l'historique au plus,
    barre en formation comprise, soit la valeur par défaut de « Max bars in chart », qui n'est pas modifiée
    (H-HISTO-01). Une barre de plus la dépasserait."""
    assert histo.UNITS == (("M15", 99_999), ("M1", 99_999))
    assert histo.FIRST_POSITION + max(count for _, count in histo.UNITS) == histo.DEFAULT_MAX_BARS_IN_CHART
    assert histo.DEFAULT_MAX_BARS_IN_CHART == 100_000


def test_each_bar_call_goes_through_the_history_category(launch: Launch) -> None:
    launch.run()
    assert [found for found in launch.limiter.asked if found[0] is RequestCategory.HISTORY] == [
        (RequestCategory.HISTORY, None)
    ] * 2
    assert all(category in {RequestCategory.INFO, RequestCategory.HISTORY} for category, _ in launch.limiter.asked)


def test_a_rate_overrun_is_a_named_refusal_without_wait_or_call(
    launch: Launch, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[int] = []

    def overrun(category: RequestCategory, symbol: str | None = None, *, for_exit: bool = False) -> float:
        waits.append(len(launch.time.sleeps))
        return 5.0

    monkeypatch.setattr(launch.limiter, "wait_seconds", overrun)
    report = launch.refused()
    assert (report["palier"], report["reasons"]) == ("barres", ["HISTORY_RATE_EXCEEDED"])
    assert launch.module.asked_bars == []
    assert waits == [len(launch.time.sleeps)]  # un seul constat, aucune attente ensuite
    assert launch.module.calls[-1] == "shutdown"


# --- 4 : racine de sortie --------------------------------------------------------------------------------------------


def test_the_production_root_is_fixed_and_no_option_changes_it() -> None:
    source = Path(histo.__file__).read_text("utf-8")
    assert 'ROOT: Final = Path("C:/TraderIA/histo")' in source
    assert "--root" not in source and "--output" not in source


def test_an_existing_folder_refuses_before_any_call(launch: Launch) -> None:
    launch.folder.mkdir(parents=True)
    code, report = launch.run()
    assert (code, report["reasons"], report["mt5_called"]) == (1, ["DESTINATION_EXISTS"], False)
    assert list(launch.folder.iterdir()) == [] and launch.module.calls == []


def test_a_folder_inside_a_git_tree_refuses(launch: Launch, tmp_path: Path) -> None:
    (tmp_path / ".git").write_text("gitdir: ailleurs\n", encoding="utf-8")
    report = launch.refused()
    assert (report["reasons"], report["mt5_called"]) == (["DESTINATION_IN_REPOSITORY"], False)


def test_a_root_that_resolves_elsewhere_refuses(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Lien ou jonction : le chemin résolu sort de la racine écrite dans le code."""
    real = Path.resolve

    def resolved(self: Path, strict: bool = False) -> Path:
        found = real(self, strict)
        return found.parents[1] / "ailleurs" / found.name if found == launch.folder else found

    monkeypatch.setattr(Path, "resolve", resolved)
    report = launch.refused()
    assert (report["reasons"], report["mt5_called"]) == (["DESTINATION_OUTSIDE_ROOT"], False)


def test_a_folder_created_during_the_reading_is_never_filled(launch: Launch) -> None:
    launch.module.during_bars = lambda: launch.folder.mkdir(parents=True, exist_ok=True)
    code, report = launch.run()
    assert (code, report["palier"], report["reasons"]) == (1, "écriture", ["DESTINATION_EXISTS"])
    assert list(launch.folder.iterdir()) == []


# --- 5 et 6 : manifeste, dossier, aucun montant ----------------------------------------------------------------------


def test_the_manifest_has_exactly_its_keys_and_values(launch: Launch) -> None:
    launch.run()
    manifest = launch.manifest()
    begin = (T0 - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)
    assert set(manifest) == MANIFEST_KEYS
    assert {key: manifest[key] for key in MANIFEST_KEYS - {"files"}} == {
        "manifest_version": "2",
        "module": "traderia.mt5.histo_launch",
        "module_version": histo.MODULE_VERSION,
        "data_origin": "SIMULATED",
        "symbol": "EURUSD#",
        "digits": 5,
        "result": "OK",
        "account_ref": "sim-histo-a",  # paquet simulé : jamais l'étiquette d'un compte de démo
        "price_source": "sim-histo-a-bid",
        "forming_bar_excluded": True,
        "server_utc_offset_seconds": 7200,
        "server_offset_measured_at": "2026-12-21T20:01:30Z",
        "quote_time_server": QUOTE_TIME,  # recopiée, sans conversion
        "quote_window_ms": [begin, begin],  # l'horloge simulée n'avance que pendant les demandes de barres
    }
    assert type(manifest["digits"]) is int and type(manifest["server_utc_offset_seconds"]) is int


def test_each_file_entry_has_exactly_its_keys_and_the_right_digest(launch: Launch) -> None:
    launch.run()
    first, second = launch.manifest()["files"]
    assert set(first) == set(second) == FILE_KEYS
    begin = (T0 - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)
    assert first == {
        "timeframe": "M15",
        "path": "EURUSD#_M15.csv",
        "sha256": hashlib.sha256(CSV_M15).hexdigest(),
        "requested": 99_999,
        "returned": 3,
        "first_bar": "2026-12-21 00:00:00",
        "last_bar": "2026-12-21 00:30:00",
        "window_ms": [begin, begin + 250],
    }
    assert (second["timeframe"], second["path"], second["returned"]) == ("M1", "EURUSD#_M1.csv", 4)
    assert second["window_ms"] == [begin + 250, begin + 500]


def test_the_folder_holds_only_the_manifest_and_the_listed_files(launch: Launch) -> None:
    launch.run()
    assert {path.name for path in launch.folder.iterdir()} == {"manifest.json", "EURUSD#_M15.csv", "EURUSD#_M1.csv"}
    for entry in launch.manifest()["files"]:
        assert hashlib.sha256((launch.folder / entry["path"]).read_bytes()).hexdigest() == entry["sha256"]


def test_the_manifest_is_written_last(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[str] = []
    real = histo.write_new

    def note(path: Path, content: bytes) -> None:
        written.append(path.name)
        real(path, content)

    monkeypatch.setattr(histo, "write_new", note)
    launch.run()
    assert written == ["EURUSD#_M15.csv", "EURUSD#_M1.csv", "manifest.json"]


def test_an_existing_file_is_never_overwritten(tmp_path: Path) -> None:
    path = tmp_path / "EURUSD_M15.csv"
    histo.write_new(path, b"premier")
    with pytest.raises(FileExistsError):
        histo.write_new(path, b"second")
    assert path.read_bytes() == b"premier"


def test_a_failed_write_leaves_no_manifest(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    real = histo.write_new

    def full(path: Path, content: bytes) -> None:
        if path.name == "EURUSD#_M1.csv":
            raise OSError("disque plein : C:\\Users\\quelqu'un")
        real(path, content)

    monkeypatch.setattr(histo, "write_new", full)
    code, report = launch.run()
    assert (code, report["palier"], report["reasons"]) == (1, "écriture", ["WRITE_FAILED"])
    assert not (launch.folder / "manifest.json").exists()  # rien n'est importable
    assert "quelqu'un" not in json.dumps(report)
    assert launch.module.calls[-1] == "shutdown"


def test_no_account_value_enters_the_report_the_manifest_or_the_files(launch: Launch) -> None:
    _, report = launch.run()
    texts = json.dumps(report) + (launch.folder / "manifest.json").read_text("utf-8")
    assert not {"login", "server", "name", "company", "balance", "equity", "margin", "profit", "currency"} & _keys(
        [report, launch.manifest()]
    )
    for value in (str(LOGIN), SERVER):
        assert value not in texts
        assert value.encode() not in b"".join(path.read_bytes() for path in launch.folder.iterdir())


def _keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {key for item in value.values() for key in _keys(item)}
    if isinstance(value, list):
        return {key for item in value for key in _keys(item)}
    return set()


def test_the_report_is_a_whitelist(launch: Launch) -> None:
    _, report = launch.run()
    assert set(report) == {
        "data_origin",
        "account",
        "scope",
        "notes",
        "result",
        "symbol",
        "digits",
        "characteristics",
        "characteristics_window_ms",
        "folder",
        "manifest_sha256",
        "files",
        "not_read",
        "mt5_called",
        "attached",
        "account_checked",
    }
    assert report["folder"] == "2026-12-23" and report["not_read"] == []
    assert report["files"] == launch.manifest()["files"]
    assert report["manifest_sha256"] == hashlib.sha256((launch.folder / "manifest.json").read_bytes()).hexdigest()
    assert report["mt5_called"] and report["attached"] and report["account_checked"]


# --- 7 : provenance (le paquet officiel : test_mt5_histo_origin.py) --------------------------------------------------


def test_a_simulated_package_is_labelled_simulated_everywhere(launch: Launch) -> None:
    _, report = launch.run()
    assert report["data_origin"] == launch.manifest()["data_origin"] == DataOrigin.SIMULATED.value


def test_no_origin_before_the_package_is_loaded(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    def missing() -> object:
        raise OfficialModuleUnavailableError("absent")

    monkeypatch.setattr(histo, "load_official_module", missing)
    report = launch.refused()
    assert (report["data_origin"], report["reasons"]) == (None, ["OFFICIAL_PACKAGE_UNAVAILABLE"])


# --- 8 : barres incohérentes -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("unit", [M15, M1])
@pytest.mark.parametrize(
    ("rank", "change", "reason"),
    [
        (1, {"time": START}, "BARS_DUPLICATE_TIME"),
        (2, {"time": START - 60}, "BARS_NOT_INCREASING"),
        (0, {"time": 1.5}, "BARS_FIELD_INVALID"),
        (0, {"time": True}, "BARS_FIELD_INVALID"),
        (0, {"time": 0}, "BARS_FIELD_INVALID"),
        (0, {"high": 1.0998}, "BARS_OHLC_INCOHERENT"),
        (0, {"low": 1.1001}, "BARS_OHLC_INCOHERENT"),
        (0, {"close": 1.1003}, "BARS_OHLC_INCOHERENT"),
        (0, {"open": 1.100004}, "BARS_PRICE_OFF_DIGITS"),
        (0, {"open": 0.0}, "BARS_FIELD_INVALID"),
        (0, {"open": float("nan")}, "BARS_FIELD_INVALID"),
        (0, {"open": "1.1"}, "BARS_FIELD_INVALID"),
        (0, {"tick_volume": -1}, "BARS_FIELD_INVALID"),
        (0, {"tick_volume": 2.5}, "BARS_FIELD_INVALID"),
        (0, {"spread": None}, "BARS_FIELD_INVALID"),
        (0, {"real_volume": 0.0}, "BARS_FIELD_INVALID"),
    ],
)
def test_one_bad_bar_refuses_everything(
    launch: Launch, unit: int, rank: int, change: dict[str, Any], reason: str
) -> None:
    launch.module.bars[unit][rank] |= change
    report = launch.refused()
    assert (report["palier"], report["reasons"]) == ("barres", [reason])
    assert launch.module.calls[-1] == "shutdown"


def test_a_missing_field_refuses_everything(launch: Launch) -> None:
    del launch.module.bars[M15][1]["spread"]
    assert launch.refused()["reasons"] == ["BARS_FIELD_INVALID"]


def test_more_bars_than_requested_refuse(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(histo, "UNITS", (("M15", 2), ("M1", 99_999)))
    assert launch.refused()["reasons"] == ["BARS_MORE_THAN_REQUESTED"]


def test_a_float_noise_below_the_tolerance_is_rounded_to_the_digits(launch: Launch) -> None:
    launch.module.bars[M15][0]["open"] = 1.1 + 4e-9  # moins de 10^-(5+3)
    assert launch.run()[0] == 0
    assert (launch.folder / "EURUSD#_M15.csv").read_bytes() == CSV_M15


@pytest.mark.parametrize("found", [None, []], ids=["none", "empty"])
def test_an_unavailable_m15_refuses_with_the_raw_error_code(launch: Launch, found: Any) -> None:
    launch.module.bars[M15] = found
    report = launch.refused()
    assert (report["palier"], report["reasons"]) == ("barres", ["HISTORY_UNAVAILABLE"])
    assert [entry["timeframe"] for entry in report["not_read"]] == ["M15"]
    assert launch.module.asked_bars == [("EURUSD#", M15, 1, 99_999)]  # ni relance, ni M1
    assert launch.module.calls.count("last_error") == 1


def test_an_unavailable_m1_is_left_out_and_reported(launch: Launch) -> None:
    launch.module.bars[M1] = None
    code, report = launch.run()
    assert (code, report["result"]) == (0, "publié")
    assert [entry["timeframe"] for entry in launch.manifest()["files"]] == ["M15"]
    assert {path.name for path in launch.folder.iterdir()} == {"manifest.json", "EURUSD#_M15.csv"}
    assert report["not_read"] == [{"timeframe": "M1", "requested": 99_999, "returned": 0, "last_error_code": -2}]


@pytest.mark.parametrize(
    ("symbol", "reason"),
    [
        (None, "SYMBOL_UNKNOWN"),
        (SimpleNamespace(name="EURUSDm", digits=5), "SYMBOL_NAME_MISMATCH"),
        (SimpleNamespace(name="EURUSD", digits=5), "SYMBOL_NAME_MISMATCH"),  # le nom nu n'est pas le symbole déclaré
        (SimpleNamespace(name="EURUSD#", digits=True), "DIGITS_INVALID"),
        (SimpleNamespace(name="EURUSD#", digits=11), "DIGITS_INVALID"),
        (SimpleNamespace(name="EURUSD#", digits=None), "DIGITS_INVALID"),
    ],
)
def test_the_symbol_is_never_guessed(launch: Launch, symbol: Any, reason: str) -> None:
    launch.module.symbol = symbol
    report = launch.refused()
    assert (report["palier"], report["reasons"]) == ("symbole", [reason])
    assert launch.module.asked_bars == []


def test_a_system_error_of_the_package_is_never_called_a_failed_write(launch: Launch) -> None:
    def broken() -> None:
        raise OSError("tube fermé")

    launch.module.during_bars = broken
    report = launch.refused()
    assert (report["palier"], report["reasons"]) == ("barres", ["UNEXPECTED_FAILURE"])


def test_an_unexpected_error_never_leaks_and_detaches(launch: Launch) -> None:
    launch.module.raising = "copy_rates_from_pos"
    report = launch.refused()
    assert (report["palier"], report["reasons"]) == ("barres", ["UNEXPECTED_FAILURE"])
    assert launch.module.calls[-1] == "shutdown"


# --- 9 et 13 : octets du CSV, valeur brute ---------------------------------------------------------------------------


def test_the_csv_bytes_are_exact(launch: Launch) -> None:
    launch.run()
    assert (launch.folder / "EURUSD#_M15.csv").read_bytes() == CSV_M15


def test_the_numpy_table_of_the_package_gives_the_same_bytes(launch: Launch) -> None:
    kinds = [
        ("time", "<i8"),
        ("open", "<f8"),
        ("high", "<f8"),
        ("low", "<f8"),
        ("close", "<f8"),
        ("tick_volume", "<u8"),
        ("spread", "<i4"),
        ("real_volume", "<u8"),
    ]
    launch.module.bars[M15] = np.array([tuple(row.values()) for row in rows(900)], dtype=kinds)
    assert launch.run()[0] == 0
    assert (launch.folder / "EURUSD#_M15.csv").read_bytes() == CSV_M15


def _formatted(zone: str) -> dict[str, Any]:
    """Mise en forme dans un processus enfant dont l'environnement fixe le fuseau."""
    done = subprocess.run(
        [sys.executable, "-m", "tests.histo_format_child"],
        cwd=ROOT,
        env={**{k: v for k, v in os.environ.items() if not k.startswith("TRADERIA_TEST_PG")}, "TZ": zone},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=True,
    )
    found: dict[str, Any] = json.loads(done.stdout)
    return found


def test_the_server_times_do_not_depend_on_the_zone_of_the_machine() -> None:
    plain, forced = _formatted("UTC0"), _formatted("XXX-3")
    assert plain.pop("sentinel") == "1970-01-01T00:00:00"
    assert forced.pop("sentinel") == "1970-01-01T03:00:00"  # fuseau réellement forcé, sinon ce test ne prouve rien
    assert plain == forced
    assert plain["first_bar"] == "2026-12-21 00:00:00" and plain["last_bar"] == "2026-12-21 00:30:00"
    assert plain["csv"].encode() == CSV_M15


# --- 10 : exclusion mutuelle, console élevée -------------------------------------------------------------------------

LOOP = _line(10, "powershell.exe", "powershell.exe -NoProfile -File C:\\depot\\ops\\windows\\Observation-Loop.ps1")
LAUNCHER = _line(11, "pwsh.exe", "pwsh.exe -File .\\ops\\windows\\observation-launch.ps1 -Rapport r.json")
ACCOUNT_LAUNCHER = _line(12, "powershell_ise.exe", "powershell_ise.exe C:\\d\\account-observation-launch.ps1")
LAUNCHER_PY = _line(13, "python.exe", "python.exe -m traderia.mt5.observation_launch --accounts a.yaml")
D12_PS = _line(14, "powershell.exe", "powershell.exe -NoProfile -File .\\ops\\windows\\d12-launch.ps1")
D12_PY = _line(15, "uv.exe", "uv run --no-sync python -m traderia.mt5.d12_launch")
API = _line(16, "python.exe", "python.exe -m traderia api serve")
UNREADABLE_PS = _line(17, "powershell_ise.exe", None)
UNREADABLE_PY = _line(18, "python.exe", None)
UNREADABLE_OTHER = _line(19, "svchost.exe", None)
CONSOLE = _line(20, "powershell.exe", '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"')
OWN_WRAPPER = _line(21, "powershell.exe", "powershell.exe -NoProfile -File .\\ops\\windows\\histo-launch.ps1")
OWN_UV = _line(22, "uv.exe", "uv run --no-sync python -m traderia.mt5.histo_launch --accounts a")
OWN_RELAY = ProcessLine(
    pid=23, image=str(ROOT / ".venv" / "Scripts" / "python.exe"), command_line="python -m traderia.mt5.histo_launch"
)
PYTEST_HERE = ProcessLine(
    pid=24, image=str(ROOT / ".venv" / "Scripts" / "python.exe"), command_line="python.exe -m pytest"
)
FOREIGN_PY = _line(25, "python.exe", "python.exe C:\\outils\\autre.py")
EDITOR = _line(26, "notepad.exe", "notepad.exe C:\\depot\\ops\\windows\\observation-loop.ps1")


@pytest.mark.parametrize(
    ("table", "expected"),
    [
        ([], ()),
        ([UNREADABLE_OTHER, CONSOLE, OWN_WRAPPER, OWN_UV, OWN_RELAY, FOREIGN_PY, EDITOR], ()),
        ([LOOP], ("OBSERVATION_RUNNING",)),
        ([LAUNCHER], ("OBSERVATION_RUNNING",)),
        ([ACCOUNT_LAUNCHER], ("OBSERVATION_RUNNING",)),
        ([LAUNCHER_PY], ("OBSERVATION_LAUNCHER_RUNNING",)),
        ([D12_PS], ("D12_RUNNING",)),
        ([D12_PY], ("D12_RUNNING",)),
        ([UNREADABLE_PS], ("POWERSHELL_UNREADABLE",)),
        ([API], ("PROJECT_PYTHON_RUNNING",)),
        ([PYTEST_HERE], ("PROJECT_PYTHON_RUNNING",)),
        ([UNREADABLE_PY], ("PROJECT_PYTHON_RUNNING",)),
        ([ProcessLine(pid=OWN_PID, image="python.exe", command_line=None)], ()),
        ([LOOP, D12_PS, API], ("D12_RUNNING", "OBSERVATION_RUNNING", "PROJECT_PYTHON_RUNNING")),
    ],
)
def test_the_exclusion_rules(table: list[ProcessLine], expected: tuple[str, ...]) -> None:
    assert histo.exclusion_reasons(table, OWN_PID) == expected


def test_a_conflict_refuses_before_any_call(launch: Launch) -> None:
    launch.processes = [LOOP]
    report = launch.refused()
    assert (report["palier"], report["reasons"], report["mt5_called"]) == ("poste", ["OBSERVATION_RUNNING"], False)
    assert launch.module.calls == []


def test_a_conflict_seen_just_after_initialize_stops_with_a_single_shutdown(launch: Launch) -> None:
    def started() -> None:
        launch.processes = [D12_PS]

    launch.module.launched = started
    report = launch.refused()
    assert (report["palier"], report["reasons"], report["mt5_called"]) == ("poste", ["D12_RUNNING"], True)
    assert launch.module.calls.count("shutdown") == 1 and launch.module.asked_bars == []


def test_an_unreadable_process_table_refuses(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable() -> tuple[ProcessLine, ...]:
        raise HostUnreadableError("illisible")

    monkeypatch.setattr(histo, "local_processes", unreadable)
    assert launch.refused()["reasons"] == ["PROCESSES_UNREADABLE"]


def test_an_elevated_console_refuses_before_any_call(launch: Launch) -> None:
    launch.elevated = True
    report = launch.refused()
    assert (report["palier"], report["reasons"], report["mt5_called"]) == ("poste", ["CONSOLE_ELEVATED"], False)


def test_an_unknown_elevation_refuses(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable() -> bool:
        raise HostUnreadableError("illisible")

    monkeypatch.setattr(histo, "console_elevated", unreadable)
    assert launch.refused()["reasons"] == ["ELEVATION_UNREADABLE"]


def test_off_windows_the_elevation_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(HostUnreadableError):
        histo.console_elevated()


def test_the_commitments_tier_reads_nothing(launch: Launch) -> None:
    launch.run()
    assert not launch.spy.asked & {"positions_get", "orders_get", "history_orders_get", "history_deals_get"}


def test_only_account_a_alone_in_the_file_is_read(launch: Launch) -> None:
    names = {"account_ref": "xm-demo-b", "secret_ref": "xm-demo-b.password"}
    other = config_a(**names, login=LOGIN + 1, terminal_path="C:\\TraderIA\\terminals\\xm-demo-b\\terminal64.exe")
    launch.write(config_a(), other)
    assert launch.refused()["reasons"] == ["ACCOUNTS_NOT_ONLY_A"]
    launch.write(other)
    assert launch.refused()["reasons"] == ["ACCOUNTS_NOT_ONLY_A"]


# --- 12 : le module ne part que d'une main ---------------------------------------------------------------------------


def test_the_module_is_run_by_hand_and_holds_no_secret_or_trading_name() -> None:
    source = Path(histo.__file__).read_text("utf-8")
    assert "histo_launch" not in (ROOT / "pyproject.toml").read_text("utf-8")
    assert source.rstrip().endswith("raise SystemExit(run())")
    assert "secret_ref" not in source and "import MetaTrader5" not in source


# --- 14 : champs de l'écart ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("seconds", ["50400", "-50400", "+7200", "0"])
def test_an_offset_of_fourteen_hours_at_most_is_accepted(seconds: str) -> None:
    assert histo.parse_offset(seconds, OFFSET[3], T0) == histo.Offset(int(seconds), OFFSET[3])


@pytest.mark.parametrize(
    ("offset", "reason"),
    [
        ((OFFSET[0], OFFSET[1]), "OFFSET_MISSING"),
        ((OFFSET[2], OFFSET[3]), "OFFSET_MISSING"),
        ((OFFSET[0], "7200.0", *OFFSET[2:]), "OFFSET_INVALID"),
        ((OFFSET[0], "7201", *OFFSET[2:]), "OFFSET_INVALID"),
        ((OFFSET[0], "7_200", *OFFSET[2:]), "OFFSET_INVALID"),
        ((OFFSET[0], " 7200", *OFFSET[2:]), "OFFSET_INVALID"),
        ((OFFSET[0], "", *OFFSET[2:]), "OFFSET_INVALID"),
        ((OFFSET[0], "72000", *OFFSET[2:]), "OFFSET_INVALID"),  # un zéro de trop : la lecture serait perdue à l'import
        ((OFFSET[0], "51300", *OFFSET[2:]), "OFFSET_INVALID"),
        ((OFFSET[0], "-51300", *OFFSET[2:]), "OFFSET_INVALID"),
        ((*OFFSET[:3], "2026-12-21T20:01:30"), "OFFSET_MEASURED_AT_INVALID"),
        ((*OFFSET[:3], "2026-12-21T20:01:30+00:00"), "OFFSET_MEASURED_AT_INVALID"),
        ((*OFFSET[:3], "2026-12-21"), "OFFSET_MEASURED_AT_INVALID"),
        ((*OFFSET[:3], "2026-13-21T20:01:30Z"), "OFFSET_MEASURED_AT_INVALID"),
        ((*OFFSET[:3], "2026-12-23T10:00:00Z"), "OFFSET_MEASURED_AT_NOT_PAST"),  # l'instant du lancement
        ((*OFFSET[:3], "2027-01-01T00:00:00Z"), "OFFSET_MEASURED_AT_NOT_PAST"),
    ],
)
def test_a_bad_offset_refuses_before_the_lock(launch: Launch, offset: tuple[str, ...], reason: str) -> None:
    report = launch.refused(*offset)
    assert (report["palier"], report["reasons"], report["data_origin"]) == (None, [reason], None)
    assert launch.lock.calls == [] and launch.module.calls == [] and launch.process_reads == 0


@pytest.mark.parametrize(("text", "value"), [("+7200", 7200), ("-18000", -18_000), ("0", 0), ("20700", 20_700)])
def test_a_good_offset_is_copied_as_an_integer(launch: Launch, text: str, value: int) -> None:
    assert launch.run(OFFSET[0], text, OFFSET[2], "2026-12-21T20:01:30.250Z")[0] == 0
    manifest = launch.manifest()
    assert manifest["server_utc_offset_seconds"] == value
    assert manifest["server_offset_measured_at"] == "2026-12-21T20:01:30.250Z"


def test_no_option_is_abbreviated(launch: Launch) -> None:
    with pytest.raises(SystemExit) as stopped:
        histo.main(["--server-utc", "7200"])
    assert stopped.value.code == 2 and launch.lock.calls == []


# --- 15 : verrou (noyau scripté ; le vrai mutex : test_mt5_histo_lock_windows.py) ------------------------------------


@pytest.mark.parametrize("outcome", ["publié", "refus", "erreur"])
def test_the_lock_wraps_every_outcome(launch: Launch, monkeypatch: pytest.MonkeyPatch, outcome: str) -> None:
    if outcome == "refus":
        launch.module.bars[M15] = None
    if outcome == "erreur":

        def broken(*_args: object) -> object:
            raise RuntimeError

        monkeypatch.setattr(histo, "_read", broken)
        with pytest.raises(RuntimeError):
            launch.run()
    else:
        assert launch.run()[1]["result"] == outcome
        assert launch.module.calls[-1] == "shutdown"
    assert launch.lock.calls == ["session", "create", "wait", "release", "close"]


def test_a_held_lock_refuses_before_the_disk_the_table_and_the_package(launch: Launch) -> None:
    launch.lock.outcome = read_lock.WAIT_TIMEOUT
    launch.folder.mkdir(parents=True)  # le dossier existe : le motif rendu prouve qu'il n'a pas été regardé
    code, report = launch.run()
    assert (code, report["reasons"], report["data_origin"]) == (1, [read_lock.READ_LOCK_HELD], None)
    assert launch.module.calls == [] and launch.process_reads == 0


# --- format de l'importeur -------------------------------------------------------------------------------------------


def test_the_shared_constants_are_those_of_d12() -> None:
    assert histo.HISTO_MODULE == d12.HISTO_MODULE == "traderia.mt5.histo_launch"
    assert histo.HISTO_WRAPPER_SCRIPT == d12.HISTO_WRAPPER_SCRIPT == "histo-launch.ps1"
    assert frozenset(d12.POWERSHELL_IMAGES) == histo.POWERSHELL_IMAGES
