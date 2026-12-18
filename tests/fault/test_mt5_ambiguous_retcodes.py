"""Texte n° 11 (approuvé, V13-d, SHA-256 e2520b16…) : cinq codes de retour ne prouvent pas l'absence d'exécution.

``CANCEL``, ``ORDER_CHANGED``, ``POSITION_CLOSED``, ``CLOSE_ORDER_EXIST`` et ``LOCKED`` sortent des refus certains :
l'issue est inconnue, puis réconciliée, jamais renvoyée. ``REJECT_CANCEL`` reste un refus tant que 1-a tient. Une
réponse illisible après ``order_send`` est une issue inconnue typée et la session est tenue pour perdue. Aucune sortie
n'est retenue par ces issues.

Le faux terminal ne prouve rien sur XM : ce que le serveur renvoie vraiment se constate en recette. La qualification de
tous les codes de retour restants demeure nécessaire avant le premier ordre XM.
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from tests.dispatch_support import ENTRIES, REDUCTIONS, Command, World, closing, entry
from tests.fake_broker_support import (
    COMMENT,
    FX,
    LOGIN,
    MAGIC,
    PASSWORD,
    SERVER,
    START_SERVER_S,
    close,
    make_broker,
    market,
    quote,
)
from tests.modification_support import no_previous_modification
from tests.mt5_support import make_adapter
from traderia.core.contracts.enums import CommandStatus, Side
from traderia.core.ports import (
    REFUSED_RETCODES,
    BrokerDisconnectedError,
    BrokerOrderType,
    BrokerRequest,
    BrokerTradeResult,
    DealEntryRaw,
    DealReasonRaw,
    OrderState,
    SendOutcome,
    TradeAction,
    TradeRetcode,
    classify_retcode,
)
from traderia.mt5.adapter import Mt5Broker, Mt5OutcomeUnknownError
from traderia.mt5.dispatch import Dispatcher
from traderia.mt5.fake_broker import FakeBroker, ForceRetcode, LoseResponse, RefusalAfterExecution
from traderia.mt5.reconcile import ReconcileQuery, ReconcileStatus, reconcile

pytestmark = pytest.mark.fault

AMBIGUOUS = (
    TradeRetcode.CANCEL,
    TradeRetcode.ORDER_CHANGED,
    TradeRetcode.POSITION_CLOSED,
    TradeRetcode.CLOSE_ORDER_EXIST,
    TradeRetcode.LOCKED,
)
WINDOW = (START_SERVER_S - 60, START_SERVER_S + 3600)


def ready() -> tuple[Mt5Broker, Any, FakeBroker]:
    broker = make_broker(connect=False)
    adapter, sim, _ = make_adapter(broker, trading_enabled=True)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    quote(broker, "1.10000", "1.10010")
    return adapter, sim, broker


def entry_query(volume: str = "0.01") -> ReconcileQuery:
    return ReconcileQuery(
        comment=COMMENT,
        magic=MAGIC,
        symbol=FX,
        volume=Decimal(volume),
        order_type=BrokerOrderType.BUY,
        window_start=WINDOW[0],
        window_end=WINDOW[1],
    )


def dispatcher(world: World, doubts: Callable[[str], tuple[str, ...]] | None = None) -> Dispatcher:
    return Dispatcher(
        journal=world,
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=doubts or world.entry_doubts,
        stop_move_unknown=world.stop_move_unknown,
        stop_state=world.stop_state,
        clock=world.clock,
        modifications=no_previous_modification(),
    )


def answering(world: World, retcode: int) -> World:
    """Le courtier répond ce code, après avoir exécuté ou non : la passerelle ne peut pas le savoir."""
    world.executed = True
    world._result = lambda: BrokerTradeResult(retcode=retcode)  # type: ignore[method-assign]
    return world


# --- classement ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("retcode", AMBIGUOUS)
def test_the_five_codes_are_no_longer_certain_refusals(retcode: TradeRetcode) -> None:
    assert retcode not in REFUSED_RETCODES
    assert classify_retcode(retcode) is SendOutcome.UNKNOWN
    result = BrokerTradeResult(retcode=int(retcode))
    assert result.uncertain and result.known_retcode is retcode  # le code brut reste connu


def test_reject_cancel_stays_a_refusal_while_1a_holds() -> None:
    """Texte n° 11 § 2 : « activation d'un ordre en attente refusée, ordre annulé », sans exécution. Il reste un refus
    tant que les entrées limite et stop sont refusées (texte n° 1, 1-a). Le texte qui lèvera 1-a devra le reclasser ou
    justifier son maintien : ce test tombera alors avec la liste, et le rappel avec lui."""
    assert TradeRetcode.REJECT_CANCEL in REFUSED_RETCODES
    assert classify_retcode(TradeRetcode.REJECT_CANCEL) is SendOutcome.REFUSED


def test_the_list_of_certain_refusals_lost_exactly_the_five_codes() -> None:
    assert len(REFUSED_RETCODES) == 29 and REFUSED_RETCODES.isdisjoint(AMBIGUOUS)


# --- passerelle : issue inconnue pour toute commande, code brut conservé ---------------------------------------------


@pytest.mark.parametrize("make", [*ENTRIES, *REDUCTIONS])
@pytest.mark.parametrize("retcode", AMBIGUOUS)
def test_each_code_leaves_any_command_unknown_with_its_raw_code(
    retcode: TradeRetcode, make: Callable[[], Command]
) -> None:
    world = answering(World(make()), int(retcode))
    assert dispatcher(world).dispatch(world.command) is CommandStatus.UNKNOWN
    assert world.sends == 1  # jamais renvoyée
    assert world.reasons[-1] == f"code du courtier {int(retcode)}"  # code brut, sans texte du serveur


@pytest.mark.parametrize("retcode", AMBIGUOUS)
def test_an_unknown_entry_holds_the_next_entries_but_never_an_exit(retcode: TradeRetcode) -> None:
    first = answering(World(entry()), int(retcode))
    dispatcher(first).dispatch(first.command)
    assert first.current is CommandStatus.UNKNOWN

    def doubts(account_ref: str) -> tuple[str, ...]:
        return ("issue inconnue",) if first.current is CommandStatus.UNKNOWN else ()

    for make, sends in ((entry, 0), (closing, 1)):
        world = World(make())
        dispatcher(world, doubts).dispatch(world.command)
        assert world.sends == sends, make.__name__


# --- faux terminal : refus accompagné d'une exécution ----------------------------------------------------------------


@pytest.mark.parametrize("retcode", AMBIGUOUS)
def test_an_entry_executed_then_answered_by_the_code_is_found_by_reconciliation(retcode: TradeRetcode) -> None:
    adapter, _, broker = ready()
    broker.script_send(RefusalAfterExecution(int(retcode)))
    answer = adapter.send(market(BrokerOrderType.BUY, sl="1.09000"))
    assert answer.retcode == int(retcode) and answer.outcome is SendOutcome.UNKNOWN
    found = reconcile(adapter, entry_query())
    assert found.status is ReconcileStatus.FILLED and found.final
    assert len(broker.positions()) == 1  # une seule position : rien n'a été renvoyé


def test_a_position_closed_by_its_stop_then_a_refused_close_leaves_the_register_exact() -> None:
    adapter, _, broker = ready()
    ticket = broker.inject_position(FX, Side.BUY, Decimal("0.01"), stop_loss=Decimal("1.09900"), magic=MAGIC)
    quote(broker, "1.09890", "1.09900")  # le stop est touché sur le serveur
    answer = adapter.send(close(ticket, BrokerOrderType.SELL, "0.01"))
    assert answer.known_retcode is TradeRetcode.POSITION_CLOSED and answer.outcome is SendOutcome.UNKNOWN
    assert not adapter.positions()
    deals = adapter.history_deals(*WINDOW, position_ticket=ticket)
    closing_deals = [d for d in deals if d.entry_raw == int(DealEntryRaw.OUT)]
    assert len(closing_deals) == 1 and closing_deals[0].reason_raw == int(DealReasonRaw.SL)


def test_a_lost_close_then_close_order_exist_records_a_single_close() -> None:
    adapter, _, broker = ready()
    ticket = broker.inject_position(FX, Side.BUY, Decimal("0.01"), stop_loss=Decimal("1.09000"), magic=MAGIC)
    broker.script_send(LoseResponse())  # premier envoi : exécuté, réponse perdue
    broker.script_send(ForceRetcode(int(TradeRetcode.CLOSE_ORDER_EXIST)))  # second envoi
    with pytest.raises(Mt5OutcomeUnknownError):
        adapter.send(close(ticket, BrokerOrderType.SELL, "0.01"))
    adapter.connect(LOGIN, SERVER, PASSWORD)
    answer = adapter.send(close(ticket, BrokerOrderType.SELL, "0.01"))
    assert answer.outcome is SendOutcome.UNKNOWN
    deals = adapter.history_deals(*WINDOW, position_ticket=ticket)
    assert len([d for d in deals if d.entry_raw == int(DealEntryRaw.OUT)]) == 1
    assert not adapter.positions()


def test_a_pending_order_filled_then_a_cancellation_answered_order_changed_finds_the_position() -> None:
    adapter, _, broker = ready()
    placed = adapter.send(
        BrokerRequest(
            action=TradeAction.PENDING,
            symbol=FX,
            order_type=BrokerOrderType.BUY_LIMIT,
            volume=Decimal("0.01"),
            price=Decimal("1.09500"),
            stop_loss=Decimal("1.09000"),
            magic=MAGIC,
            comment=COMMENT,
        )
    )
    assert placed.order_ticket is not None
    quote(broker, "1.09490", "1.09500")  # l'ordre est exécuté sur le serveur
    broker.script_send(ForceRetcode(int(TradeRetcode.ORDER_CHANGED)))
    answer = adapter.send(
        BrokerRequest(action=TradeAction.REMOVE, symbol=FX, order_ticket=placed.order_ticket, magic=MAGIC)
    )
    assert answer.outcome is SendOutcome.UNKNOWN
    history = adapter.history_orders(*WINDOW)
    filled = [o for o in history if o.ticket == placed.order_ticket]
    assert len(filled) == 1 and filled[0].state is OrderState.FILLED
    assert len(adapter.positions()) == 1


def test_reject_cancel_is_still_answered_as_a_refusal() -> None:
    adapter, _, broker = ready()
    broker.script_send(ForceRetcode(int(TradeRetcode.REJECT_CANCEL)))
    answer = adapter.send(market(BrokerOrderType.BUY, sl="1.09000"))
    assert answer.outcome is SendOutcome.REFUSED and not broker.positions()


# --- réponse illisible après order_send ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        SimpleNamespace(retcode="brut-1", comment="", order=0, deal=0, volume=0, price=0, bid=0, ask=0),
        SimpleNamespace(comment="brut-2"),
        SimpleNamespace(retcode=10009, comment="", order="brut-3", deal=0, volume=0, price=0, bid=0, ask=0),
        SimpleNamespace(retcode=10009, comment="", order=0, deal=0, volume="brut-4", price=0, bid=0, ask=0),
    ],
)
def test_an_unreadable_answer_is_a_typed_unknown_outcome_and_a_lost_session(
    answer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    adapter, sim, _ = ready()
    monkeypatch.setattr(sim, "order_send", lambda payload: answer)
    with pytest.raises(Mt5OutcomeUnknownError) as info:
        adapter.send(market(BrokerOrderType.BUY))
    assert not isinstance(info.value, BrokerDisconnectedError)
    assert isinstance(info.value.__cause__, ValueError | TypeError | AttributeError | ArithmeticError)
    assert not adapter.session_open  # la prochaine demande devra reconstater la liaison
    assert "brut" not in str(info.value)  # ni la réponse ni le message d'origine ne sont repris
