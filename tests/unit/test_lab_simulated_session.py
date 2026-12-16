"""Compte rendu d'une séance de trading simulé (MVP 3) : R par trade et repli en R, jamais un montant.

L'en-tête « séance simulée — aucune stratégie qualifiée, aucune mesure XM » est un champ du JSON et la première ligne du
Markdown. Seule la provenance SIMULATED est admise. Deux comptes rendus d'une même séance sont identiques octet pour
octet, quel que soit le contexte décimal.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal, localcontext
from typing import Any

import pytest

from traderia.core.contracts import DataOrigin, Side
from traderia.lab.simulated_session import (
    HEADER,
    LIMITS,
    ClosedTrade,
    SessionRecord,
    SimulatedSessionError,
    max_drawdown_r,
    to_json,
    to_markdown,
)

pytestmark = pytest.mark.unit

D = Decimal
T0 = datetime(2027, 1, 4, 9, 0, tzinfo=UTC)
MONEY_WORDS = ("profit", "pnl", "usd", "balance", "equity", "gain", "amount", "solde", "équité", "bénéfice", "montant")


def trade(**over: Any) -> ClosedTrade:
    base: dict[str, Any] = {
        "strategy_id": "trend-breakout",
        "side": Side.BUY,
        "opened_at": T0,
        "closed_at": T0 + timedelta(hours=1),
        "entry": D("1.10000"),
        "stop": D("1.09900"),
        "target": D("1.10300"),
        "exit": D("1.10200"),
        "exit_reason": "TARGET",
        "volume_lots": D("0.01"),
    }
    return ClosedTrade(**{**base, **over})


def record(**over: Any) -> SessionRecord:
    base: dict[str, Any] = {
        "data_origin": DataOrigin.SIMULATED,
        "seed": 20261216,
        "symbol": "EURUSD",
        "timeframe": "M15",
        "bar_count": 288,
        "strategies": (("mean-reversion", "1.0.0"), ("trend-breakout", "1.0.0")),
        "intents": 3,
        "signed": 2,
        "sent": 2,
        "refusals": (("risk.ledger.loss_pause", 1),),
        "trades": (trade(), trade(exit=D("1.09900"), exit_reason="STOP", closed_at=T0 + timedelta(hours=2))),
        "open_positions": 0,
    }
    return SessionRecord(**{**base, **over})


# --- en-tête et provenance -----------------------------------------------------------------------------------------


def test_the_header_says_simulated_unqualified_and_not_an_xm_measure() -> None:
    assert HEADER == "session simulée — aucune stratégie qualifiée, aucune mesure XM"


def test_the_header_is_a_json_field_and_the_first_markdown_line() -> None:
    payload = json.loads(to_json(record()))
    assert payload["header"] == HEADER
    assert to_markdown(record()).splitlines()[0] == f"# {HEADER}"


def test_the_report_names_its_origin_seed_and_bar_count() -> None:
    payload = json.loads(to_json(record()))
    assert (payload["data_origin"], payload["seed"], payload["bar_count"]) == ("SIMULATED", 20261216, 288)
    assert payload["limits"] == list(LIMITS)
    markdown = to_markdown(record())
    assert "SIMULATED" in markdown and "20261216" in markdown and "288" in markdown


def test_an_origin_other_than_simulated_is_refused() -> None:
    with pytest.raises(SimulatedSessionError, match="provenance"):
        record(data_origin=DataOrigin.EXTERNAL_HISTORICAL)


# --- R seulement ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "stop", "exit_", "expected"),
    [
        (Side.BUY, "1.09900", "1.10200", "2.00"),
        (Side.BUY, "1.09900", "1.09900", "-1.00"),
        (Side.SELL, "1.10100", "1.09850", "1.50"),
        (Side.SELL, "1.10100", "1.10150", "-1.50"),
    ],
)
def test_each_trade_is_measured_in_r_from_its_prices(side: Side, stop: str, exit_: str, expected: str) -> None:
    target = D("1.10300") if side is Side.BUY else D("1.09700")
    assert trade(side=side, stop=D(stop), target=target, exit=D(exit_)).r_multiple == D(expected)


def test_the_drawdown_is_the_deepest_fall_of_the_cumulative_r() -> None:
    # +2, -1, -1, +1, -1,5 : sommes 2, 1, 0, 1, -0,5 ; sommet 2, creux -0,5.
    exits = ("1.10200", "1.09900", "1.09900", "1.10100", "1.09850")
    trades = tuple(
        trade(exit=D(e), closed_at=T0 + timedelta(hours=k + 1), stop=D("1.09900"), target=D("1.10300"))
        for k, e in enumerate(exits)
    )
    assert [t.r_multiple for t in trades] == [D("2.00"), D("-1.00"), D("-1.00"), D("1.00"), D("-1.50")]
    assert max_drawdown_r(trades) == D("2.50")
    assert json.loads(to_json(record(trades=trades)))["max_drawdown_r"] == "2.50"


def test_no_trade_no_drawdown() -> None:
    assert max_drawdown_r(()) == D("0.00")


def test_no_money_appears_anywhere_in_the_report() -> None:
    text = (to_json(record()) + to_markdown(record())).lower()
    assert not [w for w in MONEY_WORDS if re.search(rf"\b{w}\b", text)]  # mots entiers : EURUSD reste permis
    assert "volume_lots" in to_json(record())  # des lots, pas des montants


# --- refus d'un compte rendu incohérent ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "over",
    [
        {"stop": D("1.10000")},  # aucune distance au stop
        {"stop": D("1.10100")},  # stop du mauvais côté d'un achat
        {"opened_at": T0.replace(tzinfo=None)},  # sans fuseau
        {"closed_at": T0 - timedelta(minutes=1)},  # sortie avant l'entrée
        {"volume_lots": D(0)},
        {"exit_reason": "MANUAL"},
    ],
)
def test_an_incoherent_trade_is_refused(over: dict[str, Any]) -> None:
    with pytest.raises(SimulatedSessionError):
        trade(**over)


@pytest.mark.parametrize(
    "over",
    [
        {"seed": -1},
        {"bar_count": 0},
        {"signed": 4},  # plus de commandes signées que d'intentions
        {"sent": 3},  # plus d'envois que de commandes signées
        {"open_positions": -1},
        {"refusals": (("risk.ledger.loss_pause", 0),)},
        {"trades": (trade(closed_at=T0 + timedelta(hours=2)), trade(closed_at=T0 + timedelta(hours=1)))},
        {"symbol": ""},
        {"strategies": ()},
    ],
)
def test_an_incoherent_record_is_refused(over: dict[str, Any]) -> None:
    with pytest.raises(SimulatedSessionError):
        record(**over)


# --- reproductibilité ------------------------------------------------------------------------------------------------


def test_the_same_record_gives_the_same_bytes_whatever_the_decimal_context() -> None:
    outputs = []
    for precision in (34, 6):
        with localcontext(Context(prec=precision)):
            outputs.append((to_json(record()).encode(), to_markdown(record()).encode()))
    assert outputs[0] == outputs[1]


def test_a_changed_trade_changes_the_report() -> None:
    first = record()
    second = replace(first, trades=(trade(exit=D("1.10250")), first.trades[1]))
    assert to_json(first) != to_json(second)
