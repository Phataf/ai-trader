"""Une fermeture signée dont le texte est abîmé en base ne retient que les positions qu'elle peut viser.

Avant, une seule ligne illisible faisait échouer la lecture de toutes les fermetures du compte : aucune ne se signait
plus. Ici, l'émetteur la met à part. Son état se lit encore au journal des commandes, par son numéro :

- finie, elle ne retient rien ;
- sans issue, elle retient sa position, et toute position dont on ne peut pas prouver qu'elle est une autre ;
- jamais une seconde fermeture dans le doute.

Base en mémoire, tous les prix sont inventés.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping
from dataclasses import replace
from datetime import timedelta
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from structlog.testing import capture_logs

from tests.damaged_close_support import SomeDamaged
from tests.factories import NOW
from tests.unit.test_control_commands import BINDING
from tests.unit.test_control_exit_book import gone
from tests.unit.test_control_exit_issuance import (
    AT,
    LATER,
    MAY_STILL_ACT,
    NOTHING_DONE,
    POSITION,
    BrokenAudit,
    NotedBook,
    Statuses,
    held,
    issue,
    issuer,
    refused_code,
    request,
)
from tests.unit.test_exit_follows_its_position import TicketStore
from traderia.control.exit_book import ExitBook, MemoryExitDutyStore
from traderia.control.exit_issuance import ExitIssuer, ExitRefusal
from traderia.control.exits import CommandReading, IssuedExit
from traderia.control.position_identity import PositionNumbers
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ids import order_comment
from traderia.core.ports import BrokerPosition
from traderia.storage.db.records import ContractStore, DamagedClose, payload_of

pytestmark = pytest.mark.unit

A = BINDING.account_ref
OTHER = 502  # une autre position du même compte
DAMAGED, RESTORED = "management_command_record_damaged", "management_command_record_restored"
R, C = ManagementReason, ManagementAction


class Knowing(NotedBook):
    """Un carnet qui dit pour quelle position chaque commande a été notée."""

    def __init__(self) -> None:
        super().__init__([])
        self.silent = False  # la note de cette fermeture a manqué

    def aimed_at(self, account_ref: str, command_id: UUID) -> frozenset[int]:
        if self.silent:
            return frozenset()
        return frozenset(
            ticket for ref, ticket, noted, _at in self.calls if (ref, noted.command_id) == (account_ref, command_id)
        )


class Unreadable(Statuses):
    """Le journal des commandes ; ``failing`` : il ne répond plus."""

    failing = False

    def __call__(self, command_id: UUID) -> CommandReading | None:
        if self.failing:
            raise OSError("journal des commandes illisible")
        return super().__call__(command_id)


class Desk:
    """Un émetteur, sa base, son carnet et le journal des commandes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.store, self.book, self.outcomes = SomeDamaged(TicketStore()), Knowing(), Unreadable()
        self.issuer: ExitIssuer = issuer(
            monkeypatch, [], BrokenAudit(), book=self.book, read=self.outcomes, store=cast(Any, self.store)
        )

    def close(self, position: BrokerPosition, *, late: bool = False) -> ManagementCommand:
        return issue(self.issuer, self._asked(position), positions=(position,), now=LATER if late else AT)

    def refused(self, position: BrokerPosition) -> ExitRefusal:
        return refused_code(self.issuer, self._asked(position), positions=(position,), now=LATER)

    @staticmethod
    def _asked(position: BrokerPosition) -> Any:
        return request(R.HOLDING_RULE, C.CLOSE, position_ticket=position.ticket)

    def damage(self, position: BrokerPosition, status: CommandStatus | None) -> ManagementCommand:
        """Une fermeture signée pour cette position, dans cet état, puis abîmée en base."""
        command = self.close(position)
        if status is not None:
            self.outcomes.set(command, status)
        self.store.damaged.add(command.command_id)
        return command

    def signed(self) -> int:
        return len(self.store.sound.stored)


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch) -> Desk:
    return Desk(monkeypatch)


# --- les autres positions ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", MAY_STILL_ACT)
def test_the_other_positions_of_the_account_still_leave(desk: Desk, status: CommandStatus | None) -> None:
    """Le défaut d'origine : une ligne abîmée, et plus aucune fermeture du compte ne se signait."""
    desk.damage(held(), status)
    assert desk.close(held(ticket=OTHER), late=True).position_ticket == OTHER


def test_when_the_book_does_not_know_it_the_same_symbol_waits(desk: Desk) -> None:
    """Rien ne dit quelle position elle vise : elle est peut-être celle-ci. Attendre, plutôt que fermer deux fois."""
    desk.damage(held(), CommandStatus.UNKNOWN)
    desk.book.silent = True
    assert desk.refused(held(ticket=OTHER)) is ExitRefusal.PREVIOUS_UNSETTLED
    assert desk.signed() == 1


def test_when_the_book_does_not_know_it_another_symbol_leaves(desk: Desk) -> None:
    desk.damage(held(), CommandStatus.UNKNOWN)
    desk.book.silent = True
    assert desk.close(held(ticket=OTHER, symbol="EURUSD"), late=True).position_ticket == OTHER


# --- sa propre position -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("silent", [False, True], ids=["notee", "note-manquante"])
@pytest.mark.parametrize("status", MAY_STILL_ACT)
def test_its_own_position_never_gets_a_second_close(desk: Desk, status: CommandStatus | None, silent: bool) -> None:
    desk.damage(held(), status)
    desk.book.silent = silent
    assert desk.refused(held()) is ExitRefusal.PREVIOUS_UNSETTLED
    assert desk.signed() == 1


def test_when_its_state_cannot_be_read_either_the_close_is_refused_and_said(desk: Desk) -> None:
    """Une ligne abîmée ne dit pas sa position : l'alerte la laisse vide, et le refus reste un refus."""
    command = desk.damage(held(), CommandStatus.UNKNOWN)
    desk.outcomes.failing = True
    with capture_logs() as logs:
        assert desk.refused(held()) is ExitRefusal.PREVIOUS_UNSETTLED
    [line] = told(logs, "management_command_previous_unreadable")
    assert (line["command_id"], line["position_ticket"]) == (str(command.command_id), None)
    assert desk.signed() == 1


def test_the_book_is_believed_before_the_symbol_of_the_damaged_line(desk: Desk) -> None:
    """La colonne a pu changer avec le texte. Le carnet, lui, a noté cette position."""
    desk.damage(held(), CommandStatus.UNKNOWN)
    desk.store.other_symbol = "EURUSD"
    assert desk.refused(held()) is ExitRefusal.PREVIOUS_UNSETTLED


def test_a_position_whose_ticket_changed_is_still_its_own(desk: Desk) -> None:
    desk.damage(held(), CommandStatus.UNKNOWN)
    assert desk.refused(replace(held(ticket=777), identifier=POSITION)) is ExitRefusal.PREVIOUS_UNSETTLED


# --- une fermeture finie ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("ticket", [POSITION, OTHER], ids=["la-sienne", "une-autre"])
@pytest.mark.parametrize("silent", [False, True], ids=["notee", "note-manquante"])
@pytest.mark.parametrize("status", [CommandStatus.FILLED, CommandStatus.PARTIALLY_FILLED, *NOTHING_DONE])
def test_once_finished_it_holds_nothing(desk: Desk, status: CommandStatus, silent: bool, ticket: int) -> None:
    desk.damage(held(), status)
    desk.book.silent = silent
    assert desk.close(held(ticket=ticket), late=True).position_ticket == ticket


def test_the_failures_of_damaged_lines_do_not_lengthen_the_wait_of_another(desk: Desk) -> None:
    """Huit échecs abîmés, tous possibles pour cette position. Son seul échec à elle demande une seconde d'attente ; les
    neuf ensemble en demanderaient soixante."""
    for _ in range(8):
        desk.damage(held(), CommandStatus.REJECTED)
        desk.store.damaged.clear()  # le temps de signer la suivante
        desk.outcomes.seen = {key: replace(one, at=AT - timedelta(hours=1)) for key, one in desk.outcomes.seen.items()}
    desk.store.damaged = {one.command_id for one in desk.store.sound.stored}
    mine = desk.close(held(ticket=OTHER))
    desk.outcomes.set(mine, CommandStatus.REJECTED, at=LATER - timedelta(seconds=2))
    desk.book.silent = True
    assert desk.close(held(ticket=OTHER), late=True).position_ticket == OTHER


# --- ce qui s'écrit, et ce qui reste fermé ----------------------------------------------------------------------------


def told(logs: list[Any], event: str) -> list[Mapping[str, Any]]:
    return [line for line in logs if line["event"] == event]


def test_the_alert_names_each_damaged_line_once_and_ends_only_when_all_read_again(desk: Desk) -> None:
    both = [desk.close(held(ticket=ticket)) for ticket in (POSITION, OTHER)]
    desk.store.damaged = {one.command_id for one in both}
    others = iter(range(600, 700))

    def closing_two_more() -> list[Any]:
        with capture_logs() as logs:
            for _ in range(2):
                desk.close(held(ticket=next(others)), late=True)
        return logs

    logs = closing_two_more()
    assert {(line["command_id"], line["account_ref"], line["log_level"]) for line in told(logs, DAMAGED)} == {
        (str(one.command_id), A, "critical") for one in both
    }
    assert len(told(logs, DAMAGED)) == 2 and told(logs, RESTORED) == []
    desk.store.damaged = {both[0].command_id}  # l'une se relit, l'autre pas : l'alerte dure
    assert told(closing_two_more(), RESTORED) == []
    desk.store.damaged.clear()
    logs = closing_two_more()
    assert len(told(logs, RESTORED)) == 1 and told(logs, DAMAGED) == []


def test_a_line_damaged_again_after_the_end_is_told_again(desk: Desk) -> None:
    command = desk.damage(held(), CommandStatus.UNKNOWN)
    desk.close(held(ticket=600), late=True)
    desk.store.damaged.clear()
    desk.close(held(ticket=601), late=True)
    desk.store.damaged.add(command.command_id)
    with capture_logs() as logs:
        desk.close(held(ticket=602), late=True)
    assert len(told(logs, DAMAGED)) == 1


def test_the_damaged_lines_are_named_until_a_reading_returns_none(desk: Desk) -> None:
    assert desk.issuer.damaged == frozenset()
    command = desk.damage(held(), CommandStatus.UNKNOWN)
    desk.close(held(ticket=600), late=True)
    assert desk.issuer.damaged == {command.command_id}
    desk.store.damaged.clear()
    assert desk.issuer.damaged == {command.command_id}  # rien n'a été relu
    desk.close(held(ticket=601), late=True)
    assert desk.issuer.damaged == frozenset()


# --- le carnet --------------------------------------------------------------------------------------------------------


def noted_exit(identifier: int = POSITION) -> tuple[ExitBook, UUID]:
    book, command = ExitBook(MemoryExitDutyStore()), IssuedExit(command_id=uuid4(), expires_at=NOW)
    book.decide(A, POSITION, R.MISSING_STOP, now=NOW, identifier=identifier)
    book.issued(A, POSITION, command, now=NOW)
    return book, command.command_id


def test_the_book_still_knows_the_position_of_a_command_once_its_exit_is_over() -> None:
    book, command_id = noted_exit()
    assert book.aimed_at(A, command_id) == {POSITION}
    book.done(A, POSITION, gone=gone(POSITION), now=NOW)
    assert book.aimed_at(A, command_id) == {POSITION}


def test_the_book_gives_every_number_of_that_position() -> None:
    book, command_id = noted_exit()
    book.learn(A, [PositionNumbers(ticket=777, identifier=POSITION)])
    assert book.aimed_at(A, command_id) == {POSITION, 777}


def test_the_book_says_nothing_of_a_command_or_an_account_it_never_noted() -> None:
    book, command_id = noted_exit()
    assert book.aimed_at(A, uuid4()) == book.aimed_at("autre-compte", command_id) == frozenset()


# --- la base ----------------------------------------------------------------------------------------------------------


class Row:
    def __init__(self, command: ManagementCommand, **over: Any) -> None:
        payload, sha = payload_of(command)
        self.command_id, self.symbol, self.expires_at = command.command_id, command.symbol, command.expires_at
        self.payload, self.payload_sha256, self.ticket = payload, sha, command.position_ticket
        for name, value in over.items():
            setattr(self, name, value)


class Rows:
    """Une connexion qui rend ces lignes, telles que la requête les donne."""

    def __init__(self, *rows: Row) -> None:
        self._rows = list(rows)

    def execute(self, *_asked: Any) -> Rows:
        return self

    def all(self) -> list[Row]:
        return self._rows


@pytest.fixture
def signed(desk: Desk) -> Iterator[ManagementCommand]:
    yield desk.close(held())


BROKEN: Mapping[str, Any] = {
    "texte coupé": lambda text: {"payload": text[:40], "ticket": None},
    "texte changé": lambda text: {"payload": text.replace(str(POSITION), str(OTHER)), "ticket": OTHER},
    "empreinte changée": lambda _text: {"payload_sha256": "0" * 64},
    "contrat refusé": lambda _text: {"payload": "{}", "payload_sha256": hashlib.sha256(b"{}").hexdigest()},
    "numéro que la base ne lit pas": lambda _text: {"ticket": None},
}


@pytest.mark.parametrize("how", list(BROKEN))
def test_the_store_sets_a_line_it_cannot_trust_apart_and_returns_the_others(
    signed: ManagementCommand, how: str
) -> None:
    other = uuid4()
    broken = signed.model_copy(update={"command_id": other, "comment": order_comment(other)})

    def read(*rows: Row) -> tuple[ManagementCommand | DamagedClose, ...]:
        return ContractStore(cast(Any, None)).position_closes(A, POSITION, connection=cast(Any, Rows(*rows)))

    assert read(Row(broken)) == (broken,)  # intacte, elle se lit : seul ce qui l'abîme la met à part
    assert read(Row(broken, **BROKEN[how](payload_of(broken)[0])), Row(signed)) == (
        DamagedClose(command_id=broken.command_id, account_ref=A, symbol=broken.symbol, expires_at=broken.expires_at),
        signed,
    )
