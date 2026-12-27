"""L'émetteur lit l'état de toutes les fermetures déjà signées en une fois, sur la connexion qui signe.

Lues une par une sur une autre connexion, elles laissaient la transaction de la signature sans instruction pendant
toutes ces lectures : un temps qui grandit à chaque échec, et que la base coupe au bout de 60 secondes. Les règles ne
changent pas : un état absent, illisible ou encore vivant refuse. Les durées, elles, se mesurent sur un vrai serveur
(``tests/integration/test_pg_signing_never_waits.py``)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.unit.test_control_exit_issuance import (
    AT,
    LATER,
    BrokenAudit,
    MemoryStore,
    Statuses,
    issue,
    issuer,
    refused_code,
    request,
)
from traderia.control.exit_issuance import ExitIssuer, ExitRefusal
from traderia.control.exits import CommandReading
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason

pytestmark = pytest.mark.unit

CLOSE = request(ManagementReason.RISK_ENGINE, ManagementAction.CLOSE)
EARLIER = 5


class Together(Statuses):
    """Un journal qui sait lire en une fois ; il note chaque lecture, et sa connexion."""

    def __init__(self) -> None:
        super().__init__()
        self.alone: list[UUID] = []
        self.groups: list[tuple[tuple[UUID, ...], object]] = []
        self.broken = False

    def __call__(self, command_id: UUID) -> CommandReading | None:
        self.alone.append(command_id)
        return super().__call__(command_id)

    def many(self, command_ids: Iterable[UUID], *, connection: Any = None) -> Mapping[UUID, CommandReading]:
        asked = tuple(command_ids)
        self.groups.append((asked, connection))
        if self.broken:
            raise RuntimeError("journal illisible")
        return {one: self.seen[one] for one in asked if one in self.seen}


class Connections(MemoryStore):
    """Retient la connexion de la transaction qui signe."""

    def __init__(self) -> None:
        super().__init__([])
        self.signing: list[object] = []

    def put(self, item: Any, *, connection: Any) -> None:
        super().put(item, connection=connection)
        self.signing.append(connection)


@pytest.fixture
def journal() -> Together:
    return Together()


@pytest.fixture
def store() -> Connections:
    return Connections()


@pytest.fixture
def signer(monkeypatch: pytest.MonkeyPatch, journal: Together, store: Connections) -> ExitIssuer:
    return issuer(monkeypatch, [], BrokenAudit(), read=journal, store=store)


def refused_closes(signer: ExitIssuer, journal: Together) -> list[ManagementCommand]:
    """Des fermetures toutes refusées, chacune signée après l'issue de la précédente."""
    found: list[ManagementCommand] = []
    for rank in range(EARLIER):
        at = AT + rank * timedelta(minutes=2)
        found.append(issue(signer, CLOSE, now=at))
        journal.set(found[-1], CommandStatus.REJECTED, at=at)
    journal.alone.clear()
    journal.groups.clear()
    return found


def after(count: int = EARLIER) -> dict[str, Any]:
    return {"now": LATER + count * timedelta(minutes=2)}


def test_every_earlier_close_is_read_at_once_on_the_signing_connection(
    signer: ExitIssuer, journal: Together, store: Connections
) -> None:
    earlier = refused_closes(signer, journal)
    issue(signer, CLOSE, **after())
    assert journal.alone == []
    [(asked, connection)] = journal.groups
    assert set(asked) == {command.command_id for command in earlier}
    assert connection is store.signing[-1]


def test_a_first_close_reads_nothing(signer: ExitIssuer, journal: Together) -> None:
    issue(signer, CLOSE)
    assert (journal.alone, journal.groups) == ([], [])


@pytest.mark.parametrize("rank", [0, EARLIER - 1])
@pytest.mark.parametrize("status", [None, CommandStatus.PENDING, CommandStatus.SENDING, CommandStatus.UNKNOWN])
def test_one_close_without_an_outcome_still_refuses(
    signer: ExitIssuer, journal: Together, store: Connections, rank: int, status: CommandStatus | None
) -> None:
    earlier = refused_closes(signer, journal)
    if status is None:
        del journal.seen[earlier[rank].command_id]
    else:
        journal.set(earlier[rank], status)
    assert refused_code(signer, CLOSE, **after()) is ExitRefusal.PREVIOUS_UNSETTLED
    assert len(store.stored) == EARLIER


def test_an_unreadable_journal_refuses_and_says_so_once(
    signer: ExitIssuer, journal: Together, store: Connections
) -> None:
    refused_closes(signer, journal)
    journal.broken = True
    with capture_logs() as logs:
        assert refused_code(signer, CLOSE, **after()) is ExitRefusal.PREVIOUS_UNSETTLED
    told = [line for line in logs if line["event"] == "management_command_previous_unreadable"]
    assert [(line["log_level"], line["error_type"]) for line in told] == [("critical", "RuntimeError")]
    assert len(store.stored) == EARLIER and len(journal.groups) == 1


def test_a_journal_that_reads_one_by_one_is_still_heard(monkeypatch: pytest.MonkeyPatch) -> None:
    read = Statuses()
    signer = issuer(monkeypatch, [], BrokenAudit(), read=read)
    first = issue(signer, CLOSE)
    read.set(first, CommandStatus.UNKNOWN)
    assert refused_code(signer, CLOSE, **after()) is ExitRefusal.PREVIOUS_UNSETTLED
    read.set(first, CommandStatus.REJECTED)
    assert issue(signer, CLOSE, **after()).command_id != first.command_id
