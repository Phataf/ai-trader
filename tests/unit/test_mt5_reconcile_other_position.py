"""Réconciliation d'une fermeture : une transaction prouvée d'une autre position n'est jamais la sienne.

Cas de départ : la réponse d'une fermeture se perd, XM efface les commentaires, et un stop est touché au même moment sur
une autre position du même symbole et du même volume."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from tests.unit.test_mt5_reconcile import COMMENT, OTHER, T0, History, deal, order, query
from traderia.core.ports import BrokerDeal, BrokerOrderType, DealEntryRaw, DealTypeRaw
from traderia.mt5.reconcile import ReconcileQuery, ReconcileStatus, reconcile

pytestmark = pytest.mark.unit

OURS, ELSEWHERE = 5, 6  # identifiants de position
LATER = T0 + 60  # après toutes les transactions de ces essais


def closed(position: int | None, *, order_ticket: int = 7, comment: str = "") -> BrokerDeal:
    """La sortie d'une position d'achat."""
    out = deal(
        order_ticket * 10, order_ticket=order_ticket, comment=comment, entry=DealEntryRaw.OUT, side=DealTypeRaw.SELL
    )
    return replace(out, position_ticket=position)


def closing(identifiers: frozenset[int] | None = frozenset({OURS})) -> ReconcileQuery:
    return query(order_type=None, position_identifiers=identifiers)


def history(*deals: BrokerDeal) -> History:
    tickets = [one.order_ticket for one in deals if one.order_ticket is not None]
    done = tuple(
        order(ticket, comment=one.comment, order_type=BrokerOrderType.SELL)
        for ticket, one in zip(tickets, deals, strict=True)
    )
    return History(done=done, deals=deals)


def test_a_stop_hit_on_another_position_is_never_our_close() -> None:
    result = reconcile(history(closed(ELSEWHERE)), closing())
    assert result.status is ReconcileStatus.NO_TRACE  # rien ne prouve encore quoi que ce soit : la commande attend
    assert result.reasons == ("ONLY_ANOTHER_POSITION",)  # et ce qui a été vu se dit


def test_our_close_is_found_beside_the_stop_of_another_position() -> None:
    result = reconcile(history(closed(ELSEWHERE, order_ticket=8), closed(OURS)), closing())
    assert result.status is ReconcileStatus.PROBABLE  # commentaire effacé : toujours une décision humaine
    [match] = result.matched
    assert match.order_ticket == 7 and "POSITION" in match.evidence


def test_without_the_position_both_remain_and_nothing_is_decided() -> None:
    result = reconcile(history(closed(ELSEWHERE, order_ticket=8), closed(OURS)), closing(None))
    assert result.status is ReconcileStatus.AMBIGUOUS and len(result.matched) == 2


def test_every_identifier_the_position_may_carry_counts() -> None:
    known = closing(frozenset({OURS, 900}))
    assert reconcile(history(closed(900)), known).status is ReconcileStatus.PROBABLE
    assert reconcile(history(closed(OURS)), known).status is ReconcileStatus.PROBABLE


def test_a_deal_that_names_no_position_proves_nothing() -> None:
    [match] = reconcile(history(closed(None)), closing()).matched
    assert "POSITION" not in match.evidence and match.conflicts == ()


def test_an_order_whose_deals_name_two_positions_stays_in_doubt() -> None:
    """Rien ne prouve qu'il n'est pas le nôtre : il reste montré au propriétaire."""
    half = deal().volume / 2
    first, second = (replace(closed(one), ticket=70 + one, volume=half) for one in (OURS, ELSEWHERE))
    found = History(done=(order(7, comment="", order_type=BrokerOrderType.SELL),), deals=(first, second))
    assert reconcile(found, closing()).status is ReconcileStatus.PROBABLE


def test_the_opening_of_our_own_position_is_never_its_close() -> None:
    """La période peut couvrir plus d'un jour quand l'heure du serveur est en doute : l'ouverture y est aussi."""
    opening = replace(deal(80, order_ticket=8, comment=""), position_ticket=OURS)
    result = reconcile(history(opening), closing())
    assert result.status is ReconcileStatus.NO_TRACE
    assert "DEAL_DIRECTION_MISMATCH" in result.candidates[0].conflicts and result.reasons == ()
    assert reconcile(history(opening, closed(OURS)), closing()).matched[0].order_ticket == 7


def test_the_order_that_opened_our_position_is_never_its_close() -> None:
    """Même lu sans ses transactions : son numéro est l'identifiant de la position."""
    opened = History(done=(order(OURS, comment=""),))
    result = reconcile(opened, closing())
    assert result.status is ReconcileStatus.NO_TRACE and result.candidates[0].conflicts == ("OPENING_ORDER",)
    assert reconcile(opened, closing(None)).status is ReconcileStatus.PROBABLE


@pytest.mark.parametrize("other", ["symbole", "volume", "commande", "periode"])
def test_what_something_else_sets_aside_is_not_told_as_another_position(other: str) -> None:
    seen = closed(ELSEWHERE, comment=OTHER if other == "commande" else "")
    asked: dict[str, dict[str, Any]] = {
        "symbole": {"symbol": "AUTRE"},
        "volume": {"volume": seen.volume * 3},
        "periode": {"window_start": LATER},
    }
    result = reconcile(history(seen), replace(closing(), **asked.get(other, {})))
    assert (result.status, result.reasons) == (ReconcileStatus.NO_TRACE, ())


def test_our_comment_on_the_deal_of_another_position_is_a_contradiction() -> None:
    """Le commentaire dit que c'est elle, la position dit le contraire : jamais réglée seule."""
    result = reconcile(history(closed(ELSEWHERE, comment=COMMENT)), closing())
    assert result.status is ReconcileStatus.AMBIGUOUS and "POSITION_MISMATCH" in result.reasons


def test_our_comment_on_our_position_settles_as_before() -> None:
    result = reconcile(
        history(closed(ELSEWHERE, order_ticket=8, comment=OTHER), closed(OURS, comment=COMMENT)), closing()
    )
    assert result.status is ReconcileStatus.FILLED and result.final


@pytest.mark.parametrize(
    "wrong",
    [
        {"order_type": BrokerOrderType.BUY, "position_identifiers": frozenset({OURS})},
        {"order_type": None, "position_identifiers": frozenset[int]()},
    ],
    ids=["entree", "vide"],
)
def test_the_identifiers_are_those_of_a_close_and_never_empty(wrong: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="identifiants de position"):
        query(**wrong)
