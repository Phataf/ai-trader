"""Lanceur d'observation par compte (A, B, C) : liste fermée, isolation, verrou commun ; A inchangé octet pour octet.

Aucun terminal, aucune connexion : module simulé et poste simulé. La première lecture de B, puis de C, demande chacune
une confirmation distincte du propriétaire. R et le laboratoire n'ont pas ce point d'entrée.
"""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

import pytest
import structlog

from tests.fake_broker_support import LOGIN, START
from tests.read_lock_support import (
    close_handle,
    finish,
    fresh_name,
    holder_pid,
    open_process,
    real_kernel,
    start_child,
    terminate_process,
    wait_process,
)
from tests.unit.test_mt5_observation import Bench, Machine, config_a, reasons
from tests.unit.test_mt5_observation_launch import COMPLIANCE, ROOT, Launch
from traderia.core.ports import FixedClock
from traderia.mt5 import d12_launch, read_lock
from traderia.mt5 import observation_launch as observe
from traderia.mt5.accounts import DemoAccountConfig
from traderia.mt5.observation import OBSERVED_ACCOUNT, Observation

pytestmark = pytest.mark.unit

GENERIC: Final = "C:\\Program Files\\MetaTrader 5\\terminal64.exe"
LAUNCHER_SHA256: Final = "65ab71350a57d9cb9adfdfff825271e0804db267ce008dfde08fd4950850d418"
REPORT_A: Final = (
    '{\n  "result": "observ\\u00e9",\n  "data_origin": "SIMULATED",\n  "account": "compte de d\\u00e9mo A",\n'
    '  "controls": "contr\\u00f4les 1 \\u00e0 6 du texte n\\u00b0 2 satisfaits au rattachement",\n'
    '  "trading_rights": "droits de n\\u00e9gociation pr\\u00e9sents",\n'
    '  "authentication": "mot de passe principal d\\u00e9clar\\u00e9 par le propri\\u00e9taire, non prouv\\u00e9 par '
    "l'API\",\n"
    '  "account_trade_allowed": true,\n  "dlls_allowed": false,\n  "terminal_build": 5000,\n'
    '  "symbols": "non lus : leur relev\\u00e9 demande un second feu vert",\n'
    '  "attached": true,\n  "account_checked": true,\n  "balance_read": true\n}\n'
)


def refusal_of_a(origin: str, reason: str, code: str = "") -> str:
    """Le rapport de refus de A, à l'octet près, avant tout rattachement."""
    return (
        f'{{\n  "result": "refus",\n  "data_origin": {origin},\n  "palier": null,\n'
        f'  "reasons": [\n    "{reason}"\n  ],\n{code}'
        '  "attached": false,\n  "account_checked": false,\n  "balance_read": false\n}\n'
    )


def folder(ref: str) -> str:
    return f"C:\\TraderIA\\terminals\\{ref}"


def exe(ref: str) -> str:
    return f"{folder(ref)}\\terminal64.exe"


def config(ref: str, **over: Any) -> DemoAccountConfig:
    base = {"account_ref": ref, "secret_ref": f"{ref}.password", "terminal_path": exe(ref)}
    return config_a(**(base | over))


class AccountLaunch(Launch):
    """Le banc du lanceur, avec le terminal d'un seul compte ouvert."""

    def open(self, ref: str) -> None:
        self.bench.machine.terminals = (exe(ref),)
        self.bench.module.terminal |= {"path": folder(ref), "data_path": folder(ref)}

    def ask(self, *extra: str) -> tuple[int, str]:
        self.capsys.readouterr()
        code = observe.main(["--accounts", str(self.accounts), "--compliance", str(ROOT / COMPLIANCE), *extra])
        captured = self.capsys.readouterr()
        assert str(LOGIN) not in captured.out + captured.err
        return code, captured.out

    def read(self, ref: str) -> tuple[int, dict[str, Any]]:
        code, out = self.ask("--account-ref", ref)
        return code, json.loads(out)


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> AccountLaunch:
    return AccountLaunch(tmp_path, monkeypatch, capsys)


# --- A inchangé -------------------------------------------------------------------------------------------------------


def test_the_report_of_a_is_unchanged_to_the_byte(launch: AccountLaunch) -> None:
    assert launch.ask() == (0, REPORT_A)


def test_a_named_explicitly_gives_the_same_report(launch: AccountLaunch) -> None:
    assert launch.ask("--account-ref", OBSERVED_ACCOUNT) == (0, REPORT_A)


def test_the_loop_command_is_unchanged() -> None:
    """La boucle fige l'empreinte de son lanceur, et ce lanceur ne nomme aucun compte : A reste le défaut."""
    script = ROOT / "ops" / "windows" / "observation-launch.ps1"
    assert hashlib.sha256(script.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")).hexdigest() == (
        LAUNCHER_SHA256
    )
    assert "--account-ref'" not in script.read_text(encoding="utf-8-sig")


def test_a_still_reads_beside_another_terminal(launch: AccountLaunch) -> None:
    launch.bench.machine.terminals = (exe("xm-demo-a"), exe("xm-demo-b"), GENERIC)
    assert launch.ask()[0] == 0


# --- liste fermée -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("ref", "label"), [("xm-demo-b", "compte de démo B"), ("xm-demo-c", "compte de démo C")])
def test_b_and_c_are_read_under_their_own_label(launch: AccountLaunch, ref: str, label: str) -> None:
    launch.write(config_a(login=1), config(ref))
    launch.open(ref)
    code, report = launch.read(ref)
    assert (code, report["result"], report["account"]) == (0, "observé", label)
    assert report == json.loads(REPORT_A) | {"account": label, "mt5_called": True}
    assert launch.bench.module.initialize_args == [{"path": exe(ref), "timeout": 60_000, "portable": True}]


@pytest.mark.parametrize("ref", ["xm-demo-r", "xm-demo-lab", "xm-demo-z", "XM-DEMO-B", ""])
def test_any_other_account_is_refused_before_everything(launch: AccountLaunch, ref: str) -> None:
    with pytest.raises(SystemExit) as stopped:
        launch.ask("--account-ref", ref)
    assert stopped.value.code == 2 and "invalid choice" in launch.capsys.readouterr().err
    assert launch.loaded == 0 and launch.lock.calls == []


@pytest.mark.parametrize("ref", ["xm-demo-r", "xm-demo-lab", "xm-demo-z"])
def test_the_observation_itself_refuses_an_account_out_of_the_list(ref: str) -> None:
    bench = Bench()
    assert reasons(
        lambda: Observation(
            bench.spy, config(ref), bench.limiter, machine=Machine(), clock=FixedClock(START), account=ref
        )
    ) == ("ACCOUNT_NOT_OBSERVABLE",)


def test_the_observation_refuses_another_account_than_the_one_asked() -> None:
    bench = Bench()
    assert reasons(
        lambda: Observation(
            bench.spy,
            config("xm-demo-c"),
            bench.limiter,
            machine=Machine(),
            clock=FixedClock(START),
            account="xm-demo-b",
        )
    ) == ("ACCOUNT_NOT_OBSERVABLE",)


@pytest.mark.parametrize(
    ("ref", "reason"), [("xm-demo-b", "ACCOUNT_B_NOT_CONFIGURED"), ("xm-demo-c", "ACCOUNT_C_NOT_CONFIGURED")]
)
def test_an_account_missing_from_the_file_is_named(launch: AccountLaunch, ref: str, reason: str) -> None:
    code, report = launch.read(ref)
    assert (code, report["reasons"], report["data_origin"], launch.loaded) == (1, [reason], None, 0)


# --- mt5_called : B et C seulement ------------------------------------------------------------------------------------


def lock_held(launch: AccountLaunch) -> None:
    launch.lock.outcome = read_lock.WAIT_TIMEOUT


def initialize_fails(launch: AccountLaunch) -> None:
    launch.bench.module.refuse_initialize(-10005)
    launch.bench.module._set_error(-10005)


def initialize_raises(launch: AccountLaunch) -> None:
    launch.bench.module.raising = "initialize"


def another_account(launch: AccountLaunch) -> None:
    launch.write(config("xm-demo-b", login=LOGIN + 1), config("xm-demo-c", login=LOGIN + 1, server="Autre"))


def algo_trading_on(launch: AccountLaunch) -> None:
    launch.bench.module.terminal["tradeapi_disabled"] = False


def terminal_opened_meanwhile(launch: AccountLaunch) -> None:
    def opened() -> None:
        launch.bench.machine.terminals += (GENERIC,)

    launch.bench.module.launched = opened


def server_listening(launch: AccountLaunch) -> None:
    launch.bench.machine.ports = (22345,)


def terminal_closed(launch: AccountLaunch) -> None:
    launch.bench.machine.terminals = ()


def not_alone(launch: AccountLaunch) -> None:
    launch.bench.machine.terminals += (GENERIC,)


def wrong_folder(launch: AccountLaunch) -> None:
    launch.write(
        *(config(ref, login=login, terminal_path=GENERIC + ref) for ref, login in (("xm-demo-b", 1), ("xm-demo-c", 2)))
    )


def not_declared(launch: AccountLaunch) -> None:
    launch.write(config_a())


@pytest.mark.parametrize("ref", ["xm-demo-b", "xm-demo-c"])
@pytest.mark.parametrize(
    ("prepare", "reason", "called"),
    [
        (initialize_fails, "ATTACH_FAILED", True),
        (initialize_raises, "UNEXPECTED_FAILURE", True),
        (another_account, "ACCOUNT_LOGIN_MISMATCH", True),
        (algo_trading_on, "TERMINAL_API_TRADING_NOT_OFF", True),
        (terminal_opened_meanwhile, "TERMINAL_NOT_ALONE", True),
        (server_listening, "INTERNAL_SERVER_LISTENING", False),
        (terminal_closed, "TERMINAL_NOT_RUNNING", False),
        (not_alone, "TERMINAL_NOT_ALONE", False),
        (wrong_folder, "TERMINAL_NOT_DEDICATED", False),
        (not_declared, "NOT_CONFIGURED", False),
        (lock_held, "READ_LOCK_HELD", False),
    ],
)
def test_a_refusal_of_b_or_c_says_whether_mt5_was_called(
    launch: AccountLaunch, ref: str, prepare: Callable[[AccountLaunch], None], reason: str, called: bool
) -> None:
    """Vrai dès l'appel à ``initialize``, même s'il lève ou échoue ; faux pour tout refus antérieur."""
    launch.write(*(config(name, login=LOGIN if name == ref else 1) for name in ("xm-demo-b", "xm-demo-c")))
    launch.open(ref)
    prepare(launch)
    with structlog.testing.capture_logs():
        code, report = launch.read(ref)
    assert code == 1 and any(reason in found for found in report["reasons"])
    assert report["mt5_called"] is called
    assert ("initialize" in launch.bench.module.calls) is called
    assert (report["attached"] or "attach_error_code" in report) is called  # les deux champs qui le confirment


def test_a_missing_package_is_a_refusal_without_any_call(
    launch: AccountLaunch, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing() -> object:
        raise observe.OfficialModuleUnavailableError

    monkeypatch.setattr(observe, "load_official_module", missing)
    launch.write(config("xm-demo-b"))
    code, report = launch.read("xm-demo-b")
    assert (code, report["reasons"], report["mt5_called"]) == (1, ["OFFICIAL_PACKAGE_UNAVAILABLE"], False)


@pytest.mark.parametrize(
    ("prepare", "expected"),
    [
        (lock_held, refusal_of_a("null", "READ_LOCK_HELD")),
        (
            initialize_fails,
            refusal_of_a('"SIMULATED"', "ATTACH_FAILED", '  "attach_error_code": -10005,\n'),
        ),
    ],
)
def test_a_refusal_of_a_is_unchanged_to_the_byte(
    launch: AccountLaunch, prepare: Callable[[AccountLaunch], None], expected: str
) -> None:
    """L'interface refuse tout champ inconnu dans le rapport de A : ``mt5_called`` n'y entre pas."""
    prepare(launch)
    assert launch.ask() == (1, expected)


# --- isolation : un compte, un terminal -------------------------------------------------------------------------------


@pytest.mark.parametrize("option", ["--account", "--acc", "--compl"])
def test_no_option_is_ever_abbreviated(launch: AccountLaunch, option: str) -> None:
    """Une option tronquée remplacerait sans bruit le fichier des comptes ou celui des débits."""
    with pytest.raises(SystemExit) as stopped:
        launch.ask(option, "xm-demo-b")
    assert stopped.value.code == 2
    assert launch.loaded == 0 and launch.lock.calls == []


def test_the_folder_must_carry_the_name_of_the_account_asked(launch: AccountLaunch) -> None:
    launch.write(config("xm-demo-b", terminal_path=exe("xm-demo-c")))
    launch.open("xm-demo-c")
    code, report = launch.read("xm-demo-b")
    assert (code, report["reasons"]) == (1, ["TERMINAL_NOT_DEDICATED"])
    assert launch.bench.module.calls == []


def test_the_account_of_c_opened_in_the_terminal_of_b_is_refused(launch: AccountLaunch) -> None:
    launch.write(config("xm-demo-b", login=LOGIN + 1))  # le terminal de B porte un autre compte
    launch.open("xm-demo-b")
    code, report = launch.read("xm-demo-b")
    assert (code, report["reasons"], report["account_checked"]) == (1, ["ACCOUNT_LOGIN_MISMATCH"], False)
    assert launch.bench.module.calls[-1] == "shutdown"


@pytest.mark.parametrize("asked", ["xm-demo-a", "xm-demo-b"])
def test_one_account_declared_under_two_names_is_refused(launch: AccountLaunch, asked: str) -> None:
    launch.write(config("xm-demo-a"), config("xm-demo-b"))
    launch.open(asked)
    code, report = launch.read(asked)
    assert (code, report["reasons"], launch.loaded) == (1, ["ACCOUNT_DECLARED_TWICE"], 0)


def test_unfilled_entries_are_not_twins(launch: AccountLaunch) -> None:
    launch.write(config("xm-demo-a"), config("xm-demo-b", login=0, server=""), config("xm-demo-c", login=0, server=""))
    assert launch.ask()[0] == 0


@pytest.mark.parametrize("asked", ["xm-demo-a", "xm-demo-b"])
def test_one_terminal_for_two_accounts_is_refused(launch: AccountLaunch, asked: str) -> None:
    launch.write(config(asked), config("xm-demo-c", login=1, terminal_path=exe(asked).upper()))
    launch.open(asked)
    code, report = launch.read(asked)
    assert (code, report["reasons"], launch.loaded) == (1, ["TERMINAL_SHARED"], 0)


@pytest.mark.parametrize("other", [exe("xm-demo-a"), GENERIC])
def test_b_is_never_read_beside_another_terminal(launch: AccountLaunch, other: str) -> None:
    launch.write(config("xm-demo-b"))
    launch.open("xm-demo-b")
    launch.bench.machine.terminals += (other,)
    code, report = launch.read("xm-demo-b")
    assert (code, report["palier"], report["reasons"]) == (1, "poste", ["TERMINAL_NOT_ALONE"])
    assert "initialize" not in launch.bench.module.calls


# --- D12, verrou, journaux --------------------------------------------------------------------------------------------


def test_d12_stays_on_a() -> None:
    bench = Bench()
    assert reasons(
        lambda: d12_launch.D12Observation(
            d12_launch.Gate(bench.spy),
            config("xm-demo-b"),
            bench.limiter,
            machine=Machine(),
            clock=FixedClock(START),
            processes=lambda: (),
            own_pid=1,
            official=False,
        )
    ) == ("ACCOUNT_NOT_OBSERVABLE",)


@pytest.mark.parametrize("outcome", [read_lock.WAIT_OBJECT_0, read_lock.WAIT_TIMEOUT])
@pytest.mark.parametrize(
    ("declared", "reason"),
    [
        ([config("xm-demo-b", login=0, server="")], "CONFIGURATION_REFUSED"),
        ([config("xm-demo-c")], "ACCOUNT_B_NOT_CONFIGURED"),
    ],
)
def test_b_not_filled_or_absent_is_refused_before_the_lock(
    launch: AccountLaunch, outcome: int, declared: list[DemoAccountConfig], reason: str
) -> None:
    """Le fichier des comptes n'est pas une lecture MT5 : B et C l'examinent avant le verrou ; A garde son ordre."""
    launch.lock.outcome = outcome
    launch.write(*declared)
    code, report = launch.read("xm-demo-b")
    assert (code, report["reasons"], report["data_origin"], report["attached"]) == (1, [reason], None, False)
    assert launch.lock.calls == [] and launch.loaded == 0


def test_a_reading_in_progress_refuses_b_before_the_package(launch: AccountLaunch) -> None:
    launch.lock.outcome = read_lock.WAIT_TIMEOUT
    launch.write(config("xm-demo-b"))
    launch.open("xm-demo-b")
    code, report = launch.read("xm-demo-b")
    assert (code, report["reasons"], report["palier"]) == (1, ["READ_LOCK_HELD"], None)
    assert launch.loaded == 0


@pytest.mark.windows
def test_the_real_lock_held_elsewhere_refuses_b(launch: AccountLaunch, monkeypatch: pytest.MonkeyPatch) -> None:
    name = fresh_name()
    monkeypatch.setattr(read_lock, "READ_LOCK_NAME", name)
    monkeypatch.setattr(read_lock, "_kernel", real_kernel)
    launch.write(config("xm-demo-b"))
    launch.open("xm-demo-b")
    child = start_child("read_lock_child", "hold", name)
    holder = open_process(holder_pid(child))
    try:
        assert launch.read("xm-demo-b")[1]["reasons"] == ["READ_LOCK_HELD"]
    finally:
        terminate_process(holder)
        wait_process(holder)
        close_handle(holder)
        finish(child)
    assert launch.read("xm-demo-b")[0] == 0


@pytest.mark.parametrize(
    ("argv", "service"),
    [
        ([], "observation-account-a"),
        (["--account-ref", "xm-demo-b"], "observation-account-b"),
        (["--account-ref=xm-demo-c"], "observation-account-c"),
    ],
)
def test_the_logs_name_the_account_read(monkeypatch: pytest.MonkeyPatch, argv: list[str], service: str) -> None:
    seen: list[object] = []
    monkeypatch.setattr(sys, "argv", ["observation_launch", *argv])
    monkeypatch.setattr(observe, "configure_logging", lambda **kwargs: seen.append(kwargs["service"]))
    monkeypatch.setattr(observe, "main", lambda: 0)
    assert observe.run() == 0 and seen == [service]
