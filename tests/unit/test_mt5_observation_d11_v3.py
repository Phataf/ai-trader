"""D11 v3 (D11-D et D11-e, arbitrages du propriétaire du 17/12) : ordre des paliers prouvé sur le code exact.

1. Chacun des cinq refus du terminal, pris seul, lève avant tout autre appel : ni ``account_info``, ni
   ``positions_get``, ni ``orders_get``, ni historique ; un seul ``shutdown``.
2. ``initialize`` en échec (il rend autre chose que ``True``, ou il lève) : ``last_error`` est appelé une fois, juste
   après, sans rien entre les deux ; son code est gardé en entier, ou absent (``None``) si l'appel échoue ou rend une
   forme inattendue ; jamais inventé, jamais réessayé. Le lanceur le rapporte dans ``attach_error_code`` ; seule la
   grille v3 l'interprète.
3. Cas nominal : ordre exact des appels, budget de requêtes et contrôles du poste compris.

Module simulé ; aucun terminal, aucune connexion.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.fake_broker_support import START
from tests.unit.test_mt5_observation import EXE, FOLDER, Bench, Machine, config_a
from tests.unit.test_mt5_observation_launch import Launch
from traderia.core.contracts.enums import RequestCategory
from traderia.core.ports import FixedClock
from traderia.mt5.observation import Observation, ObservationStoppedError

pytestmark = pytest.mark.unit

NEVER_AFTER_THE_TERMINAL = (
    "account_info",
    "positions_get",
    "orders_get",
    "history_orders_get",
    "history_deals_get",
)
OTHER = "C:\\TraderIA\\terminals\\other"

ALONE = [
    pytest.param({"trade_allowed": True}, "TERMINAL_ALGO_TRADING_NOT_OFF", id="algo-trading"),
    pytest.param({"tradeapi_disabled": False}, "TERMINAL_API_TRADING_NOT_OFF", id="api-python"),
    pytest.param({"path": OTHER, "data_path": OTHER}, "TERMINAL_OTHER_INSTANCE", id="other-instance"),
    pytest.param({"data_path": f"{FOLDER}\\roaming"}, "TERMINAL_NOT_PORTABLE", id="not-portable"),
    pytest.param({"connected": False}, "TERMINAL_DISCONNECTED", id="disconnected"),
]


class LoggedMachine(Machine):
    """Le poste, dont chaque lecture est notée dans la séquence des appels."""

    def open_ports(self) -> tuple[int, ...]:
        assert self.log is not None
        self.log.append("ports")
        return super().open_ports()

    def running_terminals(self) -> tuple[str, ...]:
        assert self.log is not None
        self.log.append("terminals")
        return super().running_terminals()


def _bench(*, history_baseline: bool, last_error: Callable[[], Any] | None = None) -> Bench:
    """Banc dont la séquence note aussi le poste, le budget de requêtes et ``last_error`` ; l'observation est
    reconstruite après ces remplacements, car elle enveloppe les fonctions du module à sa construction."""
    bench = Bench()
    calls = bench.module.calls
    bench.machine = LoggedMachine(log=calls)
    acquire = bench.limiter.acquire

    def budget(category: RequestCategory, symbol: str | None = None, *, for_exit: bool = False) -> float:
        calls.append("budget")
        return acquire(category, symbol, for_exit=for_exit)

    bench.limiter.acquire = budget  # type: ignore[method-assign]
    if last_error is not None:

        def noted() -> Any:
            calls.append("last_error")
            return last_error()

        bench.module.last_error = noted  # type: ignore[method-assign]
    bench.observation = Observation(
        bench.spy,
        config_a(),
        bench.limiter,
        machine=bench.machine,
        clock=FixedClock(START),
        history_baseline=history_baseline,
    )
    return bench


def _stopped(bench: Bench) -> ObservationStoppedError:
    with pytest.raises(ObservationStoppedError) as stopped:
        bench.observation.open()
    return stopped.value


# --- 1. un refus du terminal lève avant tout autre appel


@pytest.mark.parametrize("history_baseline", [False, True], ids=["launcher", "collection"])
@pytest.mark.parametrize(("terminal", "reason"), ALONE)
def test_each_terminal_refusal_alone_raises_before_any_other_call(
    terminal: dict[str, Any], reason: str, history_baseline: bool
) -> None:
    bench = _bench(history_baseline=history_baseline)
    bench.module.terminal.update(terminal)
    stopped = _stopped(bench)
    assert stopped.reasons == (reason,)
    assert stopped.tier == "terminal"
    calls = bench.module.calls
    for function in NEVER_AFTER_THE_TERMINAL:
        assert calls.count(function) == 0, function
    assert calls.count("terminal_info") == 1
    assert calls.count("shutdown") == 1
    assert calls[calls.index("terminal_info") + 1 :] == ["shutdown"]


@pytest.mark.parametrize(("terminal", "reason"), ALONE)
def test_the_launcher_reports_each_terminal_refusal_without_reading_the_account(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    terminal: dict[str, Any],
    reason: str,
) -> None:
    launch = Launch(tmp_path, monkeypatch, capsys)
    launch.bench.module.terminal.update(terminal)
    code, report, _ = launch.run()
    assert code == 1 and report["result"] == "refus"
    assert report["palier"] == "terminal" and report["reasons"] == [reason]
    assert "attach_error_code" not in report
    calls = launch.bench.module.calls
    assert not set(calls) & set(NEVER_AFTER_THE_TERMINAL)
    assert calls.count("shutdown") == 1


# --- 2. initialize en échec : last_error une fois, juste après


@pytest.mark.parametrize("code", [-10005, -10003, -10004, -6, -1, 1, -2_147_483_648, 2_147_483_647])
def test_a_failed_initialize_reads_last_error_once_right_after_and_keeps_the_whole_code(code: int) -> None:
    bench = _bench(history_baseline=False, last_error=lambda: (code, "message du terminal"))
    bench.module.refuse_initialize(code)
    stopped = _stopped(bench)
    assert stopped.reasons == ("ATTACH_FAILED",)
    assert stopped.tier is None
    assert stopped.attach_error_code == code
    assert type(stopped.attach_error_code) is int
    assert bench.module.calls == ["budget", "ports", "terminals", "machine", "initialize", "last_error", "shutdown"]
    assert "message du terminal" not in str(stopped)


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(None, id="none"),
        pytest.param((), id="empty"),
        pytest.param((-10005,), id="one-element"),
        pytest.param((-10005, "a", "b"), id="three-elements"),
        pytest.param([-10005, "list"], id="list"),
        pytest.param(("-10005", "text"), id="text-code"),
        pytest.param((True, "bool"), id="bool-code"),
        pytest.param((-10005.0, "float"), id="float-code"),
        pytest.param(-10005, id="bare-int"),
        pytest.param("-10005", id="bare-text"),
    ],
)
def test_an_unexpected_last_error_gives_no_code(answer: object) -> None:
    bench = _bench(history_baseline=False, last_error=lambda: answer)
    bench.module.refuse_initialize(-10005)
    stopped = _stopped(bench)
    assert stopped.reasons == ("ATTACH_FAILED",)
    assert stopped.attach_error_code is None
    assert bench.module.calls.count("last_error") == 1
    assert bench.module.calls[bench.module.calls.index("initialize") + 1] == "last_error"


def test_a_failing_last_error_gives_no_code_and_is_not_retried() -> None:
    def fails() -> Any:
        raise RuntimeError("terminal injoignable")

    bench = _bench(history_baseline=False, last_error=fails)
    bench.module.refuse_initialize(-10005)
    stopped = _stopped(bench)
    assert stopped.reasons == ("ATTACH_FAILED",)
    assert stopped.attach_error_code is None
    assert bench.module.calls == ["budget", "ports", "terminals", "machine", "initialize", "last_error", "shutdown"]
    assert stopped.__cause__ is None and stopped.__context__ is None
    assert "terminal injoignable" not in str(stopped)


def test_a_failed_initialize_is_never_retried() -> None:
    bench = _bench(history_baseline=False, last_error=lambda: (-10005, "x"))
    bench.module.refuse_initialize(-10005)
    _stopped(bench)
    again = _stopped(bench)
    assert again.reasons == ("ALREADY_STOPPED",)
    assert again.attach_error_code is None
    assert bench.module.calls.count("initialize") == 1
    assert bench.module.calls.count("last_error") == 1


def test_a_successful_initialize_does_not_read_last_error() -> None:
    bench = _bench(history_baseline=False, last_error=lambda: (1, "Success"))
    bench.observation.open()
    bench.observation.close()
    assert "last_error" not in bench.module.calls


def test_only_an_attach_failure_carries_a_code() -> None:
    bench = _bench(history_baseline=False, last_error=lambda: (-10005, "x"))
    bench.module.terminal.update(connected=False)
    stopped = _stopped(bench)
    assert stopped.reasons == ("TERMINAL_DISCONNECTED",)
    assert stopped.attach_error_code is None
    assert "last_error" not in bench.module.calls


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        pytest.param((-10005, "IPC timeout"), -10005, id="code"),
        pytest.param(("-10005", "text"), None, id="unexpected"),
    ],
)
def test_the_launcher_reports_attach_error_code(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: object,
    expected: int | None,
) -> None:
    launch = Launch(tmp_path, monkeypatch, capsys)
    calls = launch.bench.module.calls

    def noted() -> Any:
        calls.append("last_error")
        return answer

    launch.bench.module.last_error = noted  # type: ignore[method-assign]
    launch.bench.module.refuse_initialize(-10005)
    code, report, output = launch.run()
    assert code == 1
    assert report == {
        "result": "refus",
        "data_origin": report["data_origin"],
        "palier": None,
        "reasons": ["ATTACH_FAILED"],
        "attach_error_code": expected,
        "attached": False,
        "account_checked": False,
        "balance_read": False,
    }
    assert "IPC timeout" not in output and "text" not in json.dumps(report)
    assert calls[calls.index("initialize") + 1] == "last_error"


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        pytest.param((-10005, "x"), -10005, id="code"),
        pytest.param(("-10005", "x"), None, id="unexpected"),
    ],
)
def test_an_exception_from_initialize_also_reads_last_error_right_after(answer: object, expected: int | None) -> None:
    """Une exception levée par ``initialize`` est aussi un échec : le motif reste ``UNEXPECTED_FAILURE``, mais
    ``last_error`` est lu une fois, juste après, sans rien entre les deux ni nouvelle tentative ; code valide gardé,
    sinon ``None``. Le message de l'exception ne suit pas."""
    bench = _bench(history_baseline=False, last_error=lambda: answer)
    bench.module.raising = "initialize"
    stopped = _stopped(bench)
    assert stopped.reasons == ("UNEXPECTED_FAILURE",)
    assert stopped.tier is None
    assert stopped.initialize_failed is True
    assert stopped.attach_error_code == expected
    assert bench.module.calls == ["budget", "ports", "terminals", "machine", "initialize", "last_error", "shutdown"]
    assert stopped.__cause__ is None and stopped.__context__ is None
    assert "compte" not in str(stopped)


def test_the_launcher_reports_the_code_after_an_exception_from_initialize(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launch = Launch(tmp_path, monkeypatch, capsys)
    launch.bench.module.last_error = lambda: (-10005, "IPC timeout")  # type: ignore[method-assign]
    launch.bench.module.raising = "initialize"
    code, report, output = launch.run()
    assert code == 1
    assert report["reasons"] == ["UNEXPECTED_FAILURE"] and report["palier"] is None
    assert report["attach_error_code"] == -10005
    assert "IPC timeout" not in output


def test_a_failure_after_the_attachment_carries_no_code() -> None:
    """Hors de ``initialize``, une panne imprévue ne lit pas ``last_error`` et ne porte aucun code."""
    bench = _bench(history_baseline=False, last_error=lambda: (-10005, "x"))
    bench.module.raising = "account_info"
    stopped = _stopped(bench)
    assert stopped.reasons == ("UNEXPECTED_FAILURE",)
    assert stopped.initialize_failed is False and stopped.attach_error_code is None
    assert "last_error" not in bench.module.calls


# --- 3. cas nominal : ordre exact


def test_the_launcher_sequence_is_exact() -> None:
    """Palier 1 (poste), ``initialize(A, 60 000 ms, portable)``, palier 1 de nouveau, palier 2 (``terminal_info``),
    palier 3 (``account_info``), palier 4 (``positions_get`` puis ``orders_get``), ``shutdown`` ; pas d'historique
    sans lot."""
    bench = _bench(history_baseline=False)
    bench.observation.open()
    bench.observation.close()
    assert bench.module.calls == [
        "budget",
        "ports",
        "terminals",
        "machine",
        "initialize",
        "ports",
        "terminals",
        "machine",
        "budget",
        "terminal_info",
        "budget",
        "account_info",
        "budget",
        "positions_get",
        "budget",
        "orders_get",
        "shutdown",
    ]
    assert bench.module.initialize_args == [{"path": EXE, "timeout": 60_000, "portable": True}]


def test_the_collection_sequence_reads_the_history_last() -> None:
    bench = _bench(history_baseline=True)
    bench.observation.open()
    bench.observation.close()
    assert bench.module.calls == [
        "budget",
        "ports",
        "terminals",
        "machine",
        "initialize",
        "ports",
        "terminals",
        "machine",
        "budget",
        "terminal_info",
        "budget",
        "account_info",
        "budget",
        "positions_get",
        "budget",
        "orders_get",
        "budget",
        "history_orders_get",
        "budget",
        "history_deals_get",
        "shutdown",
    ]
