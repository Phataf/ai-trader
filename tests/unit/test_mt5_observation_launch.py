"""Lanceur ``python -m traderia.mt5.observation_launch`` (texte n° 2, approuvé avec 2-a), sur le module simulé.

Aucun terminal. La première exécution réelle demande un feu vert distinct du propriétaire. Le lanceur s'en tient aux
faits du rattachement : ni symbole, ni fiche, ni prix (second feu vert). Il ne lit jamais le coffre, n'écrit rien, et
sort avec un code non nul à chaque refus.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest
import structlog
import yaml

from tests.fake_broker_support import LOGIN, SERVER
from tests.mt5_support import policy
from tests.read_lock_support import ScriptedKernel, fresh_name
from tests.unit.test_mt5_observation import EXE, Bench, config_a
from traderia.core.contracts.enums import DataOrigin
from traderia.mt5 import observation_launch as observe
from traderia.mt5 import read_lock
from traderia.mt5.host import LocalMachine
from traderia.mt5.observation import (
    AUTHENTICATION,
    MARKET_FUNCTIONS,
    ObservationFacts,
    ObservationStoppedError,
    Progress,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]


class Launch:
    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], **over: Any
    ) -> None:
        self.capsys = capsys
        self.bench = Bench(**over)
        self.accounts = tmp_path / "accounts.yaml"
        self.write(config_a())
        self.loaded = 0
        self.logs: list[Any] = []

        def module() -> object:
            self.loaded += 1
            return self.bench.spy

        monkeypatch.setattr(observe, "load_official_module", module)
        monkeypatch.setattr(observe, "local_machine", lambda: self.bench.machine)
        monkeypatch.setattr(observe, "build_limiter", lambda _: self.bench.limiter)
        self.lock = ScriptedKernel()  # verrou des lectures : nom de test et faux noyau, jamais le vrai nom
        monkeypatch.setattr(read_lock, "READ_LOCK_NAME", fresh_name())
        monkeypatch.setattr(read_lock, "_kernel", lambda: self.lock)

    def write(self, *configs: Any) -> None:
        entries = [c.model_dump(mode="json") for c in configs]
        self.accounts.write_text(yaml.safe_dump({"accounts": entries}), encoding="utf-8")

    def run(self) -> tuple[int, dict[str, Any], str]:
        self.capsys.readouterr()
        with structlog.testing.capture_logs() as self.logs:
            code = observe.main(["--accounts", str(self.accounts), "--compliance", str(ROOT / COMPLIANCE)])
        captured = self.capsys.readouterr()
        output = captured.out + captured.err
        assert str(LOGIN) not in output and SERVER not in output
        return code, json.loads(captured.out), output


COMPLIANCE = Path("config/compliance.yaml")


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Launch:
    return Launch(tmp_path, monkeypatch, capsys)


# --- faits du rattachement seulement ---------------------------------------------------------------------------------


def test_the_launcher_reports_the_attachment_facts_only(launch: Launch) -> None:
    code, report, _ = launch.run()
    assert code == 0
    assert report == {
        "result": "observé",
        "data_origin": DataOrigin.SIMULATED.value,
        "account": "compte de démo A",
        "controls": "contrôles 1 à 6 du texte n° 2 satisfaits au rattachement",
        "trading_rights": "droits de négociation présents",
        "authentication": AUTHENTICATION,
        "account_trade_allowed": True,
        "dlls_allowed": False,
        "terminal_build": report["terminal_build"],
        "symbols": "non lus : leur relevé demande un second feu vert",
        "attached": True,
        "account_checked": True,
        "balance_read": True,
    }


def test_no_market_function_is_ever_called(launch: Launch) -> None:
    launch.run()
    assert launch.bench.module.calls
    assert not set(MARKET_FUNCTIONS) & set(launch.bench.module.calls)


def test_the_launcher_detaches_after_the_reading(launch: Launch) -> None:
    launch.run()
    assert launch.bench.module.calls[-1] == "shutdown"
    assert launch.bench.module.calls.count("initialize") == 1


def test_no_balance_equity_or_identifier_is_reported(launch: Launch) -> None:
    _, report, output = launch.run()
    for word in ("balance", "equity", "login", "server", "name", "margin", "secret", "password", "terminal_path"):
        assert word not in report
    assert "xm-demo-a" not in output and "C:\\TraderIA" not in output


def test_nothing_from_the_terminal_answer_is_logged(launch: Launch) -> None:
    launch.run()
    assert launch.bench.module.calls
    text = repr(launch.logs)
    assert str(LOGIN) not in text and SERVER not in text and "USD" not in text and "xm-demo-a" not in text


def test_a_failure_is_logged_by_its_type_only(launch: Launch) -> None:
    launch.bench.module.raising = "account_info"
    code, _, _ = launch.run()
    assert code == 1
    assert [(e["event"], e["error"]) for e in launch.logs if e["log_level"] == "error"] == [
        ("observation.failed", "RuntimeError")
    ]


def test_run_sends_the_logs_to_the_error_output_before_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    steps: list[object] = []
    monkeypatch.setattr(observe, "configure_logging", lambda **kwargs: steps.append(kwargs))

    def main() -> int:
        steps.append("main")
        return 0

    monkeypatch.setattr(observe, "main", main)
    assert observe.run() == 0
    assert steps == [{"service": "observation-account-a", "level": "WARNING"}, "main"]
    assert "stream" not in steps[0]  # type: ignore[operator]  # sortie d'erreur par défaut


def test_only_plain_terminal_values_are_reported(launch: Launch) -> None:
    launch.bench.module.terminal["dlls_allowed"] = [True]
    _, report, _ = launch.run()
    assert report["dlls_allowed"] is None


def test_the_origin_reported_is_that_of_the_facts(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le lanceur recopie la provenance établie par le mode ; il ne la choisit pas."""
    facts = ObservationFacts(
        data_origin=DataOrigin.EXTERNAL_HISTORICAL,
        account_trade_allowed=False,
        trading_rights="droits de négociation absents",
        authentication=AUTHENTICATION,
        dlls_allowed=False,
        build=4000,
    )

    class Opened:
        progress = Progress(attached=True, account_checked=True, balance_read=True)

        def __init__(self, *_: object, **__: object) -> None:
            pass

        def open(self) -> ObservationFacts:
            return facts

        def close(self) -> None:
            pass

    monkeypatch.setattr(observe, "Observation", Opened)
    code, report, _ = launch.run()
    assert code == 0 and report["data_origin"] == DataOrigin.EXTERNAL_HISTORICAL.value
    assert report["trading_rights"] == "droits de négociation absents" and report["terminal_build"] == 4000


# --- refus : code non nul ---------------------------------------------------------------------------------------------


def test_a_refused_attachment_exits_with_its_reasons(launch: Launch) -> None:
    launch.bench.machine.ports = (22345,)
    code, report, _ = launch.run()
    assert code == 1
    assert report["result"] == "refus" and report["reasons"] == ["INTERNAL_SERVER_LISTENING"]
    assert report["data_origin"] == DataOrigin.SIMULATED.value
    assert "initialize" not in launch.bench.module.calls


def test_a_terminal_with_python_trading_allowed_is_refused(launch: Launch) -> None:
    launch.bench.module.terminal["tradeapi_disabled"] = False
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["TERMINAL_API_TRADING_NOT_OFF"]
    assert launch.bench.module.calls[-1] == "shutdown"


def test_a_terminal_with_algo_trading_on_is_refused(launch: Launch) -> None:
    launch.bench.module.terminal["trade_allowed"] = True
    code, report, _ = launch.run()
    assert code == 1 and "TERMINAL_ALGO_TRADING_NOT_OFF" in report["reasons"]


def test_only_account_a_is_observed(launch: Launch) -> None:
    launch.write(
        config_a(
            account_ref="xm-demo-b",
            secret_ref="xm-demo-b.password",
            terminal_path=EXE.replace("xm-demo-a", "xm-demo-b"),
        )
    )
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["ACCOUNT_A_NOT_CONFIGURED"] and report["data_origin"] is None
    assert launch.loaded == 0


def test_an_unfilled_account_is_refused_before_any_reading(launch: Launch) -> None:
    launch.write(config_a(login=0, server=""))
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["CONFIGURATION_REFUSED"] and launch.loaded == 0


@pytest.mark.parametrize("content", [None, "accounts: 3\n", "accounts:\n  - mode: REAL\n"])
def test_a_missing_or_invalid_configuration_is_refused(launch: Launch, content: str | None) -> None:
    if content is None:
        launch.accounts.unlink()
    else:
        launch.accounts.write_text(content, encoding="utf-8")
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["CONFIGURATION_REFUSED"] and launch.loaded == 0


def test_a_missing_official_package_is_refused(launch: Launch, monkeypatch: pytest.MonkeyPatch) -> None:
    def absent() -> object:
        raise observe.OfficialModuleUnavailableError("paquet absent")

    monkeypatch.setattr(observe, "load_official_module", absent)
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["OFFICIAL_PACKAGE_UNAVAILABLE"]


def test_an_unreadable_host_is_refused(launch: Launch) -> None:
    def unreadable() -> tuple[str, ...]:
        raise observe.HostUnreadableError("illisible")

    launch.bench.machine.running_terminals = unreadable  # type: ignore[method-assign]
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["UNEXPECTED_FAILURE"]


def test_the_machine_of_the_launcher_is_the_local_one() -> None:
    assert observe.local_machine() == LocalMachine()


def test_the_limiter_of_the_launcher_follows_the_compliance_engine() -> None:
    assert observe.build_limiter(policy()) is not observe.build_limiter(policy())


# --- ni coffre, ni écriture, ni planification -------------------------------------------------------------------------


def test_the_launcher_never_reads_the_vault_nor_writes() -> None:
    tree = ast.parse(Path(observe.__file__).read_text("utf-8"))
    imported = {
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    for module in imported:
        assert module is not None
        assert not module.startswith(("traderia.vault", "traderia.storage", "keyring", "sqlalchemy", "psycopg"))
    calls = {
        node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    }
    assert not calls & {"write_text", "write_bytes", "mkdir", "touch", "unlink", "secret", "get_secret"}
    assert "open" not in {getattr(node.func, "id", "") for node in ast.walk(tree) if isinstance(node, ast.Call)}
    assert "secret_ref" not in Path(observe.__file__).read_text("utf-8")


def test_the_reading_writes_no_file(launch: Launch, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    before = sorted(tmp_path.rglob("*"))
    launch.run()
    assert sorted(tmp_path.rglob("*")) == before


MANUAL_LAUNCHERS = frozenset(
    {
        "ops/windows/observation-launch.ps1",  # D11 : lancé à la main par le propriétaire
        "ops/windows/observation-loop.ps1",  # boucle OBS-CODE : lancée à la main, au second temps
        "ops/windows/observation-loop.psm1",
        "ops/windows/d12-launch.ps1",  # D12 : lecture unique, lancée à la main par le propriétaire
        "ops/windows/account-observation-launch.ps1",  # B, C : première lecture unique, lancée à la main
        "ops/windows/histo-launch.ps1",  # HISTO-XM : lecture unique, lancée à la main par le propriétaire
        "ops/windows/r-observation-launch.ps1",  # R : caractéristiques d'exécution, lancée à la main
    }
)
SCHEDULERS = (
    "Register-ScheduledTask",
    "schtasks",
    "New-Service",
    "sc.exe",
    "nssm",
    "Start-Job",
    "Register-ObjectEvent",
    "System.Timers.Timer",
)


def test_the_command_is_scheduled_nowhere() -> None:
    for folder in ("ops", "scripts", "mql5", ".github"):
        for path in (ROOT / folder).rglob("*"):
            if path.is_file() and path.suffix not in {".png", ".ex5"}:
                text = path.read_text("utf-8", errors="ignore")
                if path.relative_to(ROOT).as_posix() in MANUAL_LAUNCHERS:
                    assert not any(word in text for word in SCHEDULERS), path  # lanceur manuel, jamais planifié
                    continue
                assert "observation_launch" not in text and "mt5.observation" not in text, path
                assert "observation-launch" not in text, path  # aucun autre fichier n'appelle le lanceur manuel


def test_the_launcher_is_a_module_of_the_connector_run_by_hand() -> None:
    """Aucune commande installée : ni ``[project.scripts]``, ni service. Le propriétaire le lance avec ``python -m``."""
    pyproject = (ROOT / "pyproject.toml").read_text("utf-8")
    assert "observation_launch" not in pyproject
    assert (
        (ROOT / "src/traderia/mt5/observation_launch.py")
        .read_text("utf-8")
        .rstrip()
        .endswith("raise SystemExit(run())")
    )


def test_a_stopped_observation_never_leaks_its_cause(launch: Launch) -> None:
    launch.bench.module.terminal["tradeapi_disabled"] = None
    _, report, output = launch.run()
    assert report["reasons"] == ["TERMINAL_API_TRADING_NOT_OFF"]
    assert "Traceback" not in output and ObservationStoppedError.__name__ not in output
