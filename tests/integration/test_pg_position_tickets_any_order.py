"""Une fermeture signée sous un ticket plus récent retient la suivante, même demandée sous un ticket plus ancien (ADR
0048, amendement 2, partie A). CI.

Une lecture ancienne peut encore porter l'ancien ticket quand une autre a déjà signé sous le nouveau. L'ancien ticket
est souvent l'identifiant : rien, dans la seconde demande, ne dit alors que la position a changé de ticket. Seule la
base le sait. Les demandes se suivent ici une par une, dans un ordre fixé ; celles qui partent ensemble, et l'ordre des
tickets qui avancent, sont dans ``test_pg_position_tickets.py``. PostgreSQL seul prouve la requête ; ce que l'émetteur
fait de sa réponse est aussi dans ``tests/unit/test_exit_closes_under_older_tickets.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta

import pytest

from tests.integration.test_pg_position_tickets import LATER, ask, failed, signed, tickets, under, unknown
from tests.pg_support import PgTestDatabase
from tests.unit.test_control_exit_issuance import held
from traderia.control.exit_issuance import ExitRefusal, ExitRefusedError
from traderia.control.exits import CommandReading
from traderia.core.ports import BrokerPosition
from traderia.core.provenance import EnvironmentKind

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


@pytest.fixture
def opened() -> BrokerPosition:
    """Une position ouverte par l'ordre du même numéro ; ses numéros ne servent à aucun autre essai."""
    number = uuid.uuid4().int % 10**9 + 1
    return replace(held(), ticket=number, identifier=number)


@pytest.mark.parametrize(
    "shifts",
    [(1, 0), (2, 1), (2, 0), (2, 1, 0), (1, 2, 0)],
    ids=["nouveau-puis-premier", "troisieme-puis-deuxieme", "troisieme-puis-premier", "en-reculant", "aller-retour"],
)
def test_a_close_signed_under_a_newer_ticket_holds_the_next_one(
    db: PgTestDatabase, account: str, opened: BrokerPosition, shifts: tuple[int, ...]
) -> None:
    first, *others = shifts
    ask(db, account, under(opened, first))
    for shift in others:
        with pytest.raises(ExitRefusedError) as refused:
            ask(db, account, under(opened, shift), at=LATER)
        assert refused.value.code is ExitRefusal.PREVIOUS_UNSETTLED
    assert signed(db, account) == 1
    assert tickets(db, account) == [(opened.identifier + first, opened.identifier, "SIMULATED")]


def test_once_settled_the_next_close_leaves_under_the_first_ticket_and_writes_no_pair(
    db: PgTestDatabase, account: str, opened: BrokerPosition
) -> None:
    first = ask(db, account, under(opened, 1))
    asked: list[uuid.UUID] = []

    def read(command_id: uuid.UUID) -> CommandReading:
        asked.append(command_id)
        return failed(command_id)

    second = ask(db, account, opened, at=LATER, read=read)
    assert set(asked) == {first.command_id}  # l'issue de la première a été cherchée avant de signer
    assert second.position_ticket == opened.identifier
    assert (signed(db, account), tickets(db, account)) == (2, [(opened.identifier + 1, opened.identifier, "SIMULATED")])


def test_the_second_close_without_an_outcome_holds_the_third(
    db: PgTestDatabase, account: str, opened: BrokerPosition
) -> None:
    first = ask(db, account, under(opened, 1))

    def read(command_id: uuid.UUID) -> CommandReading:
        return failed(command_id) if command_id == first.command_id else unknown(command_id)

    ask(db, account, opened, at=LATER, read=read)
    for shift in (0, 1, 2):
        with pytest.raises(ExitRefusedError) as refused:
            ask(db, account, under(opened, shift), at=LATER + timedelta(minutes=5), read=read)
        assert refused.value.code is ExitRefusal.PREVIOUS_UNSETTLED
    assert signed(db, account) == 2


def test_an_old_ticket_that_is_the_identifier_of_another_position_holds_nothing(
    db: PgTestDatabase, account: str, opened: BrokerPosition
) -> None:
    """Impossible chez MetaTrader 5. La fermeture sans issue de l'autre position, partie sous son nouveau ticket, ne
    retient pas celle-ci, qui porte aujourd'hui le numéro de l'autre."""
    ask(db, account, under(opened, 1))
    bearer = replace(opened, ticket=opened.identifier, identifier=opened.identifier + 10)
    assert ask(db, account, bearer, at=LATER).position_ticket == opened.identifier
    assert signed(db, account) == 2


def test_the_tickets_known_for_one_account_never_hold_another(
    db: PgTestDatabase, account: str, opened: BrokerPosition
) -> None:
    """Dans le second compte, le même numéro est celui d'une autre position, dont la fermeture est sans issue."""
    other = f"{account}-b"
    ask(db, account, under(opened, 1))
    ask(db, other, replace(opened, ticket=opened.identifier + 1, identifier=opened.identifier + 1))
    ask(db, other, opened, at=LATER)
    assert (signed(db, account), signed(db, other)) == (1, 2)
