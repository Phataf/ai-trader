"""Lanceur à paliers (N3, V25) : un espion prouve la séquence exacte des appels pour chaque cas d'arrêt.

Paliers, dans cet ordre : 1. poste ; 2. terminal (trading algorithmique coupé, protection Python active, instance) ;
3. compte (identité, mode DÉMO, devise, levier, mode de stop-out) ; 4. engagements (positions, ordres en cours) ;
5. historique, seulement si une référence est nécessaire (lots à suivre). Toute erreur arrête les paliers suivants.
« machine » marque un contrôle du poste. Aucun terminal, aucune connexion : module simulé.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.fake_broker_support import FX, START
from tests.unit.test_mt5_observation import Bench, config_a, reasons
from tests.unit.test_mt5_observation_launch import Launch
from traderia.core.contracts.enums import Side
from traderia.core.ports import FixedClock
from traderia.mt5.observation import (
    MARKET_FUNCTIONS,
    OBSERVED_ACCOUNT,
    TIERS,
    Observation,
    ObservationStoppedError,
)

pytestmark = pytest.mark.unit

ATTACH = ["machine", "initialize"]
TERMINAL = ["machine", "terminal_info"]
ACCOUNT = ["account_info"]
COMMITMENTS = ["positions_get", "orders_get"]
HISTORY = ["history_orders_get", "history_deals_get"]
LOOK = [*TERMINAL, *ACCOUNT, *COMMITMENTS, *HISTORY]


def _bench(*, history_baseline: bool = True) -> Bench:
    bench = Bench()
    bench.machine.log = bench.module.calls
    if not history_baseline:
        bench.observation = Observation(
            bench.spy,
            config_a(),
            bench.limiter,
            machine=bench.machine,
            clock=FixedClock(START),
            history_baseline=False,
        )
    return bench


def _stopped(bench: Bench) -> ObservationStoppedError:
    with pytest.raises(ObservationStoppedError) as stopped:
        bench.observation.open()
    return stopped.value


def test_the_tiers_are_named_in_order() -> None:
    assert TIERS == ("poste", "terminal", "compte", "engagements", "historique")


# --- séquences complètes


def test_a_collection_keeps_todays_exact_sequence_and_invariance_checks() -> None:
    """Avec des lots, rien ne change : historique lu à l'ouverture, contrôle complet avant et après chaque lot."""
    bench = _bench()
    bench.observation.open()
    bench.observation.batch(lambda market: market.names())
    bench.observation.batch(lambda market: market.names())
    bench.observation.close()
    assert bench.module.calls == [
        *ATTACH,
        *LOOK,
        *LOOK,
        "symbols_get",
        *LOOK,
        *LOOK,
        "symbols_get",
        *LOOK,
        "shutdown",
    ]


def test_a_launch_without_batch_reads_no_history() -> None:
    bench = _bench(history_baseline=False)
    bench.observation.open()
    bench.observation.close()
    assert bench.module.calls == [*ATTACH, *TERMINAL, *ACCOUNT, *COMMITMENTS, "shutdown"]


def test_a_session_without_history_baseline_refuses_any_batch_and_detaches() -> None:
    bench = _bench(history_baseline=False)
    bench.observation.open()
    bench.module.calls.clear()
    assert reasons(lambda: bench.observation.batch(lambda market: market.names())) == ("NO_HISTORY_BASELINE",)
    assert bench.module.calls == ["shutdown"]
    assert not set(bench.module.calls) & set(MARKET_FUNCTIONS)


# --- palier 1 : poste


def test_tier_1_before_the_attachment_calls_nothing() -> None:
    bench = _bench()
    bench.machine.ports = (22345,)
    stopped = _stopped(bench)
    assert stopped.reasons == ("INTERNAL_SERVER_LISTENING",)
    assert stopped.tier == "poste"
    assert bench.module.calls == []


def test_tier_1_after_the_attachment_stops_before_terminal_info() -> None:
    bench = _bench()
    bench.module.launched = lambda: setattr(bench.machine, "ports", (22346,))
    stopped = _stopped(bench)
    assert stopped.reasons == ("INTERNAL_SERVER_LISTENING",)
    assert stopped.tier == "poste"
    assert bench.module.calls == ["machine", "initialize", "shutdown"]


# --- palier 2 : terminal


@pytest.mark.parametrize(
    ("name", "value", "reason"),
    [
        ("trade_allowed", True, "TERMINAL_ALGO_TRADING_NOT_OFF"),
        ("tradeapi_disabled", False, "TERMINAL_API_TRADING_NOT_OFF"),
        ("path", "C:\\Program Files\\MetaTrader 5", "TERMINAL_OTHER_INSTANCE"),
        ("data_path", "C:\\Users\\Someone\\AppData\\Roaming\\MetaQuotes\\Terminal\\0", "TERMINAL_NOT_PORTABLE"),
        ("connected", False, "TERMINAL_DISCONNECTED"),
    ],
)
def test_tier_2_stops_before_the_account(name: str, value: object, reason: str) -> None:
    bench = _bench()
    bench.module.terminal[name] = value
    stopped = _stopped(bench)
    assert reason in stopped.reasons  # un autre dossier d'installation n'est plus égal au dossier de données
    assert stopped.tier == "terminal"
    assert bench.module.calls == [*ATTACH, *TERMINAL, "shutdown"]


def test_an_unreadable_terminal_stops_at_tier_2() -> None:
    bench = _bench()
    bench.module.fail_next("terminal_info", -10005)
    stopped = _stopped(bench)
    assert stopped.reasons == ("STATE_UNREADABLE",)
    assert stopped.tier == "terminal"
    assert bench.module.calls == [*ATTACH, *TERMINAL, "shutdown"]


# --- palier 3 : compte


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        ({"login": 1}, "ACCOUNT_LOGIN_MISMATCH"),
        ({"server": "Other"}, "ACCOUNT_SERVER_MISMATCH"),
        ({"trade_mode": 2}, "ACCOUNT_REAL_REFUSED"),
        ({"currency": "EUR"}, "ACCOUNT_CURRENCY_MISMATCH"),
        ({"leverage": 1000}, "ACCOUNT_LEVERAGE_MISMATCH"),
        ({"margin_so_mode": 1}, "STOPOUT_MODE_NOT_PERCENT"),
    ],
)
def test_tier_3_stops_before_the_commitments(changed: dict[str, Any], reason: str) -> None:
    bench = _bench()
    bench.module.account_override.update(changed)
    stopped = _stopped(bench)
    assert reason in stopped.reasons
    assert stopped.tier == "compte"
    assert bench.module.calls == [*ATTACH, *TERMINAL, *ACCOUNT, "shutdown"]


# --- palier 4 : engagements


def test_tier_4_stops_before_the_history() -> None:
    bench = _bench()
    bench.module.broker.inject_position(symbol=FX, side=Side.BUY, volume=Decimal("0.01"))
    stopped = _stopped(bench)
    assert stopped.reasons == ("POSITION_OPEN",)
    assert stopped.tier == "engagements"
    assert bench.module.calls == [*ATTACH, *TERMINAL, *ACCOUNT, *COMMITMENTS, "shutdown"]


@pytest.mark.parametrize("function", COMMITMENTS)
def test_an_unreadable_commitment_stops_at_tier_4(function: str) -> None:
    bench = _bench()
    bench.module.fail_next(function, -10005)
    stopped = _stopped(bench)
    assert stopped.reasons == ("STATE_UNREADABLE",)
    assert stopped.tier == "engagements"
    upto = COMMITMENTS[: COMMITMENTS.index(function) + 1]
    assert bench.module.calls == [*ATTACH, *TERMINAL, *ACCOUNT, *upto, "shutdown"]


# --- palier 5 : historique


@pytest.mark.parametrize("function", HISTORY)
def test_an_unreadable_history_stops_at_tier_5(function: str) -> None:
    bench = _bench()
    bench.module.fail_next(function, -10005)
    stopped = _stopped(bench)
    assert stopped.reasons == ("STATE_UNREADABLE",)
    assert stopped.tier == "historique"
    upto = HISTORY[: HISTORY.index(function) + 1]
    assert bench.module.calls == [*ATTACH, *TERMINAL, *ACCOUNT, *COMMITMENTS, *upto, "shutdown"]


# --- le lanceur


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Launch:
    return Launch(tmp_path, monkeypatch, capsys)


def test_the_launcher_reads_no_history(launch: Launch) -> None:
    code, report, _ = launch.run()
    assert code == 0 and report["result"] == "observé"
    assert not {"history_orders_get", "history_deals_get"} & set(launch.bench.module.calls)
    assert launch.bench.module.calls[-1] == "shutdown"


@pytest.mark.parametrize(
    ("arrange", "tier"),
    [
        (lambda b: setattr(b.machine, "ports", (22345,)), "poste"),
        (lambda b: b.module.terminal.update(tradeapi_disabled=False), "terminal"),
        (lambda b: b.module.account_override.update(currency="EUR"), "compte"),
    ],
)
def test_a_refusal_names_its_tier(launch: Launch, arrange: Any, tier: str) -> None:
    arrange(launch.bench)
    code, report, output = launch.run()
    assert code == 1 and report["result"] == "refus"
    assert report["palier"] == tier
    assert "Traceback" not in output


def test_a_refusal_before_any_tier_names_none(launch: Launch) -> None:
    launch.accounts.write_text("accounts: []\n", encoding="utf-8")
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["ACCOUNT_A_NOT_CONFIGURED"]
    assert report["palier"] is None
    assert json.dumps(report)
    assert OBSERVED_ACCOUNT not in json.dumps(report)
