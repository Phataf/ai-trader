"""De quelle entrée signée vient une position ouverte ? (ADR 0048, amendement 2, partie A, points 2 à 4)

Pour dire « c'est une autre position », il faut une preuve entière. Pour dire « c'est peut-être celle que l'on
cherche », le moindre signe suffit, et l'ignorance aussi.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from tests.fake_broker_support import FX, make_broker, quote
from tests.stop_move_release_support import (
    ENTRIES,
    OPENED,
    OTHER_ENTRY,
    SOUGHT_ENTRY,
    TICKET,
    Entry,
    entered,
    entry_deal,
    opening,
    position,
    sought,
)
from traderia.control.position_origin import SeenPosition, Sought, unnamed
from traderia.core.contracts.enums import Side
from traderia.core.ports import BrokerDeal, BrokerOrderType, DealEntryRaw

pytestmark = pytest.mark.unit

LOST = Entry()  # une autre entrée, dont la réponse s'est perdue
WITH_LOST = (SOUGHT_ENTRY, LOST)


def absent(*seen: SeenPosition, entries: tuple[Entry, ...] = ENTRIES) -> bool:
    return sought(TICKET, entries=entries).absent_from(seen)


def test_nothing_open_is_an_absence() -> None:
    assert absent()


def test_nothing_sought_is_never_found() -> None:
    assert sought().absent_from([position(1), position(OPENED)])


@pytest.mark.parametrize("numbers", [(TICKET, TICKET), (900, TICKET), (TICKET, 900)])
def test_either_number_makes_it_the_same_position(numbers: tuple[int, int]) -> None:
    assert not absent(position(*numbers))


def test_the_number_given_by_the_broker_makes_it_another_position() -> None:
    assert absent(position(OPENED))
    assert absent(position(901, OPENED))  # son ticket a changé, son identifiant reste


def test_the_ticket_alone_never_makes_it_another_position() -> None:
    """Un ticket égal au numéro d'une autre entrée ne dit rien : c'est l'identifiant qui nomme l'ordre d'ouverture."""
    assert not absent(position(OPENED, 900))


def test_a_position_without_a_known_origin_may_be_the_one_sought() -> None:
    assert not absent(position(900))
    assert not absent(position(900, opened_by=opening(900)))  # ouverte à la main


def test_a_position_opened_by_the_same_entry_may_be_the_one_sought() -> None:
    comment = SOUGHT_ENTRY.comment
    assert not absent(position(900, comment=comment))
    assert not absent(position(900, opened_by=opening(900, SOUGHT_ENTRY)))
    twice = (SOUGHT_ENTRY, entered(900))  # même avec un numéro connu, notre commentaire l'emporte
    assert not absent(position(900, comment=comment), entries=twice)
    assert not absent(position(900, opened_by=opening(900, SOUGHT_ENTRY)), entries=twice)  # sur le seul ordre


@pytest.mark.parametrize("cut", [16, 20, 31])
def test_a_cut_comment_of_the_same_entry_is_still_a_sign(cut: int) -> None:
    assert not absent(position(OPENED, comment=SOUGHT_ENTRY.comment[:cut]))


def test_a_lost_answer_is_replaced_by_the_whole_opening_order() -> None:
    assert absent(position(900, opened_by=opening(900, LOST)), entries=WITH_LOST)


def test_a_changed_ticket_never_hides_the_opening_order() -> None:
    assert absent(position(950, 900, opened_by=opening(900, LOST)), entries=WITH_LOST)


@pytest.mark.parametrize(
    "deals",
    [
        (),
        (entry_deal(900, position_ticket=901),),
        (entry_deal(900, position_ticket=None),),
        (entry_deal(901, position_ticket=900),),
        (entry_deal(900, order_ticket=None),),
        (entry_deal(900, entry_raw=int(DealEntryRaw.OUT)),),
        (entry_deal(900), entry_deal(900, ticket=2, position_ticket=901)),
    ],
    ids=[
        "aucune-transaction",
        "autre-position",
        "position-absente",
        "autre-ordre",
        "ordre-absent",
        "fermeture",
        "deux-transactions-en-desaccord",
    ],
)
def test_the_opening_order_proves_nothing_unless_its_deals_name_the_position(deals: tuple[BrokerDeal, ...]) -> None:
    """L'ordre, la transaction et la position se nomment l'un l'autre, ou rien n'est prouvé."""
    assert not absent(position(900, opened_by=opening(900, LOST), deals=deals), entries=WITH_LOST)


def test_the_deals_of_another_order_change_nothing() -> None:
    deals = (entry_deal(900), entry_deal(17, position_ticket=16))
    assert absent(position(900, opened_by=opening(900, LOST), deals=deals), entries=WITH_LOST)


def test_the_position_itself_never_replaces_its_opening_order() -> None:
    assert not absent(position(900, comment=LOST.comment), entries=WITH_LOST)


@pytest.mark.parametrize(
    "over",
    [
        {"comment": ""},
        {"symbol": "TESTXAU"},
        {"order_type": BrokerOrderType.SELL},
        {"volume_initial": Decimal("0.04")},
        {"stop_loss": Decimal("1.08")},
        {"stop_loss": None},
        {"ticket": 901},
    ],
    ids=lambda over: next(iter(over)),
)
def test_a_lost_answer_needs_every_value_of_the_opening_order(over: dict[str, Any]) -> None:
    assert not absent(position(900, opened_by=opening(900, LOST, **over)), entries=WITH_LOST)


def test_a_known_number_is_never_replaced_by_a_comment() -> None:
    """Le courtier a rendu 8 pour cette entrée : une position 900 qui porte son commentaire est inconnue."""
    assert not absent(position(900, opened_by=opening(900, OTHER_ENTRY)))


def test_without_the_entry_of_the_position_sought_nothing_is_another_position() -> None:
    """L'entrée cherchée est peut-être justement celle-là, dont la position porte un autre numéro."""
    assert not absent(position(OPENED), entries=(OTHER_ENTRY,))
    assert not absent(position(OPENED), entries=(Entry(), OTHER_ENTRY))
    assert absent(entries=(OTHER_ENTRY,))  # rien d'ouvert : aucun doute


def test_one_known_number_of_a_position_is_enough_to_know_its_entry() -> None:
    """Un ticket changé n'est le numéro d'aucun ordre ; l'identifiant, lui, nomme toujours l'entrée."""
    renumbered = Sought(positions=(frozenset({900, TICKET}),), entries=ENTRIES)
    assert renumbered.absent_from([position(OPENED)])
    assert not renumbered.absent_from([position(901, 900)])


def test_every_position_sought_needs_its_entry() -> None:
    both = sought(TICKET, 777)
    assert not both.absent_from([position(OPENED)])
    assert sought(TICKET, 777, entries=(*ENTRIES, entered(777))).absent_from([position(OPENED)])


def test_one_doubtful_position_among_others_is_enough_and_is_named() -> None:
    known, doubtful = position(OPENED), position(900)
    assert sought(TICKET).maybe_in([known, doubtful]) == (doubtful,)


def test_only_positions_no_number_names_are_read_again() -> None:
    broker = make_broker()
    quote(broker, "1.10000", "1.10010")
    first, second = (broker.inject_position(FX, Side.BUY, Decimal("0.10")) for _ in range(2))
    positions = broker.positions()
    assert [p.identifier for p in unnamed(positions, [entered(first)])] == [second]
    moved = tuple(replace(p, ticket=p.ticket + 100) for p in positions)
    assert unnamed(moved, [entered(first, second)]) == ()
