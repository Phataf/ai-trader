"""Ce qui s'ignore à la relecture du carnet des sorties, et rien de plus.

``test_control_exit_book_late_lines`` montre que les fermetures dues partent. Ici, les bords de la règle : une ligne
tardive ne change jamais ce qui est dû, et tout autre défaut refuse encore le carnet entier.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import cast
from uuid import uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import Engine
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.unit.test_control_exit_book_late_lines import DUE, ELSEWHERE, FINISHED, HERE, R, done, due, opened, reread
from tests.unit.test_control_exit_book_two_versions import Base, row
from traderia.control.exit_book import (
    CommandIssued,
    ExitBook,
    ExitBookError,
    ExitEvent,
    ExitStoreError,
    MemoryExitDutyStore,
    ReasonAdded,
)
from traderia.control.exit_store_pg import PgExitDutyStore
from traderia.control.exits import IssuedExit
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

IGNORED = "exit_journal_line_ignored"


def at(seconds: float) -> datetime:
    return NOW + timedelta(seconds=seconds)


def note(ticket: int, *, seconds: float = 60, identifier: int | None = None) -> CommandIssued:
    when = at(seconds)
    return CommandIssued(
        account_ref=HERE,
        position_ticket=ticket,
        command_id=uuid4(),
        expires_at=when,
        at=when,
        position_identifier=identifier,
    )


def reason(ticket: int, why: R = R.HOLDING_RULE) -> ReasonAdded:
    return ReasonAdded(account_ref=HERE, position_ticket=ticket, reason=why, at=at(60))


# --- ce qui se dit ---------------------------------------------------------------------------------------------------


def test_the_alert_names_the_line_its_kind_and_why() -> None:
    late = note(FINISHED)
    with capture_logs() as logs:
        assert reread(opened(FINISHED), done(FINISHED, read_at=at(10)), late).rebuild()
    [told] = [log for log in logs if log["event"] == IGNORED]
    assert told == {
        "event": IGNORED,
        "log_level": "critical",
        "account_ref": HERE,
        "position_ticket": FINISHED,
        "line": 3,
        "kind": "CommandIssued",
        "why": "sortie déjà finie",
    }


def test_every_ignored_line_is_told_and_a_sound_book_tells_none() -> None:
    sound = opened(FINISHED), note(FINISHED, seconds=1), done(FINISHED, read_at=at(10)), opened(FINISHED, at=at(20))
    for late, lines in (((), []), ((done(FINISHED, read_at=at(15)), done(FINISHED, read_at=at(16))), [5, 6])):
        with capture_logs() as logs:
            assert reread(*sound, *late).rebuild()
        assert [log["line"] for log in logs if log["event"] == IGNORED] == lines


def test_a_book_refused_for_another_cause_does_not_repeat_the_line_at_every_try() -> None:
    late, broken = note(FINISHED), reason(99)
    recovery = reread(opened(FINISHED), done(FINISHED, read_at=at(10)), late, broken)
    with capture_logs() as logs:
        assert not recovery.rebuild() and not recovery.rebuild()
    assert [log["event"] for log in logs] == ["exit_journal_unreadable"] * 2


# --- une fin trop ancienne -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("read_at", "still_due"),
    [
        pytest.param(29.0, True, id="avant-la-reouverture"),
        pytest.param(30.0, True, id="au-meme-instant"),  # une vraie fin demande deux lectures après l'ouverture
        pytest.param(31.0, False, id="apres"),
    ],
)
def test_only_an_end_no_newer_than_the_reopening_is_set_aside(read_at: float, still_due: bool) -> None:
    recovery = reread(
        opened(FINISHED),
        done(FINISHED, read_at=at(10)),
        opened(FINISHED, at=at(30)),
        done(FINISHED, read_at=at(read_at)),
    )
    assert recovery.rebuild()
    assert due(recovery) == ({FINISHED} if still_due else set())


def test_an_exit_set_aside_as_due_ends_on_a_newer_proof() -> None:
    events: tuple[ExitEvent, ...] = (
        opened(FINISHED),
        done(FINISHED, read_at=at(10)),
        opened(FINISHED, at=at(30)),
        done(FINISHED, read_at=at(20)),
        done(FINISHED, read_at=at(45)),
    )
    recovery = reread(*events)
    assert recovery.rebuild() and due(recovery) == set()


def test_a_first_exit_ends_as_before_even_if_the_clock_stepped_back() -> None:
    """La règle ne vise qu'une sortie **rouverte** : sans fin plus ancienne au journal, rien ne change."""
    recovery = reread(opened(FINISHED, at=at(30)), done(FINISHED, read_at=at(20)))
    with capture_logs() as logs:
        assert recovery.rebuild()
    assert due(recovery) == set() and IGNORED not in {log["event"] for log in logs}


# --- ce qui reste refusé ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "broken",
    [
        pytest.param(reason(FINISHED, R.INTENT), id="raison-interdite"),
        pytest.param(note(99), id="position-jamais-vue"),
        pytest.param(note(FINISHED, identifier=501), id="autre-identifiant"),
        pytest.param(note(99, identifier=98), id="deux-numeros-inconnus"),
    ],
)
def test_a_line_that_is_not_simply_late_refuses_the_book(broken: CommandIssued | ReasonAdded) -> None:
    known = opened(FINISHED), note(FINISHED, seconds=1, identifier=500), done(FINISHED, read_at=at(10))
    assert not reread(*known, broken).rebuild()


def test_a_late_line_is_known_by_the_identifier_too() -> None:
    known = opened(FINISHED), note(FINISHED, seconds=1, identifier=500), done(FINISHED, read_at=at(10))
    recovery = reread(*known, note(500), note(77, identifier=500))
    assert recovery.rebuild() and due(recovery) == set()


def test_a_live_book_still_refuses_what_it_would_ignore_on_reading() -> None:
    """La tolérance ne vaut qu'à la relecture : un programme n'écrit jamais lui-même une ligne sur une sortie finie."""
    store = MemoryExitDutyStore()
    for event in (opened(FINISHED), done(FINISHED, read_at=at(10))):
        store.append(event)
    book = ExitBook.load(store)
    with pytest.raises(ExitBookError):
        book.issued(HERE, FINISHED, IssuedExit(command_id=uuid4(), expires_at=at(60)), now=at(30))
    assert len(store.events()) == 2


def test_a_book_without_named_accounts_judges_every_line() -> None:
    store = MemoryExitDutyStore()
    store.append(ReasonAdded(account_ref=ELSEWHERE, position_ticket=FINISHED, reason=R.HOLDING_RULE, at=NOW))
    with pytest.raises(ExitBookError):
        ExitBook.load(store)


def test_an_exit_finished_on_another_account_excuses_no_line_here() -> None:
    """Deux comptes jugés ensemble, le même ticket : la fin de l'un ne range pas la ligne de l'autre."""
    store = MemoryExitDutyStore()
    never_opened = ReasonAdded(account_ref=ELSEWHERE, position_ticket=FINISHED, reason=R.HOLDING_RULE, at=at(60))
    for event in (opened(FINISHED), done(FINISHED, read_at=at(10)), never_opened):
        store.append(event)
    with pytest.raises(ExitBookError):
        ExitBook.load(store)


def test_a_number_missing_among_the_lines_of_another_account_refuses_the_book(monkeypatch: pytest.MonkeyPatch) -> None:
    """La ligne qui manque était peut-être de ce compte : les numéros se vérifient tous comptes ensemble."""
    store = MemoryExitDutyStore()
    for event in (opened(DUE), opened(5, account=ELSEWHERE), opened(6, account=ELSEWHERE)):
        store.append(event)
    whole = store.read_after
    monkeypatch.setattr(store, "read_after", lambda after: tuple(line for line in whole(after) if line[0] != 2))
    recovery = ExitRecovery(store, FixedClock(NOW), accounts=frozenset({HERE}))
    assert not recovery.rebuild() and due(recovery) is None


def test_the_whole_journal_is_never_given_without_its_unreadable_line() -> None:
    base = Base(row(opened(8)), row(opened(FINISHED, account=ELSEWHERE), reason="RAISON_D_UNE_AUTRE_VERSION"))
    with pytest.raises(ExitStoreError):
        PgExitDutyStore(cast(Engine, base)).events()


# --- toute histoire --------------------------------------------------------------------------------------------------


_STEPS = st.lists(
    st.tuples(st.sampled_from(["opened", "note", "raison", "fin"]), st.integers(min_value=1, max_value=2)), max_size=20
)


@settings(max_examples=200, deadline=None)
@given(steps=_STEPS, late=st.sampled_from(["note", "raison", "fin"]), where=st.integers(min_value=0, max_value=20))
def test_a_late_line_anywhere_never_changes_what_is_due(steps: list[tuple[str, int]], late: str, where: int) -> None:
    """Une histoire saine, puis la même avec une ligne tardive sur une position dont la sortie est finie : les mêmes
    sorties dues, avec les mêmes raisons et les mêmes commandes."""
    sound: list[ExitEvent] = []
    live: set[int] = set()
    ended: dict[int, set[int]] = {}  # par place dans l'histoire : les sorties finies, et pas rouvertes
    for second, (kind, ticket) in enumerate(steps):
        event: ExitEvent | None = None
        if kind == "opened":
            event = opened(ticket, at=at(second))
            live.add(ticket)
        elif ticket in live and kind == "note":
            event = note(ticket, seconds=second)
        elif ticket in live and kind == "raison":
            event = reason(ticket)
        elif ticket in live:
            event = done(ticket, read_at=at(second))
            live.discard(ticket)
        if event is not None:
            sound.append(event)
        gone = {one.position_ticket for one in sound} - live
        ended[len(sound)] = gone
    place = min(where, len(sound))
    targets = sorted(ended.get(place, set()))
    if not targets:
        return
    ticket = targets[0]
    lines: dict[str, ExitEvent] = {
        "note": note(ticket),
        "raison": reason(ticket),
        "fin": done(ticket, read_at=at(place)),
    }
    spoiled = [*sound[:place], lines[late], *sound[place:]]

    def book(events: list[ExitEvent]) -> ExitBook:
        store = MemoryExitDutyStore()
        for one in events:
            store.append(one)
        return ExitBook.load(store)

    healthy, late_book = book(sound), book(spoiled)
    assert late_book.open_duties() == healthy.open_duties()
    assert late_book.held() == healthy.held()
    assert len(late_book.ignored) == 1 and healthy.ignored == ()
