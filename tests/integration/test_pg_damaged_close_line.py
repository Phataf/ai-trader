"""Une fermeture signée dont le texte est abîmé en base n'empêche plus de fermer les autres positions. CI seulement.

Le défaut d'origine est rejoué ici avec l'ancienne requête : elle convertissait chaque texte du compte avant de choisir
la position, donc une seule ligne illisible faisait échouer la lecture de toutes les autres.

La ligne est abîmée par l'administrateur, déclencheurs contournés, comme le ferait une altération. Un compte neuf par
essai, une base jetable, un courtier inventé.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.pg_command_journal_support import tamper
from tests.integration.test_pg_issuance import AT, audit_log
from tests.pg_support import PgTestDatabase
from tests.unit.test_control_commands import BINDING, RING, SETTINGS
from tests.unit.test_control_exit_issuance import held, spec
from tests.unit.test_exit_damaged_close_line import Knowing
from traderia.control.exit_issuance import ExitIssuer, ExitRefusal, ExitRefusedError, ExitRequest
from traderia.control.exits import CommandReading
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ports import BrokerPosition
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.records import ContractStore, DamagedClose

pytestmark = pytest.mark.integration

LATER = AT + timedelta(minutes=5)
FORMER = (  # recopiée mot pour mot du code d'avant
    "SELECT payload, payload_sha256 FROM tia.management_commands "
    "WHERE account_ref = :a AND action IN ('CLOSE', 'PARTIAL_CLOSE') "
    "AND (payload::jsonb ->> 'position_ticket')::bigint = ANY (ARRAY("
    "SELECT CAST(:t AS bigint) UNION SELECT position_ticket FROM tia.position_tickets "
    "WHERE account_ref = :a AND position_identifier = :t)) "
    "ORDER BY created_at, command_id"
)
DAMAGE = {
    "texte coupé": "UPDATE tia.management_commands SET payload = left(payload, 40) WHERE command_id = :c",
    "texte vide": "UPDATE tia.management_commands SET payload = '' WHERE command_id = :c",
    "numéro illisible": "UPDATE tia.management_commands SET payload = jsonb_set(payload::jsonb, '{position_ticket}', "
    "'\"x\"')::text WHERE command_id = :c",
    "autre numéro": "UPDATE tia.management_commands SET payload = jsonb_set(payload::jsonb, '{position_ticket}', "
    "'1')::text WHERE command_id = :c",
    "sans numéro": "UPDATE tia.management_commands SET payload = (payload::jsonb - 'position_ticket')::text "
    "WHERE command_id = :c",
    "pas un objet": "UPDATE tia.management_commands SET payload = '[]' WHERE command_id = :c",
    "autre empreinte": "UPDATE tia.management_commands SET payload_sha256 = repeat('0', 64) WHERE command_id = :c",
}
STOPS_EVERYTHING = ("texte coupé", "texte vide", "numéro illisible")


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


class Desk:
    def __init__(self, db: PgTestDatabase) -> None:
        self.db, self.account, self.book = db, f"sim-{uuid.uuid4().hex[:12]}", Knowing()
        self.status = CommandStatus.UNKNOWN
        self.issuer = ExitIssuer(
            db.as_role("tia_control"),
            audit=audit_log(db),
            book=self.book,
            read=lambda _command: CommandReading(status=self.status, at=AT, reason="essai"),
            keyring=RING,
            binding=replace(BINDING, account_ref=self.account),
            settings=SETTINGS,
        )

    def close(self, position: BrokerPosition, *, late: bool = False) -> ManagementCommand:
        at = LATER if late else AT
        return self.issuer.issue(
            ExitRequest(
                account_ref=self.account,
                reason=ManagementReason.HOLDING_RULE,
                action=ManagementAction.CLOSE,
                position_ticket=position.ticket,
            ),
            positions=(position,),
            orders=(),
            spec=spec(),
            positions_as_of=at,
            now=at,
        )

    def refused(self, position: BrokerPosition) -> ExitRefusal:
        with pytest.raises(ExitRefusedError) as refused:
            self.close(position, late=True)
        return refused.value.code

    def damaged(self, how: str) -> ManagementCommand:
        command = self.close(FIRST)
        tamper(self.db, DAMAGE[how], command)
        return command


FIRST, OTHER = held(), held(ticket=held().ticket + 1)


@pytest.fixture
def desk(db: PgTestDatabase) -> Desk:
    return Desk(db)


@pytest.mark.parametrize("how", STOPS_EVERYTHING)
def test_the_former_query_failed_for_every_position_of_the_account(desk: Desk, how: str) -> None:
    desk.damaged(how)
    with pytest.raises(DBAPIError) as refused, desk.db.as_role("tia_control").connect() as connection:
        connection.execute(text(FORMER), {"a": desk.account, "t": OTHER.ticket}).all()
    assert getattr(refused.value.orig, "sqlstate", None) == "22P02"


@pytest.mark.parametrize("how", list(DAMAGE))
def test_another_position_still_closes_and_the_damaged_one_never_twice(desk: Desk, how: str) -> None:
    command = desk.damaged(how)
    assert desk.close(OTHER, late=True).position_ticket == OTHER.ticket
    assert desk.issuer.damaged == {command.command_id}
    assert desk.refused(FIRST) is ExitRefusal.PREVIOUS_UNSETTLED
    desk.book.silent = True  # le carnet ne la connaît pas : le même symbole attend
    assert desk.refused(replace(OTHER, ticket=OTHER.ticket + 1, identifier=OTHER.ticket + 1)) is (
        ExitRefusal.PREVIOUS_UNSETTLED
    )


@pytest.mark.parametrize("how", list(DAMAGE))
def test_once_finished_a_damaged_close_holds_nothing(desk: Desk, how: str) -> None:
    desk.damaged(how)
    desk.status = CommandStatus.FAILED
    assert desk.close(FIRST, late=True).position_ticket == FIRST.ticket


@pytest.mark.parametrize("how", list(DAMAGE))
def test_the_store_returns_the_position_asked_and_every_damaged_line(desk: Desk, how: str) -> None:
    first = desk.damaged(how)
    second = desk.close(OTHER, late=True)
    store = ContractStore(desk.db.as_role("tia_control"))
    broken = DamagedClose(
        command_id=first.command_id, account_ref=desk.account, symbol=first.symbol, expires_at=first.expires_at
    )
    with desk.db.as_role("tia_control").begin() as connection:
        assert store.position_closes(desk.account, OTHER.ticket, connection=connection) == (broken, second)
        assert store.position_closes(desk.account, FIRST.ticket, connection=connection) == (broken,)
        assert store.position_closes(f"{desk.account}-b", FIRST.ticket, connection=connection) == ()


def test_without_any_damage_each_position_sees_only_its_own_closes(desk: Desk) -> None:
    first, second = desk.close(FIRST), desk.close(OTHER)
    store = ContractStore(desk.db.as_role("tia_control"))
    with desk.db.as_role("tia_control").begin() as connection:
        assert store.position_closes(desk.account, FIRST.ticket, connection=connection) == (first,)
        assert store.position_closes(desk.account, OTHER.ticket, connection=connection) == (second,)
    assert desk.issuer.damaged == frozenset()
