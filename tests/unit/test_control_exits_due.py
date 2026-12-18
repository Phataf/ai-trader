"""Sorties dues d'un compte à une date donnée (173-Q3, décision du propriétaire du 2026-12-18 à 11:40).

« Aucune nouvelle entrée sur un compte lorsqu'une sortie reste due. Les sorties protectrices demeurent prioritaires. »
``exits_due`` dit quelles positions du compte ont une sortie décidée et pas encore finie à ``as_of``, le début de la
lecture du courtier. Comme pour les entrées sans issue, une sortie finie pendant la lecture compte encore : sa
position peut être dans les positions lues.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest

from tests.factories import NOW
from traderia.control.exits import ExitDuty, HeldExit, IssuedExit, exits_due
from traderia.core.contracts.enums import ManagementReason

pytestmark = pytest.mark.unit

A, B = "xm-demo-a", "xm-demo-b"


def held(ticket: int, *, account_ref: str = A, done_at: timedelta | None = None) -> HeldExit:
    duty = ExitDuty(
        account_ref=account_ref,
        position_ticket=ticket,
        reason=ManagementReason.MISSING_STOP,
        commands=(IssuedExit(command_id=uuid4(), expires_at=NOW + timedelta(seconds=30)),),
    )
    return HeldExit(duty=duty, done_at=None if done_at is None else NOW + done_at)


def test_an_exit_not_done_is_due_and_names_its_position() -> None:
    read = exits_due([held(7)], A, as_of=NOW, read_at=NOW + timedelta(seconds=2))
    assert read.position_tickets == (7,)
    assert (read.as_of, read.read_at) == (NOW, NOW + timedelta(seconds=2))


def test_an_exit_done_exactly_at_the_start_of_the_reading_is_still_due() -> None:
    """Rien ne dit laquelle de la fin de la sortie et du début de la lecture a précédé l'autre."""
    exits = [
        held(1, done_at=-timedelta(microseconds=1)),
        held(2, done_at=timedelta(0)),
        held(3, done_at=timedelta(seconds=1)),
        held(4),
    ]
    assert exits_due(exits, A, as_of=NOW, read_at=NOW + timedelta(seconds=2)).position_tickets == (2, 3, 4)


def test_only_the_exits_of_the_account_count() -> None:
    read = exits_due([held(7, account_ref=B), held(8)], A, as_of=NOW, read_at=NOW)
    assert read.position_tickets == (8,)
    assert exits_due([held(7, account_ref=B)], A, as_of=NOW, read_at=NOW).position_tickets == ()


def test_a_position_is_named_once_and_in_order() -> None:
    """Une seule sortie due par position (option U du 1.7.3) ; d'ici là, deux suivis d'une même position n'en font
    qu'une ligne, et l'ordre ne dépend pas de celui des suivis."""
    read = exits_due([held(9), held(3), held(9, done_at=timedelta(seconds=1))], A, as_of=NOW, read_at=NOW)
    assert read.position_tickets == (3, 9)


def test_no_exit_held_is_an_empty_reading_not_a_missing_one() -> None:
    """Vide se dit seulement quand le suivi a été lu ; une lecture impossible est ``None`` chez l'appelant."""
    read = exits_due([], A, as_of=NOW, read_at=NOW)
    assert read.position_tickets == () and read.as_of == NOW
