"""Carnet des sorties décidées (1.7.3, partie sorties, lot S1 ; option U).

Une seule sortie due par compte et position. Une seconde raison s'ajoute à la sortie ouverte, sans nouvelle sortie ni
nouvelle commande. Chaque changement s'écrit au journal (port ``ExitDutyStore``, ajout seul) avant de changer l'état en
mémoire. Un carnet relu depuis le journal est donc identique à celui qui l'a écrit. Seule une lecture où la position
n'est plus là termine une sortie.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.factories import NOW
from traderia.control.absence import GoneProof, PositionsSnapshot
from traderia.control.exit_book import (
    CommandIssued,
    ExitBook,
    ExitBookError,
    ExitDone,
    ExitEvent,
    ExitOpened,
    ExitStoreError,
    MemoryExitDutyStore,
    ReasonAdded,
)
from traderia.control.exits import IssuedExit, exits_due
from traderia.core.contracts.enums import ManagementReason

pytestmark = pytest.mark.unit

A, B = "xm-demo-a", "xm-demo-b"
R = ManagementReason


def command(seconds: int = 30) -> IssuedExit:
    return IssuedExit(command_id=uuid4(), expires_at=NOW + timedelta(seconds=seconds))


def gone(ticket: int = 7, *, at: timedelta = timedelta(seconds=2)) -> GoneProof:
    """Preuve d'absence en deux lectures, la seconde à ``NOW + at``, la première 10 s plus tôt."""
    second = NOW + at
    return GoneProof(
        position_ticket=ticket,
        first=PositionsSnapshot(
            account_ref=A, reading_id=uuid4(), at=second - timedelta(seconds=10), monotonic=0.0, tickets=frozenset()
        ),
        second=PositionsSnapshot(account_ref=A, reading_id=uuid4(), at=second, monotonic=10.0, tickets=frozenset()),
    )


def book() -> tuple[ExitBook, MemoryExitDutyStore]:
    store = MemoryExitDutyStore()
    return ExitBook(store), store


# --- une sortie par position ----------------------------------------------------------------------------------------


def test_a_decided_exit_is_open_and_written_before_anything_else() -> None:
    exits, store = book()
    duty = exits.decide(A, 7, R.MISSING_STOP, now=NOW)
    assert (duty.account_ref, duty.position_ticket, duty.reason, duty.commands) == (A, 7, R.MISSING_STOP, ())
    assert exits.open_duties(A) == (duty,)
    assert store.events() == (ExitOpened(account_ref=A, position_ticket=7, reason=R.MISSING_STOP, at=NOW),)


def test_a_second_reason_joins_the_open_exit_and_issues_nothing() -> None:
    """Option U : une raison de plus ne fait ni une seconde sortie ni une seconde commande."""
    exits, store = book()
    exits.decide(A, 7, R.MISSING_STOP, now=NOW)
    exits.issued(A, 7, command(), now=NOW)
    duty = exits.decide(A, 7, R.HOLDING_RULE, now=NOW + timedelta(seconds=1))
    assert len(exits.open_duties(A)) == 1 and len(duty.commands) == 1
    assert duty.reason is R.MISSING_STOP  # la première raison reste celle de la sortie
    assert exits.reasons(A, 7) == (R.MISSING_STOP, R.HOLDING_RULE)
    assert isinstance(store.events()[-1], ReasonAdded)


def test_the_same_reason_twice_writes_nothing() -> None:
    exits, store = book()
    exits.decide(A, 7, R.MISSING_STOP, now=NOW)
    before = store.events()
    exits.decide(A, 7, R.MISSING_STOP, now=NOW + timedelta(seconds=1))
    assert store.events() == before


def test_the_same_ticket_on_two_accounts_makes_two_exits() -> None:
    exits, _ = book()
    exits.decide(A, 7, R.KILL_SWITCH, now=NOW)
    exits.decide(B, 7, R.KILL_SWITCH, now=NOW)
    assert [d.account_ref for d in exits.open_duties(A)] == [A]
    assert [d.account_ref for d in exits.open_duties(B)] == [B]
    assert {d.account_ref for d in exits.open_duties()} == {A, B}


def test_an_exit_decided_by_an_intent_is_refused_and_writes_nothing() -> None:
    """Comme ``ExitDuty`` : pas de suivi d'une sortie d'intention avant l'ADR 0039."""
    exits, store = book()
    with pytest.raises(ValueError, match="ADR 0039"):
        exits.decide(A, 7, R.INTENT, now=NOW)
    exits.decide(A, 8, R.MISSING_STOP, now=NOW)
    with pytest.raises(ValueError, match="ADR 0039"):
        exits.decide(A, 8, R.INTENT, now=NOW)
    assert len(store.events()) == 1 and exits.reasons(A, 8) == (R.MISSING_STOP,)


# --- commandes et fin -----------------------------------------------------------------------------------------------


def test_issued_commands_are_kept_in_order() -> None:
    exits, _ = book()
    exits.decide(A, 7, R.RISK_ENGINE, now=NOW)
    first, second = command(30), command(60)
    exits.issued(A, 7, first, now=NOW)
    duty = exits.issued(A, 7, second, now=NOW + timedelta(seconds=40))
    assert duty.commands == (first, second)


def test_a_command_for_an_exit_never_decided_is_refused() -> None:
    exits, store = book()
    with pytest.raises(ExitBookError):
        exits.issued(A, 7, command(), now=NOW)
    assert store.events() == ()


def test_only_a_proof_of_the_absence_of_this_position_ends_the_exit() -> None:
    exits, store = book()
    exits.decide(A, 7, R.MISSING_STOP, now=NOW)
    with pytest.raises(ExitBookError):
        exits.done(A, 7, gone=gone(8), now=NOW + timedelta(seconds=3))
    assert len(exits.open_duties(A)) == 1
    proof = gone(7)
    exits.done(A, 7, gone=proof, now=NOW + timedelta(seconds=3))
    assert exits.open_duties(A) == ()
    assert store.events()[-1] == ExitDone(
        account_ref=A,
        position_ticket=7,
        positions_read_at=NOW + timedelta(seconds=2),
        first_reading_id=proof.first_reading_id,
        second_reading_id=proof.second_reading_id,
        at=NOW + timedelta(seconds=3),
    )


def test_an_exit_ends_at_the_instant_of_the_reading_not_of_the_writing() -> None:
    """La fin d'une sortie se date à l'horloge de la lecture, celle que ``exits_due`` compare au début d'une passe."""
    exits, _ = book()
    exits.decide(A, 7, R.MISSING_STOP, now=NOW)
    exits.done(A, 7, gone=gone(at=timedelta(seconds=2)), now=NOW + timedelta(seconds=9))
    [held] = exits.held()
    assert held.done_at == NOW + timedelta(seconds=2)
    assert exits_due(exits.held(), A, as_of=NOW + timedelta(seconds=2), read_at=NOW).position_tickets == (7,)
    assert exits_due(exits.held(), A, as_of=NOW + timedelta(seconds=3), read_at=NOW).position_tickets == ()


def test_ending_an_exit_never_decided_or_already_ended_is_refused() -> None:
    exits, _ = book()
    with pytest.raises(ExitBookError):
        exits.done(A, 7, gone=gone(), now=NOW)
    exits.decide(A, 7, R.MISSING_STOP, now=NOW)
    exits.done(A, 7, gone=gone(), now=NOW)
    with pytest.raises(ExitBookError):
        exits.done(A, 7, gone=gone(), now=NOW)


def test_a_new_decision_after_the_end_opens_a_new_exit() -> None:
    """Une sortie protectrice n'est jamais refusée : la lecture suivante la terminera si la position est partie."""
    exits, _ = book()
    exits.decide(A, 7, R.MISSING_STOP, now=NOW)
    exits.done(A, 7, gone=gone(), now=NOW)
    duty = exits.decide(A, 7, R.HOLDING_RULE, now=NOW + timedelta(seconds=5))
    assert duty.reason is R.HOLDING_RULE and duty.commands == ()
    assert [h.done_at is None for h in exits.held()] == [False, True]


def test_held_exits_name_the_open_and_the_ended_ones() -> None:
    exits, _ = book()
    exits.decide(A, 7, R.MISSING_STOP, now=NOW)
    exits.decide(A, 8, R.MISSING_STOP, now=NOW)
    exits.done(A, 7, gone=gone(7), now=NOW)
    assert {(h.duty.position_ticket, h.done_at) for h in exits.held()} == {(7, NOW + timedelta(seconds=2)), (8, None)}


# --- le journal d'abord ---------------------------------------------------------------------------------------------


class Broken(MemoryExitDutyStore):
    def append(self, event: ExitEvent) -> int:
        raise ExitStoreError("journal indisponible")


def test_a_change_that_cannot_be_written_does_not_happen() -> None:
    exits = ExitBook(Broken())
    with pytest.raises(ExitStoreError):
        exits.decide(A, 7, R.MISSING_STOP, now=NOW)
    assert exits.open_duties() == () and exits.held() == ()


def test_a_command_that_cannot_be_written_is_not_counted() -> None:
    store = MemoryExitDutyStore()
    exits = ExitBook(store)
    exits.decide(A, 7, R.MISSING_STOP, now=NOW)
    exits._store = Broken()  # panne du journal après l'ouverture
    with pytest.raises(ExitStoreError):
        exits.issued(A, 7, command(), now=NOW)
    with pytest.raises(ExitStoreError):
        exits.done(A, 7, gone=gone(), now=NOW)
    [duty] = exits.open_duties(A)
    assert duty.commands == ()


# --- relecture du journal -------------------------------------------------------------------------------------------


def test_a_book_read_back_from_its_journal_is_the_same() -> None:
    exits, store = book()
    exits.decide(A, 7, R.MISSING_STOP, now=NOW)
    exits.decide(A, 7, R.HOLDING_RULE, now=NOW)
    exits.issued(A, 7, command(), now=NOW)
    exits.decide(B, 9, R.KILL_SWITCH, now=NOW)
    exits.done(B, 9, gone=gone(9), now=NOW)
    again = ExitBook.load(store)
    assert again.open_duties() == exits.open_duties()
    assert again.held() == exits.held()
    assert again.reasons(A, 7) == exits.reasons(A, 7)


@pytest.mark.parametrize(
    "events",
    [
        pytest.param(
            (ReasonAdded(account_ref=A, position_ticket=7, reason=R.HOLDING_RULE, at=NOW),), id="raison-sans-sortie"
        ),
        pytest.param(
            (CommandIssued(account_ref=A, position_ticket=7, command_id=uuid4(), expires_at=NOW, at=NOW),),
            id="commande-sans-sortie",
        ),
        pytest.param(
            (
                ExitDone(
                    account_ref=A,
                    position_ticket=7,
                    positions_read_at=NOW,
                    first_reading_id=uuid4(),
                    second_reading_id=uuid4(),
                    at=NOW,
                ),
            ),
            id="fin-sans-sortie",
        ),
    ],
)
def test_a_journal_that_breaks_the_rules_is_not_read(events: tuple[ExitEvent, ...]) -> None:
    """Un journal incohérent ne se devine pas : le carnet n'est pas construit, et ``exits_due`` restera absent."""
    store = MemoryExitDutyStore()
    for event in events:
        store.append(event)
    with pytest.raises(ExitBookError):
        ExitBook.load(store)


def test_an_exit_written_twice_for_an_open_position_merges_on_reading() -> None:
    """Une sortie écrite avant la relecture du journal (S2) rejoint la sortie ouverte de la même position : une seule
    sortie, raisons réunies ; une raison en double ne change rien."""
    store = MemoryExitDutyStore()
    store.append(ExitOpened(account_ref=A, position_ticket=7, reason=R.MISSING_STOP, at=NOW))
    store.append(ExitOpened(account_ref=A, position_ticket=7, reason=R.HOLDING_RULE, at=NOW))
    store.append(ExitOpened(account_ref=A, position_ticket=7, reason=R.MISSING_STOP, at=NOW))
    store.append(ReasonAdded(account_ref=A, position_ticket=7, reason=R.HOLDING_RULE, at=NOW))
    exits = ExitBook.load(store)
    [duty] = exits.open_duties(A)
    assert duty.reason is R.MISSING_STOP
    assert exits.reasons(A, 7) == (R.MISSING_STOP, R.HOLDING_RULE)


_STEPS = st.lists(
    st.tuples(
        st.sampled_from(["decide", "issued", "done"]),
        st.sampled_from([A, B]),
        st.integers(min_value=1, max_value=3),
        st.sampled_from([R.MISSING_STOP, R.HOLDING_RULE, R.KILL_SWITCH, R.RISK_ENGINE]),
    ),
    max_size=30,
)


@settings(max_examples=150, deadline=None)
@given(steps=_STEPS)
def test_any_history_reads_back_identical_and_keeps_one_open_exit_per_position(
    steps: list[tuple[str, str, int, ManagementReason]],
) -> None:
    exits, store = book()
    for i, (kind, account, ticket, reason) in enumerate(steps):
        now = NOW + timedelta(seconds=i)
        try:
            if kind == "decide":
                exits.decide(account, ticket, reason, now=now)
            elif kind == "issued":
                exits.issued(account, ticket, command(), now=now)
            else:
                exits.done(account, ticket, gone=gone(ticket, at=timedelta(seconds=i)), now=now)
        except ExitBookError:
            pass  # commande ou fin d'une sortie absente : refusée sans rien écrire
    keys = [(d.account_ref, d.position_ticket) for d in exits.open_duties()]
    assert len(keys) == len(set(keys))
    again = ExitBook.load(store)
    assert (again.open_duties(), again.held()) == (exits.open_duties(), exits.held())
