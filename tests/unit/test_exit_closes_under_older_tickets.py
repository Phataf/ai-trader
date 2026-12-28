"""Ce que l'émetteur fait des fermetures que la base lui rend, quand une position a porté plusieurs tickets (ADR 0048,
amendement 2, partie A).

Interrogée sur un identifiant, la base rend aussi les fermetures signées sous les autres tickets qu'elle lui connaît.
Elles comptent toutes, même si la position lue ne montre aucun changement : une lecture ancienne peut encore porter le
premier ticket. Interrogée sur un ancien ticket, elle peut rendre celles d'une autre position, dont ce numéro serait
l'identifiant : elles ne retiennent rien. Base en mémoire, qui répond ici comme la requête ; la requête elle-même est
dans ``tests/integration/test_pg_position_tickets_any_order.py``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from tests.unit.test_control_exit_issuance import (
    AT,
    LATER,
    BrokenAudit,
    Statuses,
    held,
    issue,
    issuer,
    refused_code,
    request,
)
from tests.unit.test_exit_follows_its_position import TicketStore
from traderia.control.exit_issuance import ExitRefusal
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ports import BrokerPosition

FIRST = 501  # l'identifiant de la position, et son premier ticket
OTHER = 601


class LikeTheBase(TicketStore):
    """Rend ce que la requête rend : les fermetures de ce numéro, et de chaque ticket connu pour cet identifiant."""

    def position_closes(
        self, account_ref: str, position_ticket: int, *, connection: Any
    ) -> tuple[ManagementCommand, ...]:
        known = {ticket for account, ticket, one in self.tickets if (account, one) == (account_ref, position_ticket)}
        found: list[ManagementCommand] = []
        for ticket in sorted(known | {position_ticket}):
            found.extend(super().position_closes(account_ref, ticket, connection=connection))
        return tuple(sorted(found, key=lambda command: command.created_at))


type Ask = Callable[..., Any]


@pytest.fixture
def outcomes() -> Statuses:
    return Statuses()


@pytest.fixture
def the_issuer(monkeypatch: pytest.MonkeyPatch, outcomes: Statuses) -> Any:
    return issuer(monkeypatch, [], BrokenAudit(), read=outcomes, store=LikeTheBase())


def under(ticket: int, identifier: int = FIRST) -> BrokerPosition:
    return replace(held(ticket=ticket), identifier=identifier)


def closing(ask: Ask, the_issuer: Any, position: BrokerPosition, *, late: bool = False) -> Any:
    wanted = request(ManagementReason.HOLDING_RULE, ManagementAction.CLOSE, position_ticket=position.ticket)
    return ask(the_issuer, wanted, positions=(position,), now=LATER if late else AT)


@pytest.mark.parametrize("newer", [(502,), (502, 503)], ids=["un-changement", "deux-changements"])
def test_a_close_signed_under_a_newer_ticket_holds_the_one_asked_under_the_first(
    the_issuer: Any, outcomes: Statuses, newer: tuple[int, ...]
) -> None:
    for ticket in newer:
        command = closing(issue, the_issuer, under(ticket), late=ticket != newer[0])
        outcomes.set(command, CommandStatus.UNKNOWN if ticket == newer[-1] else CommandStatus.FAILED)
    assert closing(refused_code, the_issuer, under(FIRST), late=True) is ExitRefusal.PREVIOUS_UNSETTLED


def test_once_the_newer_one_has_failed_the_first_ticket_may_leave(the_issuer: Any, outcomes: Statuses) -> None:
    outcomes.set(closing(issue, the_issuer, under(502)), CommandStatus.FAILED)
    assert closing(issue, the_issuer, under(FIRST), late=True).position_ticket == FIRST


def test_an_old_ticket_that_is_the_identifier_of_another_position_holds_nothing(
    the_issuer: Any, outcomes: Statuses
) -> None:
    """Impossible chez MetaTrader 5 : la seconde position porte le numéro de la première, dont la fermeture est partie
    sous un autre ticket et reste sans issue."""
    outcomes.set(closing(issue, the_issuer, under(502)), CommandStatus.UNKNOWN)
    assert closing(issue, the_issuer, under(FIRST, OTHER), late=True).position_ticket == FIRST


def test_a_close_without_outcome_under_the_shared_ticket_itself_still_holds(
    the_issuer: Any, outcomes: Statuses
) -> None:
    """Dans ce doute-là, rien ne dit de quelle position elle est : elle retient, comme avant."""
    outcomes.set(closing(issue, the_issuer, under(FIRST)), CommandStatus.UNKNOWN)
    assert closing(refused_code, the_issuer, under(FIRST, OTHER), late=True) is ExitRefusal.PREVIOUS_UNSETTLED
