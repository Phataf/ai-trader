"""Lecture unique des caractéristiques d'exécution de R (``traderia.mt5.r_symbol_launch``), sur le module simulé.

Aucun terminal, aucune connexion. Ce que ces essais ne prouvent pas : ce que le vrai terminal rend pour ce symbole, que
seule une lecture confirmée par le propriétaire dira.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any, Final

import pytest
import structlog
import yaml

from tests.fake_broker_support import FX, LOGIN, SERVER, START
from tests.read_lock_support import ScriptedKernel, fresh_name
from tests.unit.test_mt5_observation import WRITES, Spy, config_a
from tests.unit.test_mt5_observation import Bench as ObservationBench
from tests.unit.test_mt5_observation import reasons as stop_reasons
from tests.unit.test_mt5_observation_accounts import GENERIC, config, exe, folder
from tests.unit.test_mt5_observation_launch import COMPLIANCE, ROOT
from traderia.config import ConfigError
from traderia.config.symbols import EUR_USD, DeclaredSymbol, DeclaredSymbols
from traderia.control.risk.sizing import ACCEPTANCE_ACCOUNT
from traderia.core.ports import FixedClock
from traderia.mt5 import d12_launch, histo_launch, prepare, read_lock
from traderia.mt5 import r_symbol_launch as reader
from traderia.mt5.d12_launch import ForbiddenCallError
from traderia.mt5.observation import OBSERVABLE_ACCOUNTS, Observation
from traderia.mt5.official import OfficialModuleUnavailableError

pytestmark = pytest.mark.unit

R: Final = reader.ACCOUNT_R
READING: Final = [
    "initialize",
    "terminal_info",
    "account_info",
    "symbol_info",
    "terminal_info",
    "account_info",
    "shutdown",
]
NOT_CALLED: Final = {"mt5_called": False, "attached": False, "account_checked": False}
PRICES: Final = ("bid", "ask", "last", "bidhigh", "bidlow", "askhigh", "asklow", "session_open", "price_change")
ASKED: Final = {  # écrite ici, et non lue dans le code : un champ ajouté là-bas doit rougir ici
    "trade_exemode",
    "volume_min",
    "volume_max",
    "volume_step",
    "trade_stops_level",
    "trade_freeze_level",
    "filling_mode",
    "trade_mode",
    "order_mode",
    "expiration_mode",
}


def declared(symbol: str | None) -> DeclaredSymbols:
    sheet = {} if symbol is None else {EUR_USD: _constat(symbol)}
    return DeclaredSymbols(accounts={R: sheet}, sha256="0" * 64)


def _constat(symbol: str) -> DeclaredSymbol:
    return DeclaredSymbol(symbol=symbol, observed_on=date(2026, 12, 25), evidence="constat fictif")


class Launch:
    """Le terminal de R ouvert, seul ; le compte et le symbole sont ceux du faux courtier."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        self.capsys, self.monkeypatch = capsys, monkeypatch
        base = ObservationBench()
        self.module, self.machine, self.limiter = base.module, base.machine, base.limiter
        self.machine.terminals = (exe(R),)
        self.module.terminal |= {"path": folder(R), "data_path": folder(R)}
        self.spy = Spy(self.module)
        self.accounts = tmp_path / "accounts.yaml"
        self.write(config(R))
        self.symbols = declared(FX)
        self.loaded = 0
        self.logs: list[Any] = []

        def module() -> object:
            self.loaded += 1
            return self.spy

        monkeypatch.setattr(reader, "load_official_module", module)
        monkeypatch.setattr(reader, "load_declared_symbols", lambda: self.symbols)
        monkeypatch.setattr(reader, "local_machine", lambda: self.machine)
        monkeypatch.setattr(reader, "build_limiter", lambda _: self.limiter)
        self.lock = ScriptedKernel()  # nom de test et faux noyau, jamais le vrai verrou
        monkeypatch.setattr(read_lock, "READ_LOCK_NAME", fresh_name())
        monkeypatch.setattr(read_lock, "_kernel", lambda: self.lock)

    def write(self, *configs: Any) -> None:
        entries = [one.model_dump(mode="json") for one in configs]
        self.accounts.write_text(yaml.safe_dump({"accounts": entries}), encoding="utf-8")

    def answer(self, change: Callable[[Any], None]) -> None:
        """Change la fiche que le module rend."""
        original = self.module.symbol_info

        def symbol_info(symbol: str) -> Any:
            info = original(symbol)
            change(info)
            return info

        self.monkeypatch.setattr(self.module, "symbol_info", symbol_info)

    def run(self, *extra: str) -> tuple[int, dict[str, Any]]:
        self.capsys.readouterr()
        with structlog.testing.capture_logs() as self.logs:
            code = reader.main(["--accounts", str(self.accounts), "--compliance", str(ROOT / COMPLIANCE), *extra])
        captured = self.capsys.readouterr()
        shown = captured.out + captured.err + repr(self.logs)
        assert str(LOGIN) not in shown and SERVER not in shown
        return code, json.loads(captured.out)

    def refused(self, tier: str | None, *reasons: str) -> dict[str, Any]:
        code, report = self.run()
        assert (code, report["result"], report["palier"], report["reasons"]) == (1, "refus", tier, list(reasons))
        assert report["data_origin"] is None
        assert "characteristics" not in report and "meaning" not in report
        return report


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Launch:
    return Launch(tmp_path, monkeypatch, capsys)


# --- ce qui est rendu, et rien d'autre --------------------------------------------------------------------------------


def test_the_report_holds_the_asked_characteristics_and_nothing_else(launch: Launch) -> None:
    assert launch.run() == (
        0,
        {
            "result": "lu",
            "data_origin": "SIMULATED",
            "account": "compte de démo R",
            "scope": reader.SCOPE,
            "symbol": FX,
            "characteristics": {
                "trade_exemode": 2,
                "volume_min": 0.01,
                "volume_max": 50.0,
                "volume_step": 0.01,
                "trade_stops_level": 10,
                "trade_freeze_level": 5,
                "filling_mode": 3,
                "trade_mode": 4,
                "order_mode": 127,
                "expiration_mode": 15,
            },
            "meaning": {
                "trade_exemode": "MARKET",
                "filling_mode": "FOK, IOC",
                "trade_mode": "FULL",
                "order_mode": "MARKET, LIMIT, STOP, STOP_LIMIT, SL, TP, CLOSE_BY",
                "expiration_mode": "GTC, DAY, SPECIFIED, SPECIFIED_DAY",
            },
            "answers": {
                "limit_buy": "oui",
                "limit_sell": "oui",
                "stop_with_the_order": "oui",
                "end_at_an_exact_time": "oui",
            },
            "complete": True,
            "mt5_called": True,
            "attached": True,
            "account_checked": True,
        },
    )


def test_no_other_field_of_the_sheet_reaches_the_output(launch: Launch) -> None:
    """Chaque autre champ de la fiche, prix compris, porte une valeur témoin : ni son nom ni sa valeur ne sort."""
    witnesses: dict[str, float] = {}

    def mark(info: Any) -> None:
        others = {*vars(info), *PRICES} - {*ASKED, "name", "visible"}
        for rank, name in enumerate(sorted(others)):
            witnesses[name] = 90_000.5 + rank
            setattr(info, name, witnesses[name])

    launch.answer(mark)
    code, report = launch.run()
    shown = json.dumps(report) + repr(launch.logs)
    assert code == 0 and set(PRICES) <= set(witnesses)
    assert set(report["characteristics"]) == ASKED
    assert [name for name, value in witnesses.items() if f'"{name}"' in shown or str(value) in shown] == []


@pytest.mark.parametrize(
    ("field", "raw", "meaning"),
    [
        ("trade_exemode", 0, "REQUEST"),
        ("trade_exemode", 1, "INSTANT"),
        ("trade_exemode", 2, "MARKET"),
        ("trade_exemode", 3, "EXCHANGE"),
        ("trade_exemode", 7, "inconnue (7)"),
        ("trade_mode", 0, "DISABLED"),
        ("trade_mode", 1, "LONG_ONLY"),
        ("trade_mode", 2, "SHORT_ONLY"),
        ("trade_mode", 3, "CLOSE_ONLY"),
        ("trade_mode", 4, "FULL"),
        ("trade_mode", 5, "inconnue (5)"),
        ("trade_mode", -1, "inconnue (-1)"),
        ("trade_mode", 4.0, "inconnue (4.0)"),
        ("filling_mode", 0, "aucun drapeau"),
        ("filling_mode", 1, "FOK"),
        ("filling_mode", 2, "IOC"),
        ("filling_mode", 4, "BOC"),
        ("filling_mode", 8, "inconnue (8)"),
        ("filling_mode", 9, "FOK, inconnue (8)"),
        ("filling_mode", -1, "inconnue (-1)"),
        ("filling_mode", 2.0, "inconnue (2.0)"),
        ("order_mode", 17, "MARKET, SL"),
        ("order_mode", 46, "LIMIT, STOP, STOP_LIMIT, TP"),
        ("order_mode", 64, "CLOSE_BY"),
        ("order_mode", 128, "inconnue (128)"),
    ],
)
def test_a_code_is_named_from_a_table_and_an_unknown_one_keeps_its_number(
    launch: Launch, field: str, raw: float, meaning: str
) -> None:
    launch.answer(lambda info: setattr(info, field, raw))
    code, report = launch.run()
    assert (code, report["meaning"][field], report["characteristics"][field]) == (0, meaning, raw)
    assert report["complete"] is True


def test_the_directions_are_those_the_preparation_of_an_order_accepts() -> None:
    assert {reader.TRADE_MODES[code] for code in prepare._ENTRY_SIDES} == {"LONG_ONLY", "SHORT_ONLY", "FULL"}


@pytest.mark.parametrize("value", [True, "2", None, math.nan, math.inf, [2]])
def test_an_unreadable_value_is_never_guessed(launch: Launch, value: object) -> None:
    spoiled = ("trade_exemode", "trade_stops_level", "order_mode")

    def spoil(info: Any) -> None:
        for name in spoiled:
            setattr(info, name, value)

    launch.answer(spoil)
    code, report = launch.run()
    assert (code, report["complete"]) == (0, False)
    assert [report["characteristics"][name] for name in spoiled] == [None, None, None]
    assert report["meaning"] == {
        "trade_exemode": None,
        "filling_mode": "FOK, IOC",
        "trade_mode": "FULL",
        "order_mode": None,
        "expiration_mode": "GTC, DAY, SPECIFIED, SPECIFIED_DAY",
    }
    assert report["characteristics"]["volume_min"] == 0.01


def test_a_missing_field_is_told_as_missing(launch: Launch) -> None:
    launch.answer(lambda info: delattr(info, "trade_freeze_level"))
    _, report = launch.run()
    assert report["characteristics"]["trade_freeze_level"] is None and report["complete"] is False


def test_the_origin_is_the_one_the_attachment_established(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le lanceur ne choisit pas la provenance : il recopie celle du rattachement, qui dépend du seul paquet."""
    monkeypatch.setattr(reader, "is_official_module", lambda module: module is launch.spy)
    _, report = launch.run()
    assert report["data_origin"] not in (None, "SIMULATED")


# --- ce qui est appelé, et rien d'autre -------------------------------------------------------------------------------


def test_the_calls_are_exactly_these_and_the_lock_is_given_back_last(launch: Launch) -> None:
    launch.run()
    assert launch.module.calls == READING
    assert launch.lock.calls == ["session", "create", "wait", "release", "close"]
    assert launch.module.initialize_args == [{"path": exe(R), "timeout": 60_000, "portable": True}]


def test_nothing_else_is_ever_asked_of_the_module(launch: Launch) -> None:
    launch.run()
    asked = {name for name in launch.spy.asked if not name.startswith("__")}
    assert asked <= set(reader.MT5_FUNCTIONS) and not asked & set(WRITES)
    assert not launch.module.sent


@pytest.mark.parametrize(
    "name",
    [
        "order_send",
        "order_check",
        "order_calc_margin",
        "symbol_select",
        "symbols_get",
        "symbol_info_tick",
        "copy_rates_from_pos",
        "positions_get",
        "orders_get",
        "history_orders_get",
        "history_deals_get",
        "login",
    ],
)
def test_any_other_function_raises_without_reaching_the_module(launch: Launch, name: str) -> None:
    gate = reader.RGate(launch.spy)
    with pytest.raises(ForbiddenCallError):
        getattr(gate, name)()
    assert launch.spy.asked == set() and gate.called == []


@pytest.mark.parametrize(("name", "arguments"), [("initialize", (exe(R),)), ("symbol_info", (FX,))])
def test_an_attachment_and_a_sheet_are_asked_once_at_most(launch: Launch, name: str, arguments: tuple[str]) -> None:
    gate = reader.RGate(launch.spy)
    getattr(gate, name)(*arguments)
    with pytest.raises(ForbiddenCallError):
        getattr(gate, name)(*arguments)
    assert launch.module.calls.count(name) == 1


# --- le symbole -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (lambda info: setattr(info, "name", FX + "#"), "SYMBOL_OTHER_NAME"),
        (lambda info: setattr(info, "name", FX + " "), "SYMBOL_OTHER_NAME"),
        (lambda info: setattr(info, "name", FX.lower()), "SYMBOL_OTHER_NAME"),
        (lambda info: setattr(info, "visible", False), "SYMBOL_NOT_VISIBLE"),
        (lambda info: delattr(info, "visible"), "SYMBOL_NOT_VISIBLE"),
    ],
)
def test_a_symbol_that_is_not_the_declared_one_on_screen_is_refused(
    launch: Launch, change: Callable[[Any], None], reason: str
) -> None:
    launch.answer(change)
    report = launch.refused("symbole", reason)
    assert report["mt5_called"] and launch.module.calls[-2:] == ["symbol_info", "shutdown"]


def test_a_symbol_the_terminal_does_not_know_is_refused_and_never_added(launch: Launch) -> None:
    launch.symbols = declared("AUTRE")
    launch.refused("symbole", "SYMBOL_UNKNOWN")
    assert launch.module.calls.count("symbol_info") == 1 and "symbol_select" not in launch.spy.asked


def test_the_reader_never_brings_a_name_closer_to_another() -> None:
    """La règle que ``test_config_symbols`` tient pour les autres lecteurs de la déclaration."""
    assert "normalize_symbol_name" not in Path(reader.__file__).read_text(encoding="utf-8")


def test_without_a_declared_symbol_nothing_is_tried(launch: Launch) -> None:
    launch.symbols = declared(None)
    report = launch.refused(None, "SYMBOL_NOT_DECLARED")
    assert launch.loaded == 0 and launch.lock.calls == []
    assert {name: report[name] for name in NOT_CALLED} == NOT_CALLED


def test_an_invalid_declaration_is_refused_without_its_text(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    def invalid() -> DeclaredSymbols:
        raise ConfigError("texte-du-fichier")

    monkeypatch.setattr(reader, "load_declared_symbols", invalid)
    report = launch.refused(None, "SYMBOLS_REFUSED")
    assert "texte-du-fichier" not in json.dumps(report) + repr(launch.logs)


# --- R, et lui seul ---------------------------------------------------------------------------------------------------


def test_the_account_is_the_one_of_the_technical_orders() -> None:
    assert R == ACCEPTANCE_ACCOUNT


def test_only_this_reading_departs_from_the_closed_list() -> None:
    """La liste de l'observation refuse toujours R ; aucune autre lecture ne porte la sienne."""
    assert Observation.ACCOUNTS == OBSERVABLE_ACCOUNTS and R not in OBSERVABLE_ACCOUNTS
    known = {d12_launch.D12Observation, histo_launch.HistoObservation, reader.RObservation}
    found = {one for one in Observation.__subclasses__() if one.__module__.startswith("traderia.")}
    assert found == known
    assert {one for one in found if one.ACCOUNTS != OBSERVABLE_ACCOUNTS} == {reader.RObservation}
    assert reader.RObservation.ACCOUNTS == (R,)


def test_no_option_names_another_account(launch: Launch) -> None:
    with pytest.raises(SystemExit) as stopped:
        launch.run("--account-ref", OBSERVABLE_ACCOUNTS[0])
    assert stopped.value.code == 2 and launch.loaded == 0


def test_a_file_without_r_is_refused_before_everything(launch: Launch) -> None:
    launch.write(config_a())
    launch.refused(None, "ACCOUNT_R_NOT_CONFIGURED")
    assert launch.loaded == 0 and launch.lock.calls == []


@pytest.mark.parametrize(
    ("shown", "reason"),
    [
        ({"login": LOGIN + 1}, "ACCOUNT_LOGIN_MISMATCH"),
        ({"trade_mode": 2}, "ACCOUNT_REAL_REFUSED"),
        ({"trade_mode": 1}, "ACCOUNT_CONTEST_REFUSED"),
    ],
)
def test_another_account_in_the_terminal_stops_before_the_symbol(
    launch: Launch, shown: dict[str, Any], reason: str
) -> None:
    launch.module.account_override |= shown
    report = launch.refused("compte", reason)
    assert "symbol_info" not in launch.module.calls and report["account_checked"] is False


@pytest.mark.parametrize("other", [GENERIC, exe(OBSERVABLE_ACCOUNTS[0])], ids=["standard", "other-account"])
def test_beside_another_terminal_nothing_is_called(launch: Launch, other: str) -> None:
    launch.machine.terminals = (exe(R), other)
    report = launch.refused("poste", "TERMINAL_NOT_ALONE")
    assert launch.module.calls == [] and report["mt5_called"] is False


def test_a_closed_terminal_is_never_started(launch: Launch) -> None:
    launch.machine.terminals = ()
    launch.refused("poste", "TERMINAL_NOT_RUNNING")
    assert launch.module.calls == []


# --- aucune relance, et rien de gardé après un changement -------------------------------------------------------------


def test_algo_trading_left_on_stops_before_the_symbol(launch: Launch) -> None:
    launch.module.terminal["tradeapi_disabled"] = False
    launch.refused("terminal", "TERMINAL_API_TRADING_NOT_OFF")
    assert "symbol_info" not in launch.module.calls


def test_a_sheet_asked_before_the_attachment_is_refused(launch: Launch) -> None:
    observation = reader.RObservation(
        reader.RGate(launch.spy),
        config(R),
        launch.limiter,
        machine=launch.machine,
        clock=FixedClock(START),
        official=False,
    )
    assert stop_reasons(lambda: observation.characteristics(FX)) == ("NOT_OPEN",)
    assert launch.module.calls == []


def test_an_account_changed_during_the_sheet_throws_it_away(launch: Launch) -> None:
    launch.answer(lambda _: launch.module.account_override.update(login=LOGIN + 1))
    report = launch.refused("compte", "ACCOUNT_LOGIN_MISMATCH")
    assert report["mt5_called"] and launch.module.calls == READING


def test_a_terminal_restarted_during_the_sheet_throws_it_away(launch: Launch) -> None:
    def restart(_: Any) -> None:
        launch.machine.started += 1

    launch.answer(restart)
    launch.refused("poste", "UNEXPECTED_LAUNCH")


def test_a_refused_attachment_is_told_with_its_code_and_never_tried_again(launch: Launch) -> None:
    launch.module.refuse_initialize(-10005)
    launch.module._set_error(-10005)
    report = launch.refused(None, "ATTACH_FAILED")
    assert (report["attach_error_code"], report["mt5_called"], report["attached"]) == (-10005, True, False)
    assert launch.module.calls.count("initialize") == 1


@pytest.mark.parametrize("name", ["initialize", "symbol_info"])
def test_an_unexpected_failure_ends_the_reading_at_once(launch: Launch, name: str) -> None:
    launch.module.raising = name
    report = launch.refused(None, "UNEXPECTED_FAILURE")
    assert report["mt5_called"] and launch.module.calls.count(name) == 1
    assert launch.module.calls[-1] == "shutdown"
    assert launch.lock.calls[-2:] == ["release", "close"]


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [(read_lock.WAIT_TIMEOUT, "READ_LOCK_HELD"), (read_lock.WAIT_FAILED, "READ_LOCK_UNAVAILABLE")],
)
def test_beside_another_reading_nothing_is_loaded(launch: Launch, outcome: int, reason: str) -> None:
    launch.lock.outcome = outcome
    launch.refused(None, reason)
    assert launch.loaded == 0 and launch.module.calls == []


def test_without_the_official_package_nothing_is_called(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    def absent() -> object:
        raise OfficialModuleUnavailableError("texte-du-paquet")

    monkeypatch.setattr(reader, "load_official_module", absent)
    report = launch.refused(None, "OFFICIAL_PACKAGE_UNAVAILABLE")
    assert report["mt5_called"] is False and "texte-du-paquet" not in repr(launch.logs)
