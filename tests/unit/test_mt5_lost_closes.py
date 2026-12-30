"""L'issue d'une fermeture dont le texte signé est perdu (``mt5.lost_closes``) : chaque condition, seule à manquer.

Le courtier est ici quatre listes que l'essai écrit. Le cas complet conclut ; chaque essai suivant y change **un** fait,
et rien ne doit plus se conclure. Une seconde fermeture dépend de cette réponse : au moindre doute, elle ne part pas.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from tests.fake_broker_support import FX, GOLD, MAGIC, OFFSET_SECONDS, START
from traderia.core.contracts.enums import Side
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import (
    BrokerDeal,
    BrokerDisconnectedError,
    BrokerOrder,
    BrokerOrderType,
    BrokerPosition,
    DealEntryRaw,
    DealTypeRaw,
    FillingPolicy,
    FixedClock,
    OrderState,
    TimePolicy,
)
from traderia.mt5.lost_closes import LostCloses
from traderia.mt5.reconcile import ReconcileResult, ReconcileStatus

pytestmark = pytest.mark.unit

ACCOUNT, OTHER_ACCOUNT = "xm-demo-a", "xm-demo-b"
POSITION, ORDER, OTHER = 501, 601, 777
ASKED, HALF = Decimal("0.04"), Decimal("0.02")
NOTHING = Decimal(0)
SKEW, PASS = timedelta(seconds=5), 2.0
STATUS = ReconcileStatus


@dataclass(frozen=True, slots=True)
class Told:
    account_ref: str = ACCOUNT
    symbol: str = FX
    position_ticket: int = POSITION
    issued_at: datetime = START


@dataclass
class Broker:
    """Répond comme le terminal : dans la période demandée, et pour le seul numéro magique demandé s'il y en a un."""

    held: list[BrokerPosition] = field(default_factory=list)
    waiting: list[BrokerOrder] = field(default_factory=list)
    orders: list[BrokerOrder] = field(default_factory=list)
    deals: list[BrokerDeal] = field(default_factory=list)
    failure: Exception | None = None
    readings: int = 0

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        self.readings += 1
        if self.failure is not None:
            raise self.failure
        return tuple(one for one in self.held if magic in (None, one.magic))

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        return tuple(one for one in self.waiting if magic in (None, one.magic))

    def history_orders(
        self, start: int, end: int, *, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        inside = [one for one in self.orders if start <= one.setup_time_msc // 1000 < end]
        return tuple(one for one in inside if magic in (None, one.magic))

    def history_deals(
        self,
        start: int,
        end: int,
        *,
        magic: int | None = None,
        comment: str | None = None,
        position_ticket: int | None = None,
    ) -> tuple[BrokerDeal, ...]:
        inside = [one for one in self.deals if start <= one.time_msc // 1000 < end]
        return tuple(one for one in inside if magic in (None, one.magic))


class Case:
    """Une fermeture de 0,04 exécutée en entier, 1 seconde après son émission ; la recherche a lieu 2 heures après."""

    def __init__(self) -> None:
        self.command_id: UUID = uuid7()
        self.comment = order_comment(self.command_id)
        self.clock, self.now = FixedClock(START), 1000.0
        self.clock.advance(2 * 3600)
        self.told: Told | None = Told()
        self.asked_base = 0
        self.noted: frozenset[int] = frozenset()  # par le carnet des sorties
        self.pairs: frozenset[tuple[int, int]] = frozenset()  # (ticket, identifiant), tels que la base les garde
        self.offset: int | None = OFFSET_SECONDS
        self.broker = Broker(orders=[self.order()], deals=[self.deal()])
        self.lost = LostCloses(
            ACCOUNT,
            magic=MAGIC,
            told=self._told,
            noted=lambda _ref, _command: self.noted,
            recorded=lambda _ref, _numbers: self.pairs,
            server_offset=lambda: self.offset,
            clock=self.clock,
            clock_skew=SKEW,
            monotonic=lambda: self.now,
        )

    def _told(self, command_id: UUID) -> Told | None:
        assert command_id == self.command_id
        self.asked_base += 1
        return self.told

    def at(self, after: timedelta) -> int:
        """Un instant, en millisecondes de l'heure du serveur."""
        return int((START + after).timestamp() + OFFSET_SECONDS) * 1000

    def order(self, ticket: int = ORDER, *, after: timedelta = timedelta(seconds=1)) -> BrokerOrder:
        return BrokerOrder(
            ticket=ticket,
            symbol=FX,
            order_type=BrokerOrderType.SELL,
            state=OrderState.FILLED,
            volume_initial=ASKED,
            volume_current=NOTHING,
            price_open=Decimal("1.10000"),
            stop_loss=None,
            take_profit=None,
            setup_time_msc=self.at(after),
            done_time_msc=self.at(after),
            time_policy=TimePolicy.GTC,
            expiration=None,
            filling=FillingPolicy.FOK,
            magic=MAGIC,
            comment=self.comment,
            position_ticket=POSITION,
            reason_raw=3,
        )

    def deal(self, order_ticket: int = ORDER) -> BrokerDeal:
        return BrokerDeal(
            ticket=9001,
            order_ticket=order_ticket,
            position_ticket=POSITION,
            time_msc=self.at(timedelta(seconds=1)),
            type_raw=int(DealTypeRaw.SELL),
            entry_raw=int(DealEntryRaw.OUT),
            reason_raw=3,
            symbol=FX,
            volume=ASKED,
            price=Decimal("1.10000"),
            profit=NOTHING,
            commission=NOTHING,
            swap=NOTHING,
            fee=NOTHING,
            magic=MAGIC,
            comment=self.comment,
        )

    def position(self) -> BrokerPosition:
        return BrokerPosition(
            ticket=POSITION,
            identifier=POSITION,
            symbol=FX,
            side=Side.BUY,
            volume=ASKED,
            open_price=Decimal("1.10010"),
            current_price=Decimal("1.10000"),
            stop_loss=None,
            take_profit=None,
            open_time_msc=self.at(timedelta(minutes=-5)),
            magic=MAGIC,
            comment=order_comment(uuid7()),
            profit=NOTHING,
            swap=NOTHING,
            reason_raw=3,
        )

    def search(self) -> ReconcileResult | None:
        return self.lost.search(self.broker, self.command_id)

    # --- les changements

    def the_order(self, **changes: Any) -> None:
        self.broker.orders[0] = replace(self.broker.orders[0], **changes)

    def the_deal(self, **changes: Any) -> None:
        self.broker.deals[0] = replace(self.broker.deals[0], **changes)

    def without_fill(self, state: OrderState) -> None:
        """Vu, terminé, rien d'exécuté : la position est toujours là."""
        self.the_order(state=state, volume_current=ASKED, position_ticket=None)
        self.broker.deals.clear()
        self.broker.held.append(self.position())


@pytest.fixture
def case() -> Case:
    return Case()


# --- ce qui conclut ---------------------------------------------------------------------------------------------------


def test_a_whole_execution_is_written_as_whole(case: Case) -> None:
    found = case.search()
    assert found is not None and found.status is STATUS.FILLED and found.final
    assert found.filled_volume == ASKED and found.matched[0].order_ticket == ORDER


def test_an_execution_cut_short_is_written_as_partial(case: Case) -> None:
    """Le volume demandé que montre l'ordre décide : le volume signé, lui, est perdu."""
    case.the_order(state=OrderState.CANCELED, volume_current=HALF)
    case.the_deal(volume=HALF)
    case.broker.held.append(replace(case.position(), volume=HALF))
    found = case.search()
    assert found is not None and found.status is STATUS.PARTIALLY_FILLED and found.final


@pytest.mark.parametrize("state", [OrderState.REJECTED, OrderState.CANCELED, OrderState.EXPIRED])
def test_an_order_seen_without_any_execution_is_written_as_refused(case: Case, state: OrderState) -> None:
    case.without_fill(state)
    found = case.search()
    assert found is not None and found.status is STATUS.NOT_EXECUTED and found.final


def test_several_deals_that_make_the_whole_volume_conclude(case: Case) -> None:
    case.the_deal(volume=HALF)
    case.broker.deals.append(replace(case.broker.deals[0], ticket=9002))
    found = case.search()
    assert found is not None and found.status is STATUS.FILLED


def test_a_book_that_never_noted_the_close_does_not_hold_the_proof(case: Case) -> None:
    """Le carnet a pu manquer sa note. L'audit, lui, nomme la position."""
    case.noted = frozenset()
    assert case.search() is not None


@pytest.mark.parametrize("noted", [{POSITION}, {POSITION, OTHER}], ids=["la-meme", "avec-un-autre-numero"])
def test_a_book_that_agrees_changes_nothing(case: Case, noted: set[int]) -> None:
    case.noted = frozenset(noted)
    assert case.search() is not None


def test_a_position_that_changed_its_ticket_is_recognised_by_its_identifier(case: Case) -> None:
    """L'audit garde le ticket du moment ; la transaction porte l'identifiant."""
    case.pairs = frozenset({(POSITION, OTHER)})
    case.the_order(position_ticket=OTHER)
    case.the_deal(position_ticket=OTHER)
    assert case.search() is not None


def test_a_server_hour_in_doubt_still_finds_the_order(case: Case) -> None:
    case.offset = None
    assert case.search() is not None


# --- un seul fait manque : rien ne se conclut -------------------------------------------------------------------------


def _no_trace(case: Case) -> None:
    case.broker.orders.clear()
    case.broker.deals.clear()
    case.broker.held.append(case.position())


def _cut_comment(case: Case) -> None:
    case.the_order(comment=case.comment[:-1])


def _longer_comment(case: Case) -> None:
    case.the_order(comment=case.comment + "x")


def _erased_comment(case: Case) -> None:
    case.the_order(comment="")


def _erased_everywhere(case: Case) -> None:
    case.the_order(comment="")
    case.the_deal(comment="")


def _second_order(case: Case) -> None:
    case.broker.orders.append(case.order(OTHER))


def _second_order_much_later(case: Case) -> None:
    """Bien après l'échéance que disait le texte : c'est pourquoi aucune date de la ligne abîmée ne borne rien."""
    case.broker.orders.append(case.order(OTHER, after=timedelta(minutes=110)))


def _second_order_of_another_magic(case: Case) -> None:
    case.broker.orders.append(replace(case.order(OTHER), magic=MAGIC + 1))


def _second_order_with_a_cut_comment(case: Case) -> None:
    case.broker.orders.append(replace(case.order(OTHER), comment=case.comment[:-1]))


def _second_order_still_waiting(case: Case) -> None:
    case.broker.waiting.append(replace(case.order(OTHER), state=OrderState.PLACED, done_time_msc=None))


def _deal_of_an_unseen_order(case: Case) -> None:
    case.broker.deals.append(replace(case.deal(OTHER), ticket=9002))


def _deal_of_an_unseen_order_of_another_magic(case: Case) -> None:
    case.broker.deals.append(replace(case.deal(OTHER), ticket=9002, magic=MAGIC + 1))


def _another_magic(case: Case) -> None:
    case.the_order(magic=MAGIC + 1)


def _refused_yet_a_deal_of_another_magic(case: Case) -> None:
    """L'ordre se dit refusé. Une exécution existe pourtant, sous un autre numéro magique."""
    case.without_fill(OrderState.REJECTED)
    case.broker.deals.append(replace(case.deal(), magic=MAGIC + 1))


def _cut_short_yet_a_second_deal_of_another_magic(case: Case) -> None:
    """Annulé à moitié : notre transaction fait cette moitié, et une seconde dit davantage."""
    case.the_order(state=OrderState.CANCELED, volume_current=HALF)
    case.the_deal(volume=HALF)
    case.broker.deals.append(replace(case.broker.deals[0], ticket=9002, magic=MAGIC + 1))


def _refused_yet_a_position_bears_its_number(case: Case) -> None:
    case.without_fill(OrderState.REJECTED)
    case.broker.held.append(replace(case.position(), ticket=ORDER, identifier=ORDER, magic=MAGIC + 1))


def _executed_yet_a_position_bears_its_number(case: Case) -> None:
    case.broker.held.append(replace(case.position(), ticket=ORDER, identifier=ORDER))


def _another_symbol_at_the_broker(case: Case) -> None:
    case.without_fill(OrderState.REJECTED)
    case.the_order(symbol=GOLD)


def _another_symbol_on_the_line(case: Case) -> None:
    case.told = Told(symbol=GOLD)


def _a_line_and_an_order_that_agree_on_another_symbol(case: Case) -> None:
    """La ligne et l'ordre disent la même chose ; la position visée, elle, en dit une autre."""
    case.told = Told(symbol=GOLD)
    case.without_fill(OrderState.REJECTED)
    case.the_order(symbol=GOLD)


def _a_position_nobody_sees(case: Case) -> None:
    """Refusée, et la position n'est ni ouverte ni dans l'historique : rien ne dit son symbole."""
    case.without_fill(OrderState.REJECTED)
    case.broker.held.clear()


def _deal_of_another_position(case: Case) -> None:
    case.the_deal(position_ticket=OTHER)
    case.broker.held.append(case.position())


def _one_deal_of_two_of_another_position(case: Case) -> None:
    case.the_deal(volume=HALF)
    case.broker.deals.append(replace(case.broker.deals[0], ticket=9002, position_ticket=OTHER))


def _deal_without_its_position(case: Case) -> None:
    case.the_deal(position_ticket=None)
    case.broker.held.append(case.position())


def _deal_that_opens(case: Case) -> None:
    case.the_deal(entry_raw=int(DealEntryRaw.IN))


def _deal_that_closes_by_another(case: Case) -> None:
    case.the_deal(entry_raw=int(DealEntryRaw.OUT_BY))


def _order_on_another_position(case: Case) -> None:
    case.the_order(position_ticket=OTHER)


def _order_not_finished(case: Case) -> None:
    case.the_order(state=OrderState.PARTIAL, volume_current=HALF, done_time_msc=None)
    case.the_deal(volume=HALF)


def _a_filled_order_that_never_ended(case: Case) -> None:
    case.the_order(done_time_msc=None)


def _an_order_without_any_volume(case: Case) -> None:
    case.without_fill(OrderState.REJECTED)
    case.the_order(volume_initial=NOTHING, volume_current=NOTHING)


def _deals_below_what_the_order_says(case: Case) -> None:
    case.the_deal(volume=HALF)


def _filled_without_any_deal(case: Case) -> None:
    case.broker.deals.clear()
    case.broker.held.append(case.position())


def _the_book_names_another_position(case: Case) -> None:
    case.noted = frozenset({OTHER})


def _another_account(case: Case) -> None:
    case.told = Told(account_ref=OTHER_ACCOUNT)


def _nothing_in_the_audit(case: Case) -> None:
    case.told = None


def _an_order_from_before_the_audit(case: Case) -> None:
    early = case.at(timedelta(hours=-2))
    case.the_order(setup_time_msc=early, done_time_msc=early)
    case.the_deal(time_msc=early)
    case.broker.held.append(case.position())


DOUBTS: tuple[Callable[[Case], None], ...] = (
    _no_trace,
    _cut_comment,
    _longer_comment,
    _erased_comment,
    _erased_everywhere,
    _second_order,
    _second_order_much_later,
    _second_order_of_another_magic,
    _second_order_with_a_cut_comment,
    _second_order_still_waiting,
    _deal_of_an_unseen_order,
    _deal_of_an_unseen_order_of_another_magic,
    _another_magic,
    _refused_yet_a_deal_of_another_magic,
    _cut_short_yet_a_second_deal_of_another_magic,
    _refused_yet_a_position_bears_its_number,
    _executed_yet_a_position_bears_its_number,
    _another_symbol_at_the_broker,
    _another_symbol_on_the_line,
    _a_line_and_an_order_that_agree_on_another_symbol,
    _a_position_nobody_sees,
    _deal_of_another_position,
    _one_deal_of_two_of_another_position,
    _deal_without_its_position,
    _deal_that_opens,
    _deal_that_closes_by_another,
    _order_on_another_position,
    _order_not_finished,
    _a_filled_order_that_never_ended,
    _an_order_without_any_volume,
    _deals_below_what_the_order_says,
    _filled_without_any_deal,
    _the_book_names_another_position,
    _another_account,
    _nothing_in_the_audit,
    _an_order_from_before_the_audit,
)


@pytest.mark.parametrize("change", DOUBTS, ids=[change.__name__.strip("_") for change in DOUBTS])
def test_one_missing_fact_concludes_nothing(case: Case, change: Callable[[Case], None]) -> None:
    change(case)
    assert case.search() is None


def test_an_audit_dated_after_now_asks_the_broker_nothing(case: Case) -> None:
    """L'heure du poste a reculé : la période serait vide, et son silence ne prouverait rien."""
    case.told = Told(issued_at=START + timedelta(hours=5))
    assert case.search() is None and case.broker.readings == 0


# --- le rythme --------------------------------------------------------------------------------------------------------


def searched(case: Case, seconds: float) -> None:
    until = case.now + seconds
    while case.now < until:
        if case.lost.due(case.command_id):
            case.search()
        case.now += PASS


def test_a_close_without_any_trace_is_searched_less_and_less_often(case: Case) -> None:
    """Tout de suite, puis après 10, 20 et 40 secondes, puis chaque minute. L'audit, trouvé, ne se relit plus."""
    _no_trace(case)
    searched(case, 70)
    assert case.broker.readings == 3
    searched(case, 600)
    assert case.broker.readings == 13 and case.asked_base == 1


def test_an_audit_that_says_nothing_is_read_again_only_every_five_minutes(case: Case) -> None:
    """La base le parcourt en entier à chaque fois. Le courtier, lui, n'est pas interrogé pour rien."""
    case.told = None
    searched(case, 299)
    assert case.asked_base == 1
    searched(case, 599)
    assert case.asked_base == 3 and case.broker.readings == 0


def test_a_reading_that_fails_is_never_an_answer_and_stays_due(case: Case) -> None:
    case.broker.failure = BrokerDisconnectedError("liaison")
    with pytest.raises(BrokerDisconnectedError):
        case.search()
    assert case.lost.due(case.command_id)
    case.broker.failure = None
    assert case.search() is not None


def test_a_trace_that_comes_late_is_found_at_a_later_search(case: Case) -> None:
    orders, deals = list(case.broker.orders), list(case.broker.deals)
    _no_trace(case)
    assert case.search() is None and not case.lost.due(case.command_id)
    case.broker.held.clear()
    case.broker.orders, case.broker.deals = orders, deals
    case.now += 10
    assert case.lost.due(case.command_id) and case.search() is not None
