"""Ce que la base dit encore d'une fermeture dont le texte signé est abîmé. CI seulement.

- ``ContractStore.damaged_closes`` : les lignes abîmées du compte, sans demander de fermeture ;
- ``PgLostCloses`` : la position visée, retrouvée dans l'audit.

Banc de ``test_pg_damaged_close_line`` : un compte neuf par essai, une base jetable, la ligne abîmée par
un compte d'administration. Aucun courtier.
"""

from __future__ import annotations

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.integration.pg_command_journal_support import tamper
from tests.integration.test_pg_damaged_close_line import DAMAGE, FIRST, LATER, OTHER, Desk, db, desk
from tests.pg_support import PgTestDatabase
from traderia.core.ids import uuid7
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.lost_closes import LostClose, PgLostCloses
from traderia.storage.db.records import ContractStore, DamagedClose

pytestmark = pytest.mark.integration
__all__ = ["db", "desk"]  # les montages du banc

AIMED_ELSEWHERE = (
    "UPDATE tia.audit_events SET body_json = "
    r"""regexp_replace(body_json, '("position_ticket"[^0-9]+)[0-9]+', '\11') """
    "WHERE strpos(body_json, CAST(:c AS text)) > 0"
)


REFUSED = (  # un champ que le contrat ne connaît pas, et l'empreinte qui va avec : la base croit le texte intact
    "UPDATE tia.management_commands SET (payload, payload_sha256) = "
    "(SELECT changed.t, encode(sha256(convert_to(changed.t, 'UTF8')), 'hex') "
    "FROM (SELECT jsonb_set(payload::jsonb, '{inconnu}', '1')::text AS t) AS changed) WHERE command_id = :c"
)


def lost_closes(desk: Desk) -> PgLostCloses:
    return PgLostCloses(desk.db.as_role("tia_control"))


def damaged(desk: Desk) -> tuple[DamagedClose, ...]:
    return ContractStore(desk.db.as_role("tia_control")).damaged_closes(desk.account)


@pytest.mark.parametrize("how", list(DAMAGE))
def test_the_reading_at_the_start_finds_what_a_close_would_find(desk: Desk, how: str) -> None:
    command = desk.damaged(how)
    found = damaged(desk)
    assert [(one.command_id, one.account_ref, one.symbol) for one in found] == [
        (command.command_id, desk.account, command.symbol)
    ]
    with desk.db.as_role("tia_control").connect() as connection:
        for position in (FIRST, OTHER):
            closes = ContractStore(desk.db.as_role("tia_control")).position_closes(
                desk.account, position.ticket, connection=connection
            )
            assert tuple(one for one in closes if isinstance(one, DamagedClose)) == found


def test_a_text_that_the_contract_refuses_is_found_without_asking_its_position(desk: Desk) -> None:
    command = desk.close(FIRST)
    tamper(desk.db, REFUSED, command)
    [found] = damaged(desk)
    assert found.command_id == command.command_id and found.only_from_its_position
    store = ContractStore(desk.db.as_role("tia_control"))
    with desk.db.as_role("tia_control").connect() as connection:
        assert store.position_closes(desk.account, FIRST.ticket, connection=connection) == (found,)
        assert store.position_closes(desk.account, OTHER.ticket, connection=connection) == ()
    desk.issuer.look(damaged(desk))
    desk.close(OTHER, late=True)
    assert desk.issuer.damaged == {command.command_id}


def test_an_intact_account_and_another_account_have_none(desk: Desk) -> None:
    desk.close(FIRST)
    assert damaged(desk) == ()
    other = Desk(desk.db)
    other.damaged("texte coupé")
    assert damaged(desk) == ()


@pytest.mark.parametrize("how", list(DAMAGE))
def test_the_audit_still_gives_the_position(desk: Desk, how: str) -> None:
    command = desk.damaged(how)
    desk.close(OTHER, late=True)
    assert lost_closes(desk)(command.command_id) == LostClose(
        account_ref=desk.account, symbol=command.symbol, position_ticket=FIRST.ticket, issued_at=NOW
    )


def test_a_command_the_base_never_had_gives_nothing(desk: Desk) -> None:
    desk.damaged("texte coupé")
    assert lost_closes(desk)(uuid7()) is None


def test_an_audit_changed_too_is_never_believed(pg_db: PgTestDatabase) -> None:
    """Une base à lui : un audit abîmé le reste, et aucune fermeture des essais suivants ne pourrait s'y inscrire."""
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as base:
        own = Desk(base)
        command = own.damaged("texte coupé")
        tamper(base, AIMED_ELSEWHERE, command)
        with capture_logs() as logs:
            assert lost_closes(own)(command.command_id) is None
    assert [line["event"] for line in logs] == ["lost_closes.audit_unusable"]


def test_the_date_is_that_of_the_audit_and_never_of_the_damaged_line(desk: Desk) -> None:
    command = desk.damaged("texte coupé")
    tamper(
        desk.db,
        "UPDATE tia.management_commands SET created_at = created_at + interval '1 day', "
        "expires_at = expires_at + interval '1 day' WHERE command_id = :c",
        command,
    )
    found = lost_closes(desk)(command.command_id)
    assert found is not None and found.issued_at == NOW < LATER
