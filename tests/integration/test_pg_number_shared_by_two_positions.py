"""Un numéro partagé entre deux positions, sur PostgreSQL : ce que seule la base prouve. CI.

Deux commandes portent le même ticket, pour deux positions différentes. Lever l'une ne libère pas l'autre ; une
fermeture réglée de l'une ne libère pas une fermeture sans issue de l'autre. Le connecteur lit les identifiants notés
pour le ticket d'un déplacement sans issue, et ceux d'aucun autre compte ni ticket. Le reste est dans
``tests/unit/test_a_number_shared_by_two_positions.py``. Un compte neuf par essai, bases jetables, données fictives.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import text

from tests.integration.pg_command_journal_support import moved_stop, ordered, refused_send
from tests.integration.test_pg_position_tickets import LATER, ask, failed, signed, tickets, under, unknown
from tests.integration.test_pg_stop_move_releases import SEQUEL, TICKET, Case
from tests.pg_support import PgTestDatabase
from tests.unit.test_control_exit_issuance import held
from traderia.control.exit_issuance import ExitRefusal, ExitRefusedError
from traderia.control.exits import CommandReading
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.command_journal import MoveRefusal

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


def test_releasing_one_stop_move_keeps_the_other_one_blocking(db: PgTestDatabase, account: str) -> None:
    case = Case(db, account)
    other = moved_stop(db, account)
    assert other.position_ticket == case.moved.model_dump()["position_ticket"]
    case.journal.through(other, *SEQUEL)
    case.release()
    found = case.releases.moves()
    assert [move.command_id for move in found.released] == [case.moved.command_id]
    assert [move.command_id for move in found.pending] == [other.command_id]
    assert refused_send(case.journal, ordered(db, account)) is MoveRefusal.JOURNAL_UNCERTAIN


def test_the_connector_reads_the_identifiers_noted_for_the_ticket_of_the_move(db: PgTestDatabase, account: str) -> None:
    case = Case(db, account)
    [alone] = case.releases.moves().pending
    assert alone.identifiers == frozenset()  # le ticket n'a jamais changé
    noted = [(account, TICKET, 7), (account, TICKET, 9), (account, TICKET + 1, 8), (f"{account}-b", TICKET, 6)]
    with db.as_role("tia_control").begin() as writer:
        for ref, ticket, identifier in noted:
            writer.execute(
                text(
                    "INSERT INTO tia.position_tickets (account_ref, position_ticket, position_identifier) "
                    "VALUES (:a, :t, :i)"
                ),
                {"a": ref, "t": ticket, "i": identifier},
            )
    [waiting] = case.releases.moves().pending
    assert waiting.identifiers == {7, 9}
    case.release()
    [released] = case.releases.moves().released
    assert released.identifiers == {7, 9}


def test_a_settled_close_of_one_never_frees_the_unknown_close_of_the_other(db: PgTestDatabase, account: str) -> None:
    number = uuid.uuid4().int % 10**9 + 1
    first = replace(held(), ticket=number, identifier=number)
    second = replace(first, ticket=number + 1, identifier=number + 5)
    settled = ask(db, account, under(first, 1))

    def read(command_id: uuid.UUID) -> CommandReading:
        return failed(command_id) if command_id == settled.command_id else unknown(command_id)

    ask(db, account, second, at=LATER, read=read)
    with pytest.raises(ExitRefusedError) as refused:
        ask(db, account, second, at=LATER + timedelta(minutes=5), read=read)
    assert refused.value.code is ExitRefusal.PREVIOUS_UNSETTLED
    assert signed(db, account) == 2
    assert [pair[:2] for pair in tickets(db, account)] == [(number + 1, number), (number + 1, number + 5)]
