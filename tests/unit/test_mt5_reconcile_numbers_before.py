"""Réconciliation et liste d'avant l'envoi : une liste absente n'est pas une liste vide."""

from __future__ import annotations

import pytest

from tests.unit.test_mt5_reconcile import COMMENT, History, deal, order, query
from traderia.mt5.reconcile import ReconcileStatus, reconcile

pytestmark = pytest.mark.unit

ERASED = History(done=(order(comment=""),), deals=(deal(comment=""),))
"""L'ordre n° 7, sans commentaire : seuls ses attributs peuvent le rattacher à la commande."""


def test_a_number_already_there_is_never_the_one_of_the_command() -> None:
    assert reconcile(ERASED, query(tickets_before=frozenset({7}))).status is ReconcileStatus.NO_TRACE


def test_an_empty_list_proves_that_the_number_is_new() -> None:
    result = reconcile(ERASED, query(tickets_before=frozenset()))
    assert result.status is ReconcileStatus.PROBABLE
    assert "NEW_TICKET" in result.matched[0].evidence


def test_without_a_list_nothing_says_that_the_number_is_new() -> None:
    """Toujours une décision humaine, jamais un règlement ; la preuve manquante est nommée."""
    result = reconcile(ERASED, query(tickets_before=None))
    assert result.status is ReconcileStatus.PROBABLE
    assert "NEW_TICKET" not in result.matched[0].evidence
    assert "TICKETS_BEFORE_UNKNOWN" in result.matched[0].evidence


@pytest.mark.parametrize("before", [None, frozenset[int](), frozenset({7})], ids=["absente", "vide", "deja-la"])
def test_the_comment_of_the_command_is_enough_whatever_the_list(before: frozenset[int] | None) -> None:
    history = History(done=(order(comment=COMMENT),), deals=(deal(comment=COMMENT),))
    assert reconcile(history, query(tickets_before=before)).status is ReconcileStatus.FILLED
