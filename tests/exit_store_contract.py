"""Contrat commun du port ``ExitDutyStore`` (1.7.3, partie sorties, lot S1).

Toute implémentation le passe : le double en mémoire maintenant, PostgreSQL au lot S4 (après D11 et un accord distinct
du propriétaire). Une classe de test en hérite et fournit ``make_store``.

Le journal des sorties est en ajout seul : ce qui est écrit se relit dans l'ordre d'écriture, à l'identique, et rien ne
s'efface ni ne se réécrit.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest

from tests.factories import NOW
from traderia.control.exit_book import (
    CommandIssued,
    ExitDone,
    ExitDutyStore,
    ExitEvent,
    ExitOpened,
    ExitStoreError,
    ReasonAdded,
)
from traderia.core.contracts.enums import ManagementReason

A = "xm-demo-a"


def opened(ticket: int = 7, *, at: timedelta = timedelta(0)) -> ExitOpened:
    return ExitOpened(account_ref=A, position_ticket=ticket, reason=ManagementReason.MISSING_STOP, at=NOW + at)


def journal() -> tuple[ExitEvent, ...]:
    return (
        opened(),
        ReasonAdded(account_ref=A, position_ticket=7, reason=ManagementReason.HOLDING_RULE, at=NOW),
        CommandIssued(
            account_ref=A, position_ticket=7, command_id=uuid4(), expires_at=NOW + timedelta(seconds=30), at=NOW
        ),
        ExitDone(
            account_ref=A,
            position_ticket=7,
            positions_read_at=NOW + timedelta(seconds=2),
            first_reading_id=uuid4(),
            second_reading_id=uuid4(),
            at=NOW,
        ),
    )


class ExitStoreContract:
    """Cas communs ; ``make_store`` rend un journal vide et neuf à chaque appel."""

    def make_store(self) -> ExitDutyStore:
        raise NotImplementedError

    def test_a_new_store_is_empty(self) -> None:
        assert self.make_store().events() == ()

    def test_events_come_back_in_writing_order_and_unchanged(self) -> None:
        store, written = self.make_store(), journal()
        for event in written:
            store.append(event)
        assert store.events() == written

    def test_reading_twice_gives_the_same_events_and_reading_changes_nothing(self) -> None:
        store = self.make_store()
        store.append(opened())
        first = store.events()
        assert store.events() == first
        store.append(opened(8))
        assert store.events()[:1] == first

    def test_what_is_read_cannot_change_the_store(self) -> None:
        store = self.make_store()
        store.append(opened())
        read = store.events()
        assert isinstance(read, tuple)
        with pytest.raises((AttributeError, TypeError)):
            read[0].position_ticket = 9  # type: ignore[misc]
        assert store.events()[0].position_ticket == 7

    # --- numéros de séquence (rattrapage de la relecture, S2) ---

    def test_each_append_gets_the_next_number_from_one(self) -> None:
        store = self.make_store()
        assert [store.append(event) for event in journal()] == [1, 2, 3, 4]

    def test_reading_after_a_number_gives_exactly_what_follows_in_order(self) -> None:
        store, written = self.make_store(), journal()
        numbers = [store.append(event) for event in written]
        assert store.read_after(0) == tuple(zip(numbers, written, strict=True))
        assert store.read_after(2) == tuple(zip(numbers[2:], written[2:], strict=True))
        assert store.read_after(numbers[-1]) == ()
        assert store.read_after(0) == store.read_after(0)

    # --- identifiant d'événement : écriture idempotente (S4/S5, plan v1.2 C2-C4) ---

    def test_writing_the_same_event_again_gives_its_number_and_no_second_event(self) -> None:
        store, written = self.make_store(), journal()
        numbers = [store.append(event) for event in written]
        assert store.append(written[1]) == numbers[1]
        assert store.append(written[-1]) == numbers[-1]
        assert store.events() == written
        assert store.read_after(0) == tuple(zip(numbers, written, strict=True))

    def test_the_same_event_id_with_another_content_is_refused(self) -> None:
        store, first = self.make_store(), opened()
        store.append(first)
        other = ReasonAdded(
            account_ref=A, position_ticket=7, reason=ManagementReason.HOLDING_RULE, at=NOW, event_id=first.event_id
        )
        with pytest.raises(ExitStoreError):
            store.append(other)
        assert store.events() == (first,)

    def test_an_event_reads_back_with_its_id_and_its_account(self) -> None:
        store, written = self.make_store(), journal()
        for event in written:
            store.append(event)
        read = store.events()
        assert [e.event_id for e in read] == [e.event_id for e in written]
        assert len({e.event_id for e in read}) == len(written)
        assert [e.account_ref for e in read] == [A] * len(written)
