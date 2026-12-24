"""Le service simulé entier, quand les heures du serveur sont refusées : les sorties partent, les entrées non.

Vraie composition, base en mémoire, courtier factice. Le refus est posé dans le normaliseur, là où il naîtrait sur XM.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.factories import management
from tests.simulated_service_support import EURUSD, Bench
from tests.simulation_support import SESSION
from traderia.control_service.simulated_run import Phase
from traderia.core.contracts import HoldingRules, Side
from traderia.core.contracts.enums import CommandStatus, ManagementAction
from traderia.core.ports import (
    BrokerDisconnectedError,
    BrokerOrderType,
    BrokerRequest,
    FillingPolicy,
    TimePolicy,
    TradeAction,
)
from traderia.mt5.timestamps import ClockError, TimestampNormalizer
from traderia.runtime.simulated_broker import utc_server_clock
from traderia.runtime.simulated_service import RunningSession

pytestmark = pytest.mark.unit

FILLED = CommandStatus.FILLED


class Doubt:
    """``refuses`` : quelles valeurs brutes n'ont plus d'heure fiable. Aucune au départ."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.refuses: Callable[[int], bool] = lambda raw: False
        convert = TimestampNormalizer.to_utc_msc

        def guarded(normalizer: TimestampNormalizer, raw_msc: int) -> Any:
            if self.refuses(raw_msc):
                raise ClockError("décalage du serveur en doute")
            return convert(normalizer, raw_msc)

        monkeypatch.setattr(TimestampNormalizer, "to_utc_msc", guarded)

    def everything(self) -> None:
        self.refuses = lambda raw: True


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path)


@pytest.fixture
def doubt(monkeypatch: pytest.MonkeyPatch) -> Doubt:
    return Doubt(monkeypatch)


def opened(bench: Bench, **mandate: Any) -> RunningSession:
    """Une position ouverte par la session, heures connues."""
    bench.sign(SESSION, **mandate)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 2)
    assert len(running.account.broker.positions()) == 1
    return running


def second(bench: Bench, running: RunningSession) -> int:
    """Une autre position du même programme, posée par l'essai, une minute plus tard."""
    bench.clock.advance(60)
    return running.account.broker.inject_position(
        EURUSD, Side.BUY, Decimal("0.01"), stop_loss=Decimal("1.09000"), magic=bench.settings.service.broker.magic
    )


def open_tickets(running: RunningSession) -> set[int]:
    return {position.ticket for position in running.account.broker.positions()}


# --- arrêt demandé ----------------------------------------------------------------------------------------------------


def test_one_refused_opening_hour_holds_no_exit(bench: Bench, doubt: Doubt) -> None:
    running = opened(bench)
    second(bench, running)
    refused = min(position.open_time_msc for position in running.account.broker.positions())
    doubt.refuses = lambda raw: raw == refused
    running.account.stop.ask()
    bench.run(running, 6)
    assert open_tickets(running) == set()


def test_a_requested_stop_closes_everything_without_any_hour(bench: Bench, doubt: Doubt) -> None:
    running = opened(bench, holding=HoldingRules(max_holding_days=1))
    second(bench, running)
    doubt.everything()
    running.account.stop.ask()
    bench.run(running, 6)
    assert open_tickets(running) == set()
    closes = [s for s in bench.base.states.values() if s.kind == "management"]
    assert [state.status for state in closes] == [FILLED, FILLED]  # aucune commande signée pour rien


def test_a_requested_stop_closes_everything_even_when_the_order_is_not_found(bench: Bench, doubt: Doubt) -> None:
    running = opened(bench, holding=HoldingRules(max_holding_days=1))
    second(bench, running)
    doubt.everything()
    for base in (bench.base.commands_, bench.base.states, bench.base.intents):
        base.clear()
    running.account.stop.ask()
    bench.run(running, 6)
    assert open_tickets(running) == set()


@pytest.mark.parametrize("broken", [False, True], ids=["absent", "in-error"])
def test_an_unknown_offset_stops_neither_the_service_nor_a_stop(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, broken: bool
) -> None:
    lost = [False]

    def offset(account_ref: str, clock: Any) -> Any:
        if not lost[0]:
            return utc_server_clock(account_ref, clock)
        if broken:
            raise ClockError("décalage du serveur en doute")
        return None

    monkeypatch.setattr("traderia.runtime.simulated_service.utc_server_clock", offset)
    running = opened(bench)
    lost[0] = True
    assert {state.phase for state in bench.run(running, 3)} == {Phase.RUNNING}
    assert len(open_tickets(running)) == 1  # hors du vendredi, un écart inconnu ne ferme rien
    running.account.stop.ask()
    bench.run(running, 6)
    assert open_tickets(running) == set()


# --- le prix ----------------------------------------------------------------------------------------------------------


def test_a_frozen_price_signs_nothing_then_the_first_change_closes(bench: Bench, doubt: Doubt) -> None:
    running = opened(bench)
    bench.market.frozen = True
    bench.run(running, 3)  # assez pour qu'aucun changement récent ne prouve le prix
    doubt.everything()
    running.account.stop.ask()
    with capture_logs() as logs:
        bench.run(running, 2)
    assert len(open_tickets(running)) == 1
    assert "undated_price.waiting" in [log["event"] for log in logs]  # retenu par le prix, pas par la boucle
    assert [kind for kind, _ in bench.statuses(SESSION)] == ["order"]  # rien de signé
    bench.market.frozen = False
    bench.run(running, 2)
    assert open_tickets(running) == set()
    assert bench.statuses(SESSION) == [("order", FILLED), ("management", FILLED)]


# --- le reste ---------------------------------------------------------------------------------------------------------


def test_no_entry_leaves_during_the_doubt_and_they_resume_after(bench: Bench, doubt: Doubt) -> None:
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    doubt.everything()
    bench.publish(SESSION)
    bench.run(running, 5)
    assert running.account.broker.send_count == 0
    doubt.refuses = lambda raw: False
    bench.run(running, 2)
    price = bench.market.bid  # l'autre sens : la première intention, même refusée, compte comme un doublon
    bench.publish(SESSION, side=Side.SELL, stop_loss=price + Decimal("0.00100"), take_profit=price - Decimal("0.00300"))
    bench.run(running, 3)
    assert running.account.broker.send_count == 1


def test_a_duration_that_cannot_be_counted_is_told_and_closes_nothing(bench: Bench, doubt: Doubt) -> None:
    running = opened(bench, holding=HoldingRules(max_holding_days=1))
    doubt.everything()
    with capture_logs() as logs:
        states = bench.run(running, 4)
    assert {state.phase for state in states} == {Phase.RUNNING}
    assert len(open_tickets(running)) == 1
    told = [log["event"] for log in logs]
    assert told.count("mandate_exits.holding_unknown") == 4
    assert told.count("held_positions.opening_hour_refused") == 1  # au début du doute seulement
    doubt.refuses = lambda raw: False
    with capture_logs() as logs:
        bench.run(running, 1)
    assert "held_positions.opening_hour_back" in [log["event"] for log in logs]


def test_a_cancellation_reads_neither_the_price_nor_the_symbol(
    bench: Bench, doubt: Doubt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Aucun code n'émet encore d'annulation en simulation : l'essai en signe une et la donne au répartiteur."""
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    broker = running.account.broker
    price = bench.market.bid - Decimal("0.00200")
    broker.send(
        BrokerRequest(
            action=TradeAction.PENDING,
            symbol=EURUSD,
            order_type=BrokerOrderType.BUY_LIMIT,
            volume=Decimal("0.01"),
            price=price,
            stop_loss=price - Decimal("0.00100"),
            magic=bench.settings.service.broker.magic,
            comment="tia:ABCDEFGHIJKL",
            filling=FillingPolicy.RETURN,
            time_policy=TimePolicy.GTC,
        )
    )
    (order,) = broker.open_orders()
    info = broker.account_info()
    cancel = running.account.keyring.sign(
        management(
            created_at=bench.clock.now(),
            expires_at=bench.clock.now() + timedelta(seconds=30),
            account_ref=SESSION,
            expected_login=info.login,
            expected_server=info.server,
            symbol=EURUSD,
            action=ManagementAction.CANCEL_PENDING,
            order_ticket=order.ticket,
            position_ticket=None,
            position_side=None,
            position_volume_lots=None,
            current_stop_loss=None,
            new_stop_loss=None,
            magic=order.magic,
            key_id=running.account.keyring.active_key_id,
        )
    )
    bench.base.put(cancel)
    doubt.everything()

    def unreadable(symbol: str) -> Any:
        raise BrokerDisconnectedError(symbol)

    monkeypatch.setattr(broker, "last_tick", unreadable)
    monkeypatch.setattr(broker, "symbol_info", unreadable)
    running.account.steps._parts.exit_sender._send(cancel)
    assert broker.open_orders() == ()
    assert bench.base.states[cancel.command_id].status is CommandStatus.SENT  # acceptée ; l'ordre n'est plus là
