"""Reconstruction du carnet des sorties au démarrage (1.7.3, partie sorties, lot S2).

Trois phases par compte :

- ``REBUILDING`` : le journal n'est pas encore relu, ou il est illisible. ``exits_due`` rend ``None``, jamais
  « vide » ; aucune entrée n'est jugée ;
- ``EXITS_ONLY`` : le carnet est relu, les sorties se suivent ; la première lecture complète des positions du compte
  n'est pas encore faite. ``exits_due`` rend encore ``None`` ;
- ``OPEN`` : cette lecture a ouvert le compte. ``exits_due`` lit le carnet. Une sortie dont la position est partie ne
  se termine que sur deux lectures distinctes à 10 s au moins (``traderia.control.absence``).

Un arrêt peut survenir entre deux écritures du journal : tout préfixe d'un journal se relit, et aucune sortie dont la
position est encore là n'est perdue.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from structlog.testing import capture_logs

from tests.factories import NOW
from traderia.control.absence import GoneProof, PositionsSnapshot
from traderia.control.exit_book import (
    ExitBook,
    ExitDone,
    ExitEvent,
    ExitOpened,
    ExitStoreError,
    MemoryExitDutyStore,
    ReasonAdded,
)
from traderia.control.exits import IssuedExit
from traderia.control_service.exit_recovery import ExitRecovery, RecoveryPhase
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

A, B = "xm-demo-a", "xm-demo-b"
P = RecoveryPhase
R = ManagementReason


def reading(*present: int, seconds: float = 1) -> PositionsSnapshot:
    """Une lecture distincte à chaque appel ; ses deux horloges avancent ensemble."""
    return PositionsSnapshot(
        account_ref=A,
        reading_id=uuid4(),
        at=NOW + timedelta(seconds=seconds),
        monotonic=seconds,
        tickets=frozenset(present),
    )


def proof(ticket: int, at: datetime) -> GoneProof:
    """Preuve d'absence dont la seconde lecture est à ``at``."""
    return GoneProof(
        position_ticket=ticket,
        first=PositionsSnapshot(
            account_ref=A, reading_id=uuid4(), at=at - timedelta(seconds=10), monotonic=0.0, tickets=frozenset()
        ),
        second=PositionsSnapshot(account_ref=A, reading_id=uuid4(), at=at, monotonic=10.0, tickets=frozenset()),
    )


def journal(*events: ExitEvent) -> MemoryExitDutyStore:
    store = MemoryExitDutyStore()
    for event in events:
        store.append(event)
    return store


def opened(ticket: int, account: str = A) -> ExitOpened:
    return ExitOpened(account_ref=account, position_ticket=ticket, reason=R.MISSING_STOP, at=NOW)


def recovery(store: MemoryExitDutyStore, *accounts: str) -> tuple[ExitRecovery, FixedClock]:
    clock = FixedClock(NOW + timedelta(seconds=2))
    return ExitRecovery(store, clock, accounts=frozenset(accounts or (A, B))), clock


# --- phases ---------------------------------------------------------------------------------------------------------


def test_before_the_journal_is_read_nothing_is_due_or_free() -> None:
    """Une valeur inconnue n'est jamais zéro : avant la relecture, aucune réponse, même sur un journal vide."""
    rec, _ = recovery(journal())
    assert rec.phase(A) is P.REBUILDING and rec.book is None
    assert rec.exits_due(A, as_of=NOW) is None


def test_a_read_journal_still_answers_nothing_until_the_positions_are_read() -> None:
    rec, _ = recovery(journal())
    assert rec.rebuild() is True
    assert rec.phase(A) is P.EXITS_ONLY and rec.book is not None
    assert rec.exits_due(A, as_of=NOW) is None


def test_the_first_complete_reading_of_the_account_opens_it_and_only_it() -> None:
    rec, clock = recovery(journal())
    rec.rebuild()
    assert rec.positions_read(A, reading()) is True
    assert (rec.phase(A), rec.phase(B)) == (P.OPEN, P.EXITS_ONLY)
    due = rec.exits_due(A, as_of=NOW)
    assert due is not None and due.position_tickets == () and (due.as_of, due.read_at) == (NOW, clock.now())
    assert rec.exits_due(B, as_of=NOW) is None


def test_an_account_not_expected_has_no_answer() -> None:
    rec, _ = recovery(journal(), A)
    rec.rebuild()
    assert rec.positions_read(B, reading()) is False
    assert rec.exits_due(B, as_of=NOW) is None


def test_positions_read_before_the_journal_change_nothing() -> None:
    rec, _ = recovery(journal(opened(7)))
    assert rec.positions_read(A, reading()) is False
    assert rec.phase(A) is P.REBUILDING
    rec.rebuild()
    assert rec.book is not None and len(rec.book.open_duties(A)) == 1


# --- sorties reprises -----------------------------------------------------------------------------------------------


def test_an_exit_whose_position_is_gone_ends_with_two_readings_ten_seconds_apart() -> None:
    store = journal(opened(7), opened(8), opened(9, B))
    rec, _ = recovery(store)
    rec.rebuild()
    first, second = reading(8, seconds=1.5), reading(8, seconds=11.5)
    rec.positions_read(A, first)
    assert rec.book is not None
    assert [d.position_ticket for d in rec.book.open_duties(A)] == [7, 8]  # une lecture ne prouve rien
    rec.positions_read(A, second)
    assert [d.position_ticket for d in rec.book.open_duties(A)] == [8]
    assert [d.position_ticket for d in rec.book.open_duties(B)] == [9]  # B pas encore lu
    assert store.events()[-1] == ExitDone(
        account_ref=A,
        position_ticket=7,
        positions_read_at=NOW + timedelta(seconds=11.5),
        first_reading_id=first.reading_id,
        second_reading_id=second.reading_id,
        at=NOW + timedelta(seconds=2),
    )


def test_an_exit_whose_position_is_still_there_stays_due_and_blocks_entries() -> None:
    rec, _ = recovery(journal(opened(7)))
    rec.rebuild()
    rec.positions_read(A, reading(7))
    due = rec.exits_due(A, as_of=NOW + timedelta(seconds=2))
    assert due is not None and due.position_tickets == (7,)


def test_an_exit_decided_while_the_positions_are_not_read_is_kept() -> None:
    """En ``EXITS_ONLY``, les sorties se décident et s'écrivent ; seules les entrées attendent."""
    rec, clock = recovery(journal())
    rec.rebuild()
    assert rec.book is not None
    rec.book.decide(A, 7, R.KILL_SWITCH, now=clock.now())
    rec.book.issued(A, 7, IssuedExit(command_id=uuid4(), expires_at=clock.now()), now=clock.now())
    rec.positions_read(A, reading(7, seconds=3))
    due = rec.exits_due(A, as_of=NOW + timedelta(seconds=3))
    assert due is not None and due.position_tickets == (7,)


# --- journal illisible ou en panne ----------------------------------------------------------------------------------


def test_an_unreadable_journal_keeps_every_account_closed_to_entries_and_alerts() -> None:
    bad = journal(ReasonAdded(account_ref=A, position_ticket=7, reason=R.HOLDING_RULE, at=NOW))
    rec, _ = recovery(bad)
    with capture_logs() as logs:
        assert rec.rebuild() is False
    assert rec.phase(A) is P.REBUILDING and rec.book is None
    assert rec.exits_due(A, as_of=NOW) is None and rec.exits_due(B, as_of=NOW) is None
    assert [e["log_level"] for e in logs if e["event"] == "exit_journal_unreadable"] == ["critical"]


class FailingOnDone(MemoryExitDutyStore):
    def __init__(self) -> None:
        super().__init__()
        self.fail = False

    def append(self, event: ExitEvent) -> int:
        if self.fail and isinstance(event, ExitDone):
            raise ExitStoreError("journal indisponible")
        return super().append(event)


def test_a_reading_whose_endings_cannot_be_written_keeps_the_exits_due() -> None:
    """La première lecture ouvre le compte sans rien terminer ; la fin qui ne s'écrit pas laisse les sorties dues, et
    la lecture suivante les termine sans recommencer l'attente."""
    store = FailingOnDone()
    store.append(opened(7))
    store.append(opened(8))
    rec, _ = recovery(store)
    rec.rebuild()
    assert rec.positions_read(A, reading()) is True
    store.fail = True
    with pytest.raises(ExitStoreError):
        rec.positions_read(A, reading(seconds=11))
    due = rec.exits_due(A, as_of=NOW)
    assert due is not None and due.position_tickets == (7, 8)
    store.fail = False
    assert rec.positions_read(A, reading(seconds=11.5)) is True
    assert rec.phase(A) is P.OPEN and rec.book is not None and rec.book.open_duties(A) == ()


# --- arrêt entre deux écritures -------------------------------------------------------------------------------------

_HISTORY = st.lists(
    st.tuples(st.sampled_from(["decide", "issued", "done"]), st.integers(min_value=1, max_value=3)), max_size=20
)


@settings(max_examples=100, deadline=None)
@given(history=_HISTORY, cut=st.integers(min_value=0, max_value=40), present=st.frozensets(st.integers(1, 3)))
def test_any_prefix_of_a_journal_rebuilds_and_keeps_every_exit_whose_position_is_there(
    history: list[tuple[str, int]], cut: int, present: frozenset[int]
) -> None:
    """Arrêt après n'importe quelle écriture : le journal coupé se relit. Chaque sortie ouverte dans ce journal reste
    due après la première lecture ; après une seconde, à 10 s, seules restent celles dont la position est là."""
    store = MemoryExitDutyStore()
    book = ExitBook(store)
    for i, (kind, ticket) in enumerate(history):
        now = NOW + timedelta(milliseconds=i)
        try:
            if kind == "decide":
                book.decide(A, ticket, R.MISSING_STOP, now=now)
            elif kind == "issued":
                book.issued(A, ticket, IssuedExit(command_id=uuid4(), expires_at=now), now=now)
            else:
                book.done(A, ticket, gone=proof(ticket, now), now=now)
        except ValueError:
            pass
    cut_store = journal(*store.events()[:cut])
    still_open = {d.position_ticket for d in ExitBook.load(cut_store).open_duties(A)}
    rec, _ = recovery(cut_store)
    assert rec.rebuild() is True
    assert rec.positions_read(A, reading(*present, seconds=1)) is True
    due = rec.exits_due(A, as_of=NOW + timedelta(seconds=2))
    assert due is not None and set(due.position_tickets) == still_open  # une lecture ne termine rien
    assert rec.positions_read(A, reading(*present, seconds=11)) is True
    # après la seconde lecture : les sorties dont l'absence est prouvée ne sont plus dues
    due = rec.exits_due(A, as_of=NOW + timedelta(seconds=12))
    assert due is not None and set(due.position_tickets) == still_open & present
