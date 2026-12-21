"""Lecture unique D12 sur le compte de démo A (fiche D12 v1.4), sur le module simulé : preuves hors ligne au SHA.

Aucun terminal, aucune connexion, aucun processus réel : les tables de processus sont synthétiques. Ce que ces tests ne
prouvent pas : le comportement du vrai terminal, ni l'échelle réelle des heures du serveur XM, que seule l'exécution
unique, sur confirmation écrite du propriétaire, mesurera.
"""

from __future__ import annotations

import ast
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import structlog
import yaml

from tests.fake_broker_support import LOGIN, SERVER, account, make_broker, quote
from tests.mt5_support import FakeTime, policy
from tests.read_lock_support import ScriptedKernel, fresh_name
from tests.unit.test_mt5_observation import FOLDER, Machine, Module, config_a
from traderia.core.contracts.enums import DataOrigin, RequestCategory
from traderia.core.ports import FixedClock
from traderia.mt5 import d12_launch as d12
from traderia.mt5 import read_lock
from traderia.mt5.host import HostUnreadableError
from traderia.mt5.observation import SESSION_FUNCTIONS, STATE_FUNCTIONS
from traderia.mt5.official import OfficialModuleUnavailableError
from traderia.mt5.process_lines import ProcessLine
from traderia.mt5.rate_limit import RateLimiter

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
COMPLIANCE = ROOT / "config" / "compliance.yaml"
T0 = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)
WITNESS = 1.23457  # prix témoin : jamais dans le rapport, la console ni les journaux
WITNESS_TEXT = "1.23457"
OWN_PID = 7000
D1, H1 = 16408, 16385
FORBIDDEN = (
    "order_send",
    "order_check",
    "order_calc_margin",
    "order_calc_profit",
    "symbol_select",
    "symbols_get",
    "positions_get",
    "orders_get",
    "history_orders_get",
    "history_deals_get",
    "copy_ticks_range",
    "copy_rates_range",
)


def _ms(instant: datetime) -> int:
    return (instant - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(milliseconds=1)


class D12Module(Module):
    """Module simulé de D12 : caractéristiques à champs en trop, ticks et barres pilotés, prix témoins partout."""

    clock: FixedClock
    offset_ms: int | None  # None : tick ancien (heure figée)
    old_tick_msc: int
    ticks_none: bool
    bars: dict[int, list[dict[str, Any]] | None]
    unknown: frozenset[str]

    def symbol_info(self, symbol: str) -> Any:
        self._enter("symbol_info")
        self.calls.append("symbol_info")
        if symbol in self.unknown:
            return None
        fields: dict[str, object] = {name: rank + 1 for rank, name in enumerate(d12.SYMBOL_FIELDS)}
        fields |= {"currency_base": "EUR", "currency_profit": "USD", "currency_margin": "EUR", "point": 0.00001}
        extra = {
            name: WITNESS
            for name in ("bid", "ask", "last", "bidhigh", "bidlow", "askhigh", "asklow", "session_open", "price_change")
        }
        return SimpleNamespace(
            **fields, **extra, spread=17, trade_tick_value=WITNESS, volume=99, name=symbol, visible=True
        )

    def symbol_info_tick(self, symbol: str) -> Any:
        self._enter("symbol_info_tick")
        self.calls.append("symbol_info_tick")
        if self.ticks_none:
            return None
        raw = self.old_tick_msc if self.offset_ms is None else _ms(self.clock.now()) + self.offset_ms
        return SimpleNamespace(
            time=raw // 1000, time_msc=raw, bid=WITNESS, ask=WITNESS, last=WITNESS, volume=3, flags=6, volume_real=3.0
        )

    def copy_rates_from_pos(self, symbol: str, timeframe: int, start: int, count: int) -> Any:
        self._enter("copy_rates_from_pos")
        self.calls.append("copy_rates_from_pos")
        rows = self.bars[timeframe]
        if rows is None:
            self._set_error(-2, "history not ready")
            return None
        return list(rows[:count])

    def last_error(self) -> tuple[int, str]:
        self.calls.append("last_error")
        return super().last_error()


def _rows(day: int, *, hour: int = 0, count: int = 3, step: int = 86_400) -> list[dict[str, Any]]:
    start = int(datetime(2026, 12, day, hour, tzinfo=UTC).timestamp())
    return [
        {
            "time": start + rank * step,
            "open": WITNESS,
            "high": WITNESS,
            "low": WITNESS,
            "close": WITNESS,
            "tick_volume": 5,
            "spread": 17,
            "real_volume": 0,
        }
        for rank in range(count)
    ]


def _functions(asked: set[str]) -> set[str]:
    """Noms de fonctions demandés au module ; ``__version__`` (un attribut, jamais appelé) est à part."""
    return {name for name in asked if not name.startswith("__")}


class Spy:
    """Note chaque nom demandé au module."""

    def __init__(self, module: D12Module) -> None:
        self.module = module
        self.asked: set[str] = set()

    def __getattr__(self, name: str) -> Any:
        self.asked.add(name)
        return getattr(self.module, name)


class Limiter(RateLimiter):
    """Le limiteur réel, qui note la catégorie et le symbole de chaque demande, dans l'ordre."""

    def __init__(self, time_: FakeTime, log: list[str]) -> None:
        super().__init__(policy(), monotonic=time_.monotonic, sleep=time_.sleep)
        self.asked: list[tuple[RequestCategory, str | None]] = []
        self._log = log

    def acquire(self, category: RequestCategory, symbol: str | None = None, *, for_exit: bool = False) -> float:
        self.asked.append((category, symbol))
        self._log.append(f"acquire:{category.value}")
        return super().acquire(category, symbol, for_exit=for_exit)


class Launch:
    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        self.capsys = capsys
        self.log: list[str] = []
        fake = make_broker(connect=False, account=account(), algo_trading_enabled=False)
        quote(fake, "1.10000", "1.10010")
        self.clock = FixedClock(T0)
        self.module = D12Module(fake)
        self.module.terminal = {"tradeapi_disabled": True, "dlls_allowed": False, "path": FOLDER, "data_path": FOLDER}
        self.module.gone = frozenset()
        self.module.clock = self.clock
        self.module.offset_ms = 0
        self.module.old_tick_msc = _ms(T0 - timedelta(days=2))
        self.module.ticks_none = False
        self.module.bars = {D1: _rows(17), H1: _rows(19, hour=20, step=3600)}
        self.module.unknown = frozenset()
        self.module.launched = lambda: self.log.append("initialize")
        self.spy = Spy(self.module)
        self.machine = Machine()
        self.time = FakeTime()
        self.limiter = Limiter(self.time, self.log)
        self.processes: list[ProcessLine] = []
        self.process_reads = 0
        self.sleeps: list[float] = []
        self.accounts = tmp_path / "accounts.yaml"
        self.write(config_a())
        self.logs: list[Any] = []

        def processes() -> tuple[ProcessLine, ...]:
            self.process_reads += 1
            self.log.append("processes")
            return tuple(self.processes)

        def sleep(seconds: float) -> None:
            self.sleeps.append(seconds)
            self.clock.advance(seconds)

        monkeypatch.setattr(d12, "load_official_module", lambda: self.spy)
        monkeypatch.setattr(d12, "local_machine", lambda: self.machine)
        monkeypatch.setattr(d12, "local_processes", processes)
        monkeypatch.setattr(d12, "own_pid", lambda: OWN_PID)
        monkeypatch.setattr(d12, "build_limiter", lambda _: self.limiter)
        monkeypatch.setattr(d12, "_clock", lambda: self.clock)
        monkeypatch.setattr(d12, "_sleep", sleep)
        self.lock = ScriptedKernel()  # verrou des lectures : nom de test et faux noyau, jamais le vrai nom
        monkeypatch.setattr(read_lock, "READ_LOCK_NAME", fresh_name())
        monkeypatch.setattr(read_lock, "_kernel", lambda: self.lock)

    def write(self, *configs: Any) -> None:
        entries = [c.model_dump(mode="json") for c in configs]
        self.accounts.write_text(yaml.safe_dump({"accounts": entries}), encoding="utf-8")

    def run(self) -> tuple[int, dict[str, Any], str]:
        self.capsys.readouterr()
        with structlog.testing.capture_logs() as self.logs:
            code = d12.main(["--accounts", str(self.accounts), "--compliance", str(COMPLIANCE)])
        captured = self.capsys.readouterr()
        output = captured.out + captured.err + json.dumps(self.logs, default=str)
        assert str(LOGIN) not in output and SERVER not in output
        assert WITNESS_TEXT not in output  # aucun prix témoin, ni dans le rapport, ni sur la console, ni au journal
        return code, json.loads(captured.out), output

    def symbol(self) -> dict[str, Any]:
        _, report, _ = self.run()
        found: dict[str, Any] = report["symbols"][0]
        return found


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Launch:
    return Launch(tmp_path, monkeypatch, capsys)


def _line(pid: int, image: str, line: str | None) -> ProcessLine:
    return ProcessLine(pid=pid, image=f"C:\\Windows\\System32\\{image}", command_line=line)


LOOP = _line(10, "powershell.exe", "powershell.exe -NoProfile -File C:\\depot\\ops\\windows\\observation-loop.ps1 -X")
D11_PS = _line(11, "powershell.exe", "powershell.exe -File .\\ops\\windows\\observation-launch.ps1 -Rapport r.json")
D11_PY = _line(12, "python.exe", "python.exe -m traderia.mt5.observation_launch --accounts a.yaml")
UNREADABLE_PS = _line(13, "pwsh.exe", None)
OWN_WRAPPER = _line(14, "powershell.exe", "powershell.exe -NoProfile -File C:\\depot\\ops\\windows\\d12-launch.ps1")
UNREADABLE_OTHER = _line(15, "svchost.exe", None)
CONSOLE = _line(16, "powershell.exe", '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"')


# --- liste blanche des fonctions, ordre et catégories (§ 4 et § 7, R1) -----------------------------------------------


def test_the_reading_calls_only_the_whitelist_in_order(launch: Launch) -> None:
    code, report, _ = launch.run()
    assert code == 0 and report["result"] == "lu"
    assert launch.module.calls == [
        "initialize",
        "terminal_info",
        "account_info",
        "symbol_info",
        *["symbol_info_tick"] * d12.TICK_READS,
        "copy_rates_from_pos",
        "copy_rates_from_pos",
        "shutdown",
    ]
    assert len(launch.module.calls) - 1 == 3 + 8  # 11 appels pour EURUSD seul, plus shutdown (§ 4)
    assert _functions(launch.spy.asked) <= set(d12.MT5_FUNCTIONS)


def test_each_call_goes_through_its_limiter_category(launch: Launch) -> None:
    launch.run()
    info, poll, history = RequestCategory.INFO, RequestCategory.PRICE_POLL, RequestCategory.HISTORY
    assert launch.limiter.asked == [
        (info, None),  # avant le contrôle du poste et ``initialize`` (D11)
        (info, None),  # terminal_info
        (info, None),  # account_info
        (info, None),  # symbol_info
        *[(poll, "EURUSD")] * d12.TICK_READS,
        (history, None),  # D1
        (history, None),  # H1
    ]


def test_the_whitelist_is_closed() -> None:
    assert d12.MT5_FUNCTIONS == (
        "initialize",
        "last_error",
        "terminal_info",
        "account_info",
        "symbol_info",
        "symbol_info_tick",
        "copy_rates_from_pos",
        "shutdown",
    )
    assert not set(FORBIDDEN) & set(d12.MT5_FUNCTIONS)
    assert set(d12.MT5_FUNCTIONS) - {"symbol_info", "symbol_info_tick", "copy_rates_from_pos"} <= {
        *SESSION_FUNCTIONS,
        *STATE_FUNCTIONS,
    }


@pytest.mark.parametrize("name", FORBIDDEN)
def test_a_forbidden_function_never_reaches_the_module(name: str) -> None:
    module = Spy(D12Module(make_broker(connect=False, account=account())))
    gate = d12.Gate(module)
    with pytest.raises(d12.ForbiddenCallError):
        getattr(gate, name)()
    assert name not in module.asked and gate.called == []


def test_no_trading_function_is_asked_even_on_a_failure(launch: Launch) -> None:
    launch.module.raising = "symbol_info_tick"
    code, report, output = launch.run()
    assert code == 1 and report["palier"] == "marché" and report["reasons"] == ["UNEXPECTED_FAILURE"]
    assert _functions(launch.spy.asked) <= set(d12.MT5_FUNCTIONS)
    assert launch.module.calls[-1] == "shutdown" and launch.module.calls.count("shutdown") == 1
    assert "Traceback" not in output


def test_the_commitments_tier_reads_nothing(launch: Launch) -> None:
    launch.run()
    assert not {"positions_get", "orders_get", "history_orders_get", "history_deals_get"} & launch.spy.asked


# --- refus de préparation, sans aucun appel MT5 (§ 6) -----------------------------------------------------------------


def _no_mt5_call(launch: Launch, report: dict[str, Any]) -> None:
    assert report["result"] == "refus"
    assert report["mt5_called"] is False and report["attached"] is False
    assert launch.module.calls == [] and "initialize" not in launch.log


@pytest.mark.parametrize(
    ("table", "reasons"),
    [
        ([LOOP], ["OBSERVATION_RUNNING"]),
        ([D11_PS], ["OBSERVATION_RUNNING"]),
        ([D11_PY], ["OBSERVATION_LAUNCHER_RUNNING"]),
        ([UNREADABLE_PS], ["POWERSHELL_UNREADABLE"]),
        (
            [LOOP, D11_PY, UNREADABLE_PS],
            ["OBSERVATION_LAUNCHER_RUNNING", "OBSERVATION_RUNNING", "POWERSHELL_UNREADABLE"],
        ),
    ],
)
def test_an_observation_in_progress_refuses_before_any_mt5_call(
    launch: Launch, table: list[ProcessLine], reasons: list[str]
) -> None:
    launch.processes = table
    code, report, output = launch.run()
    assert code == 1 and report["palier"] == "poste" and report["reasons"] == reasons
    _no_mt5_call(launch, report)
    assert "observation-loop" not in output and "C:\\depot" not in output  # aucune ligne de commande écrite


def test_an_unreadable_process_table_refuses_before_any_mt5_call(
    launch: Launch, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable() -> tuple[ProcessLine, ...]:
        raise HostUnreadableError("processus : liste illisible")

    monkeypatch.setattr(d12, "local_processes", unreadable)
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["PROCESSES_UNREADABLE"] and report["palier"] == "poste"
    _no_mt5_call(launch, report)


@pytest.mark.parametrize(
    ("change", "reasons"),
    [
        (lambda launch: setattr(launch.machine, "ports", (22345,)), ["INTERNAL_SERVER_LISTENING"]),
        (lambda launch: setattr(launch.machine, "terminals", ()), ["TERMINAL_NOT_RUNNING"]),
    ],
)
def test_a_host_refusal_of_d11_refuses_before_any_mt5_call(
    launch: Launch, change: Callable[[Launch], None], reasons: list[str]
) -> None:
    change(launch)
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == reasons
    _no_mt5_call(launch, report)


def test_an_accounts_file_with_another_account_refuses(launch: Launch) -> None:
    other = "C:\\TraderIA\\terminals\\xm-demo-b\\terminal64.exe"
    launch.write(config_a(), config_a(account_ref="xm-demo-b", secret_ref="xm-demo-b.password", terminal_path=other))
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["ACCOUNTS_NOT_ONLY_A"] and report["palier"] is None
    _no_mt5_call(launch, report)


def test_a_missing_official_package_refuses(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    def missing() -> object:
        raise OfficialModuleUnavailableError("absent")

    monkeypatch.setattr(d12, "load_official_module", missing)
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["OFFICIAL_PACKAGE_UNAVAILABLE"] and report["mt5_called"] is False


def test_the_process_table_is_read_again_just_before_initialize(launch: Launch) -> None:
    launch.run()
    first = launch.log.index("initialize")
    assert launch.log[first - 1] == "processes"  # rien entre la dernière lecture de la table et ``initialize``
    assert launch.process_reads >= 2  # avant ``initialize``, puis au palier poste qui suit


def test_an_observation_started_after_initialize_stops_with_a_single_shutdown(launch: Launch) -> None:
    def launched() -> None:
        launch.log.append("initialize")
        launch.processes.append(LOOP)

    launch.module.launched = launched
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["OBSERVATION_RUNNING"]
    assert report["mt5_called"] is True  # tentative effective : elle consomme l'exécution unique (§ 6)
    assert launch.module.calls == ["initialize", "shutdown"]


# --- règles d'exclusion, sur des tables synthétiques (§ 7 bis) -------------------------------------------------------


@pytest.mark.parametrize(
    ("table", "reasons"),
    [
        ([], ()),
        ([OWN_WRAPPER, CONSOLE], ()),  # sa propre enveloppe et une console lisible : voie libre
        (
            [UNREADABLE_OTHER],
            (),
        ),  # un autre programme illisible : la règle de D4-bis vaut pour Python, dans l'enveloppe
        ([LOOP], ("OBSERVATION_RUNNING",)),
        ([_line(20, "PowerShell.EXE", "POWERSHELL -File X\\OBSERVATION-LOOP.PS1")], ("OBSERVATION_RUNNING",)),
        ([D11_PS], ("OBSERVATION_RUNNING",)),
        ([D11_PY], ("OBSERVATION_LAUNCHER_RUNNING",)),
        ([UNREADABLE_PS], ("POWERSHELL_UNREADABLE",)),
        ([_line(OWN_PID, "powershell.exe", None)], ()),  # soi-même n'est jamais compté
    ],
)
def test_the_exclusion_rules(table: list[ProcessLine], reasons: tuple[str, ...]) -> None:
    assert d12.exclusion_reasons(table, OWN_PID) == reasons


def test_the_shared_constants_have_the_fiche_values() -> None:
    assert d12.D12_MODULE == "traderia.mt5.d12_launch" == d12.__name__
    assert d12.D12_WRAPPER_SCRIPT == "d12-launch.ps1"
    assert d12.OBSERVATION_LOOP_SCRIPT == "observation-loop.ps1"
    assert d12.OBSERVATION_LAUNCH_MODULE == "traderia.mt5.observation_launch"
    script = (ROOT / "ops" / "windows" / d12.D12_WRAPPER_SCRIPT).read_text(encoding="utf-8-sig")
    assert f"$D12WrapperScript = '{d12.D12_WRAPPER_SCRIPT}'" in script
    assert f"$D12Module = '{d12.D12_MODULE}'" in script
    assert f"$ObservationLoopScript = '{d12.OBSERVATION_LOOP_SCRIPT}'" in script
    assert f"$ObservationLaunchScript = '{d12.OBSERVATION_LAUNCH_SCRIPT}'" in script


# --- liste fermée des symboles (§ 3) ----------------------------------------------------------------------------------


def test_the_symbol_list_is_eurusd_alone_without_gold() -> None:
    assert d12.SYMBOLS == ("EURUSD",)
    assert not [name for name in d12.SYMBOLS for gold in d12.GOLD_NAMES if gold in name.upper()]


def test_an_unknown_symbol_is_reported_unknown_and_nothing_else_is_read(launch: Launch) -> None:
    launch.module.unknown = frozenset({"EURUSD"})
    code, report, _ = launch.run()
    assert code == 0 and report["symbols"] == [{"name": "EURUSD", "known": False}]
    assert launch.module.calls == ["initialize", "terminal_info", "account_info", "symbol_info", "shutdown"]


# --- rapport par liste blanche (§ 8 ; D12-1 à D12-3) ----------------------------------------------------------------


def test_the_characteristics_are_exactly_the_whitelist(launch: Launch) -> None:
    symbol = launch.symbol()
    assert list(symbol["characteristics"]) == list(d12.SYMBOL_FIELDS)
    assert "trade_tick_size" in symbol["characteristics"]  # P2 retenu par le propriétaire le 2026-12-20
    for name in ("trade_tick_value", "spread", "bid", "ask", "last", "volume", "session_open", "price_change"):
        assert name not in symbol["characteristics"]


def test_a_symbol_report_has_exactly_its_keys(launch: Launch) -> None:
    symbol = launch.symbol()
    assert set(symbol) == {
        "name",
        "known",
        "characteristics",
        "ticks",
        "bars_d1",
        "bars_h1",
        "clock_offset",
        "d1_alignment",
    }
    assert all(set(tick) == {"time_msc", "utc_before", "utc_after", "live"} for tick in symbol["ticks"])
    assert set(symbol["bars_d1"]) == set(symbol["bars_h1"]) == {"count", "open_times", "last_error_code"}


def test_the_report_carries_its_origin_and_its_scope(launch: Launch) -> None:
    code, report, _ = launch.run()
    assert code == 0
    assert report["data_origin"] == DataOrigin.SIMULATED.value  # module simulé ; le paquet officiel : voir l'autre test
    assert report["account"] == "compte de démo A"
    assert "ne qualifie ni AC1-15, ni AC1-20, ni AC1-22" in report["scope"]
    assert "ne vaut ni pour R" in report["scope"]
    assert set(report) == {
        "result",
        "data_origin",
        "account",
        "scope",
        "notes",
        "package_version",
        "terminal_build",
        "symbols",
        "mt5_called",
        "attached",
        "account_checked",
    }


def test_a_refusal_carries_its_origin_and_its_scope(launch: Launch) -> None:
    launch.processes = [LOOP]
    _, report, _ = launch.run()
    assert report["data_origin"] == DataOrigin.SIMULATED.value and report["scope"] == d12.SCOPE


def _keys(value: object) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {key for item in value.values() for key in _keys(item)}
    if isinstance(value, list):
        return {key for item in value for key in _keys(item)}
    return set()


def test_no_amount_or_identifier_is_reported(launch: Launch) -> None:
    _, report, output = launch.run()
    forbidden = {"balance", "equity", "margin", "margin_free", "profit", "login", "server", "password", "terminal_path"}
    assert not _keys(report) & forbidden  # à toute profondeur ; ``currency_profit`` est une devise, pas un montant
    for word in ("balance", "equity", "login", "password", "terminal_path"):
        assert word not in json.dumps(report)
    assert "xm-demo-a" not in output and "C:\\TraderIA" not in output


def test_the_times_are_raw_integers_or_explicit_utc(launch: Launch) -> None:
    symbol = launch.symbol()
    for tick in symbol["ticks"]:
        assert isinstance(tick["time_msc"], int)
        assert tick["utc_before"].endswith("+00:00") and tick["utc_after"].endswith("+00:00")
    assert all(isinstance(time_, int) for time_ in symbol["bars_d1"]["open_times"] + symbol["bars_h1"]["open_times"])


# --- mesures : tick vivant ou ancien, résidu (§ 5, R4) ----------------------------------------------------------------


def test_ticks_are_read_five_times_one_second_apart(launch: Launch) -> None:
    symbol = launch.symbol()
    assert launch.sleeps == [d12.TICK_INTERVAL_SECONDS] * (d12.TICK_READS - 1)
    assert [tick["live"] for tick in symbol["ticks"]] == [False, True, True, True, True]


@pytest.mark.parametrize(
    ("offset_ms", "state", "minute", "residual"),
    [
        (0, d12.MEASURED, 0, 0),
        (2 * 3_600_000, d12.MEASURED, 120, 0),
        (2 * 3_600_000 + 59_000, d12.MEASURED, 121, 59_000),
        (2 * 3_600_000 + 60_000, d12.MEASURED, 121, 60_000),
        (2 * 3_600_000 + 61_000, d12.MEASURED_ABNORMAL, 121, 61_000),
        (-(2 * 3_600_000) - 59_000, d12.MEASURED, -121, -59_000),
        (-(2 * 3_600_000) - 61_000, d12.MEASURED_ABNORMAL, -121, -61_000),
    ],
)
def test_the_offset_is_raw_in_milliseconds_with_its_residual(
    launch: Launch, offset_ms: int, state: str, minute: int, residual: int
) -> None:
    launch.module.offset_ms = offset_ms
    offset = launch.symbol()["clock_offset"]
    assert offset == {
        "state": state,
        "offset_ms": offset_ms,
        "nearest_minute": minute,
        "residual_ms": residual,
        "window_ms": 1000,
    }


def test_an_old_tick_does_not_measure_the_offset(launch: Launch) -> None:
    launch.module.offset_ms = None  # marché fermé : heure figée sur la dernière cotation
    symbol = launch.symbol()
    assert symbol["clock_offset"] == {"state": d12.NOT_MEASURED_OLD_TICK}
    assert not any(tick["live"] for tick in symbol["ticks"])


def test_a_missing_tick_does_not_measure_the_offset(launch: Launch) -> None:
    launch.module.ticks_none = True
    symbol = launch.symbol()
    assert symbol["clock_offset"] == {"state": d12.NOT_MEASURED_OLD_TICK}
    assert [tick["time_msc"] for tick in symbol["ticks"]] == [None] * d12.TICK_READS


def test_ticks_too_far_apart_are_never_live() -> None:
    reads = [
        d12._TickRead(1000 * rank, T0 + timedelta(seconds=6 * rank), T0 + timedelta(seconds=6 * rank))
        for rank in range(5)
    ]
    assert d12._live(reads) == [False] * 5


# --- alignement D1 et historique incomplet (§ 5, R2) ----------------------------------------------------------------


def test_the_d1_alignment_gives_the_raw_hour_of_day(launch: Launch) -> None:
    launch.module.bars[D1] = _rows(17, hour=22)
    symbol = launch.symbol()
    assert symbol["d1_alignment"] == {"state": d12.MEASURED, "open_seconds_of_day": [22 * 3600] * 3}
    assert symbol["bars_d1"]["count"] == 3 and symbol["bars_d1"]["last_error_code"] is None


@pytest.mark.parametrize("rows", [None, [], _rows(17, count=1), _rows(17, count=2)])
def test_an_incomplete_history_is_not_measured_and_never_read_again(
    launch: Launch, rows: list[dict[str, Any]] | None
) -> None:
    launch.module.bars[D1] = rows
    symbol = launch.symbol()
    assert symbol["d1_alignment"] == {"state": d12.NOT_MEASURED_HISTORY}
    assert isinstance(symbol["bars_d1"]["last_error_code"], int)
    assert launch.module.calls.count("copy_rates_from_pos") == 2  # aucun second appel de barres
    assert launch.module.calls.count("last_error") == 1  # lu une fois, tout de suite après l'appel en échec
    assert launch.module.calls.index("last_error") == launch.module.calls.index("copy_rates_from_pos") + 1


def test_an_incomplete_h1_history_reads_last_error_once(launch: Launch) -> None:
    launch.module.bars[H1] = None
    symbol = launch.symbol()
    assert symbol["bars_h1"]["count"] == 0 and isinstance(symbol["bars_h1"]["last_error_code"], int)
    assert symbol["d1_alignment"]["state"] == d12.MEASURED
    assert launch.module.calls.count("last_error") == 1


# --- rattachement et fermeture (§ 4 et § 6) -------------------------------------------------------------------------


def test_a_failed_initialize_is_an_effective_attempt_with_one_shutdown(launch: Launch) -> None:
    launch.module.refuse_initialize(-6)
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["ATTACH_FAILED"] and report["mt5_called"] is True
    assert "attach_error_code" in report  # entier brut ou null, jamais interprété
    assert launch.module.calls.count("initialize") == 1 and launch.module.calls.count("shutdown") == 1


def test_a_terminal_refusal_of_d11_stops_with_one_shutdown(launch: Launch) -> None:
    launch.module.terminal["tradeapi_disabled"] = False
    code, report, _ = launch.run()
    assert code == 1 and report["palier"] == "terminal" and report["reasons"] == ["TERMINAL_API_TRADING_NOT_OFF"]
    assert launch.module.calls == ["initialize", "terminal_info", "shutdown"]


def test_the_package_version_and_build_are_reported(launch: Launch) -> None:
    _, report, _ = launch.run()
    assert report["package_version"] is None  # le module simulé n'en porte pas
    assert isinstance(report["terminal_build"], int)


# --- garde du code ---------------------------------------------------------------------------------------------------


def test_the_module_writes_nothing_and_reads_no_secret() -> None:
    source = Path(d12.__file__).read_text("utf-8")
    tree = ast.parse(source)
    calls = [node.func for node in ast.walk(tree) if isinstance(node, ast.Call)]
    methods = {func.attr for func in calls if isinstance(func, ast.Attribute)}
    names = {func.id for func in calls if isinstance(func, ast.Name)}
    assert not methods & {"write_text", "write_bytes", "mkdir", "touch", "unlink", "secret", "get_secret"}
    assert not names & {"open", "print"}  # ``observation.open()`` rattache le terminal : ce n'est pas un fichier
    assert "secret_ref" not in source and "TolererApiServe" not in source


def test_the_reading_writes_no_file(launch: Launch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    before = sorted(tmp_path.rglob("*"))
    launch.run()
    assert sorted(tmp_path.rglob("*")) == before


def test_the_module_is_run_by_hand_only() -> None:
    pyproject = (ROOT / "pyproject.toml").read_text("utf-8")
    assert "d12_launch" not in pyproject
    assert Path(d12.__file__).read_text("utf-8").rstrip().endswith("raise SystemExit(run())")
