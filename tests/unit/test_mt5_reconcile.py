"""Réconciliation sur plusieurs preuves : commentaire modifié, tronqué ou d'une autre commande, ticket connu, historique
temporairement incomplet, exécutions partielles, contradictions. Lecture d'un historique figé (aucun terminal)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from tests.mt5_support import AuditTrail
from traderia.core.contracts.enums import Side
from traderia.core.ids import uuid7
from traderia.core.ports import (
    BrokerDeal,
    BrokerOrder,
    BrokerOrderType,
    BrokerPosition,
    DealEntryRaw,
    DealTypeRaw,
    FillingPolicy,
    OrderState,
    TimePolicy,
)
from traderia.mt5.reconcile import (
    MIN_COMMENT_PREFIX,
    CommentMatch,
    Confidence,
    OutstandingBook,
    OutstandingError,
    OwnerResolution,
    ReconcileQuery,
    ReconcileStatus,
    classify_comment,
    reconcile,
)

pytestmark = pytest.mark.unit

COMMENT = "tia:ABCDEFGHIJKL"
OTHER = "tia:ZZZZZZZZZZZZ"
MAGIC = 260101
SYMBOL = "TESTFX"
T0 = 1_800_000_000  # valeur brute, secondes
VOLUME = Decimal("0.02")


def order(
    ticket: int = 7,
    *,
    comment: str = COMMENT,
    state: OrderState = OrderState.FILLED,
    done: bool = True,
    symbol: str = SYMBOL,
    volume: Decimal = VOLUME,
    remaining: Decimal | None = None,
    order_type: BrokerOrderType = BrokerOrderType.BUY,
    setup_s: int = T0 + 5,
) -> BrokerOrder:
    untouched = Decimal(0) if state is OrderState.FILLED else volume  # sauf avis contraire, rien n'est exécuté
    return BrokerOrder(
        ticket=ticket,
        symbol=symbol,
        order_type=order_type,
        state=state,
        volume_initial=volume,
        volume_current=untouched if remaining is None else remaining,
        price_open=Decimal("1.1"),
        stop_loss=Decimal("1.09"),
        take_profit=None,
        setup_time_msc=setup_s * 1000,
        done_time_msc=(setup_s * 1000 + 50) if done else None,
        time_policy=TimePolicy.GTC,
        expiration=None,
        filling=FillingPolicy.IOC,
        magic=MAGIC,
        comment=comment,
        position_ticket=None,
        reason_raw=3,
    )


def deal(
    ticket: int = 70,
    *,
    order_ticket: int = 7,
    volume: Decimal = VOLUME,
    comment: str = COMMENT,
    entry: DealEntryRaw = DealEntryRaw.IN,
    side: DealTypeRaw = DealTypeRaw.BUY,
) -> BrokerDeal:
    return BrokerDeal(
        ticket=ticket,
        order_ticket=order_ticket,
        position_ticket=order_ticket,
        time_msc=(T0 + 5) * 1000 + 60,
        type_raw=int(side),
        entry_raw=int(entry),
        reason_raw=3,
        symbol=SYMBOL,
        volume=volume,
        price=Decimal("1.1"),
        profit=Decimal(0),
        commission=Decimal(0),
        swap=Decimal(0),
        fee=Decimal(0),
        magic=MAGIC,
        comment=comment,
    )


def position(identifier: int = 7, *, comment: str = COMMENT) -> BrokerPosition:
    return BrokerPosition(
        ticket=identifier,
        identifier=identifier,
        symbol=SYMBOL,
        side=Side.BUY,
        volume=VOLUME,
        open_price=Decimal("1.1"),
        current_price=Decimal("1.1"),
        stop_loss=Decimal("1.09"),
        take_profit=None,
        open_time_msc=(T0 + 5) * 1000,
        magic=MAGIC,
        comment=comment,
        profit=Decimal(0),
        swap=Decimal(0),
        reason_raw=3,
    )


@dataclass
class History:
    pos: tuple[BrokerPosition, ...] = ()
    pending: tuple[BrokerOrder, ...] = ()
    done: tuple[BrokerOrder, ...] = ()
    deals: tuple[BrokerDeal, ...] = ()

    def positions(self, **_: object) -> tuple[BrokerPosition, ...]:
        return self.pos

    def open_orders(self, **_: object) -> tuple[BrokerOrder, ...]:
        return self.pending

    def history_orders(self, start: int, end: int, **_: object) -> tuple[BrokerOrder, ...]:
        return self.done

    def history_deals(self, start: int, end: int, **_: object) -> tuple[BrokerDeal, ...]:
        return self.deals


def query(**overrides: object) -> ReconcileQuery:
    base: dict[str, object] = {
        "comment": COMMENT,
        "magic": MAGIC,
        "symbol": SYMBOL,
        "volume": VOLUME,
        "order_type": BrokerOrderType.BUY,
        "window_start": T0,
        "window_end": T0 + 600,
    }
    base.update(overrides)
    return ReconcileQuery(**base)  # type: ignore[arg-type]


def test_comment_classification() -> None:
    assert classify_comment(COMMENT, COMMENT) is CommentMatch.EXACT
    assert classify_comment(COMMENT[:MIN_COMMENT_PREFIX], COMMENT) is CommentMatch.TRUNCATED
    assert classify_comment(COMMENT[: MIN_COMMENT_PREFIX - 1], COMMENT) is CommentMatch.NONE  # trop court : neutre
    assert classify_comment(COMMENT + " [sl]", COMMENT) is CommentMatch.EXTENDED
    assert classify_comment(OTHER, COMMENT) is CommentMatch.OTHER_COMMAND
    assert classify_comment("so: 49.8%", COMMENT) is CommentMatch.NONE
    assert classify_comment("", COMMENT) is CommentMatch.NONE


def test_full_trace_is_filled_and_final() -> None:
    result = reconcile(History(pos=(position(),), done=(order(),), deals=(deal(),)), query())
    assert result.status is ReconcileStatus.FILLED and result.final and result.filled_volume == VOLUME
    assert result.matched[0].confidence is Confidence.CONFIRMED


def test_comment_alone_is_not_enough_when_attributes_contradict() -> None:
    result = reconcile(History(done=(order(volume=Decimal("0.05")),)), query())
    assert result.status is ReconcileStatus.AMBIGUOUS and "VOLUME_MISMATCH" in result.reasons


def test_erased_comment_with_matching_attributes_is_only_probable() -> None:
    result = reconcile(History(done=(order(comment=""),), deals=(deal(comment=""),)), query())
    assert result.status is ReconcileStatus.PROBABLE and result.reasons == ("ATTRIBUTES_ONLY",)
    assert not result.final


def test_known_ticket_confirms_despite_a_modified_comment() -> None:
    history = History(done=(order(comment="modified"),), deals=(deal(comment="modified"),))
    result = reconcile(history, query(known_order_ticket=7))
    assert result.status is ReconcileStatus.FILLED
    assert "KNOWN_TICKET" in result.matched[0].evidence


def test_traces_of_another_command_are_excluded() -> None:
    result = reconcile(History(done=(order(comment=OTHER),), deals=(deal(comment=OTHER),)), query())
    assert result.status is ReconcileStatus.NO_TRACE and not result.matched


def test_old_tickets_without_comment_are_not_matched() -> None:
    history = History(done=(order(comment=""),), deals=(deal(comment=""),))
    assert reconcile(history, query(tickets_before=frozenset({7}))).status is ReconcileStatus.NO_TRACE
    early = History(done=(order(comment="", setup_s=T0 - 30),))
    assert reconcile(early, query()).status is ReconcileStatus.NO_TRACE  # hors fenêtre : pas même probable


def test_lagging_history_is_incomplete() -> None:
    deals_only = reconcile(History(deals=(deal(volume=Decimal("0.01")),)), query())
    assert deals_only.status is ReconcileStatus.INCOMPLETE and deals_only.reasons == ("DEALS_WITHOUT_ORDER",)
    filled_no_order = reconcile(History(deals=(deal(),)), query())
    assert filled_no_order.status is ReconcileStatus.FILLED and not filled_no_order.final
    assert filled_no_order.reasons == ("HISTORY_ORDER_MISSING",)
    order_only = reconcile(History(done=(order(),)), query())
    assert order_only.status is ReconcileStatus.INCOMPLETE and order_only.reasons == ("ORDER_DONE_WITHOUT_DEALS",)
    position_only = reconcile(History(pos=(position(),)), query())
    assert position_only.status is ReconcileStatus.INCOMPLETE


def test_partial_fills() -> None:
    half = Decimal("0.01")
    open_rest = reconcile(
        History(pending=(order(state=OrderState.PARTIAL, done=False, remaining=half),), deals=(deal(volume=half),)),
        query(),
    )
    assert open_rest.status is ReconcileStatus.PARTIALLY_FILLED and not open_rest.final
    cancelled_rest = reconcile(
        History(done=(order(state=OrderState.CANCELED, remaining=half),), deals=(deal(volume=half),)), query()
    )
    assert cancelled_rest.status is ReconcileStatus.PARTIALLY_FILLED and cancelled_rest.final
    assert cancelled_rest.filled_volume == half


def test_pending_and_not_executed_orders() -> None:
    pending = reconcile(History(pending=(order(state=OrderState.PLACED, done=False),)), query())
    assert pending.status is ReconcileStatus.PENDING and not pending.final
    rejected = reconcile(History(done=(order(state=OrderState.REJECTED),)), query())
    assert rejected.status is ReconcileStatus.NOT_EXECUTED and rejected.final


def test_several_candidates_or_wrong_direction_need_a_human() -> None:
    twice = History(done=(order(), order(8)), deals=(deal(), deal(80, order_ticket=8)))
    assert reconcile(twice, query()).status is ReconcileStatus.AMBIGUOUS
    wrong_side = History(done=(order(),), deals=(deal(side=DealTypeRaw.SELL),))
    result = reconcile(wrong_side, query())
    assert result.status is ReconcileStatus.AMBIGUOUS and "DEAL_DIRECTION_MISMATCH" in result.reasons


def test_query_is_validated() -> None:
    with pytest.raises(ValueError, match="commentaire"):
        query(comment="manual")
    with pytest.raises(ValueError, match="volume"):
        query(volume=Decimal(0))


# ------------------------------------------------------------------------------------- registre des issues inconnues

NOW = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)


def book_with_one() -> tuple[OutstandingBook, AuditTrail, UUID]:
    audit = AuditTrail()
    book = OutstandingBook(audit)
    command_id = uuid7()
    book.open(command_id, query(), opened_at=NOW, stop_move_of=None)
    return book, audit, command_id


def resolution(command_id: UUID, status: ReconcileStatus, ticket: int | None) -> OwnerResolution:
    return OwnerResolution(
        command_id=command_id,
        status=status,
        order_ticket=ticket,
        evidence="relevé du terminal consulté par le propriétaire",
        decided_by="owner",
        decided_at=NOW,
    )


def test_unknown_outcome_blocks_until_a_confirmed_safe_state() -> None:
    book, audit, command_id = book_with_one()
    assert book.blocking
    partial = History(deals=(deal(volume=Decimal("0.01")),))  # transactions sans leur ordre : INCOMPLETE
    for history in (History(), partial):  # NO_TRACE, puis INCOMPLETE : relire, jamais conclure
        result = reconcile(history, query())
        assert result.status in {ReconcileStatus.NO_TRACE, ReconcileStatus.INCOMPLETE}
        assert not book.record(command_id, result)
        assert book.blocking and not book.entries()[0].needs_owner
    full = reconcile(History(pos=(position(),), done=(order(),), deals=(deal(),)), query())
    assert book.record(command_id, full)
    assert not book.blocking
    assert [e[1] for e in audit.events] == [
        "order.outcome.unknown",
        "order.reconciliation.open",
        "order.reconciliation.open",
        "order.reconciled",
    ]


@pytest.mark.parametrize(
    "history",
    [
        History(done=(order(comment=""),), deals=(deal(comment=""),)),  # PROBABLE
        History(done=(order(volume=Decimal("0.05")),)),  # AMBIGUOUS
        History(done=(order(), order(ticket=8)), deals=(deal(), deal(ticket=80, order_ticket=8))),  # plusieurs
    ],
)
def test_probable_or_ambiguous_stays_blocking_and_awaits_the_owner(history: History) -> None:
    book, _, command_id = book_with_one()
    result = reconcile(history, query())
    assert result.status in {ReconcileStatus.PROBABLE, ReconcileStatus.AMBIGUOUS}
    assert not book.record(command_id, result)
    assert book.blocking and book.entries()[0].needs_owner
    assert not book.record(command_id, reconcile(history, query()))  # relire ne suffit pas
    assert book.blocking


def test_owner_resolution_names_an_observed_ticket_and_is_audited() -> None:
    book, audit, command_id = book_with_one()
    with pytest.raises(OutstandingError, match="réconcilier avant"):
        book.resolve(resolution(command_id, ReconcileStatus.FILLED, 7))
    history = History(done=(order(comment=""),), deals=(deal(comment=""),))
    book.record(command_id, reconcile(history, query()))
    with pytest.raises(OutstandingError, match="absent des candidats"):
        book.resolve(resolution(command_id, ReconcileStatus.FILLED, 999))
    assert book.blocking
    book.resolve(resolution(command_id, ReconcileStatus.FILLED, 7))
    assert not book.blocking
    category, action, subject, payload = audit.events[-1]
    assert (category, action, subject) == ("ORDER", "order.reconciliation.resolved_by_owner", str(command_id))
    assert payload["from_status"] == "PROBABLE" and payload["order_ticket"] == 7


def test_resolution_states_a_safe_state_with_its_evidence() -> None:
    command_id = uuid7()
    for status in (ReconcileStatus.PROBABLE, ReconcileStatus.NO_TRACE, ReconcileStatus.INCOMPLETE):
        with pytest.raises(ValueError, match="état sûr"):
            resolution(command_id, status, 7)
    with pytest.raises(ValueError, match="ticket"):
        resolution(command_id, ReconcileStatus.FILLED, None)
    with pytest.raises(ValueError, match="ticket"):
        resolution(command_id, ReconcileStatus.NOT_EXECUTED, 7)
    with pytest.raises(ValueError, match="preuve"):
        OwnerResolution(command_id, ReconcileStatus.NOT_EXECUTED, None, " ", "owner", NOW)


def test_book_refuses_duplicates_unknown_commands_and_foreign_queries() -> None:
    book, _, command_id = book_with_one()
    with pytest.raises(OutstandingError, match="déjà"):
        book.open(command_id, query(), opened_at=NOW, stop_move_of=None)
    with pytest.raises(OutstandingError, match="absente"):
        book.record(uuid7(), reconcile(History(), query()))
    with pytest.raises(OutstandingError, match="autre requête"):
        book.record(command_id, reconcile(History(), query(volume=Decimal("0.05"))))
