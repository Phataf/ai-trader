"""Le carnet des fermetures pas encore lu, ou lu en laissant une ligne tardive : ce que le propriétaire en reçoit.

Journal de service écrit à la main dans un dossier temporaire. Aucun réseau, aucun coffre, aucune base."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_notify_critical_lines import Log

pytestmark = pytest.mark.unit

NOT_READ, READ = "xm_exits.none_can_leave", "xm_exits.can_leave_again"
UNREADABLE, REBUILT = "exit_journal_unreadable", "exit_journal_rebuilt"


@pytest.fixture
def log(tmp_path: Path) -> Log:
    return Log(tmp_path)


def not_read(log: Log) -> None:
    log.write(NOT_READ, position_tickets=[7, 8], order_tickets=[5], decided=[])


def test_a_book_not_read_since_the_start_is_urgent_and_says_that_nothing_leaves(log: Log) -> None:
    """Base coupée dès le lancement : cette ligne vient seule."""
    not_read(log)
    (notice,) = log.lines.read()
    assert notice.urgent and notice.text.startswith("ALERTE") and "aucune fermeture ni aucune annulation" in notice.text


def test_it_is_told_once_however_often_the_service_repeats_it(log: Log) -> None:
    texts: list[str] = []
    for _ in range(24):  # deux heures, à son rythme de cinq minutes
        not_read(log)
        texts += log.told()
        log.ticks.now += 300
    assert len(texts) == 1


def test_an_unreadable_book_already_told_is_not_told_again(log: Log) -> None:
    log.write(UNREADABLE, account_ref=None)
    assert len(log.told()) == 1
    not_read(log)
    assert log.told() == []
    log.write(REBUILT, "info", account_ref=None, open_exits=0)
    log.write(READ, "info")
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()


@pytest.mark.parametrize("ends", [(REBUILT, READ), (READ,)], ids=["les-deux-fins", "une-seule"])
def test_the_book_read_at_last_ends_it_once_and_asks_nothing(log: Log, ends: tuple[str, ...]) -> None:
    not_read(log)
    log.told()
    for end in ends:
        log.write(end, "info")
    (text,) = log.told()
    assert "terminé" in text and "Regardez" not in text and log.lines.open() == ()


def test_a_book_read_in_time_says_nothing(log: Log) -> None:
    log.write(READ, "info")
    assert log.told() == []


def test_a_late_line_is_told_once_and_is_not_an_unreadable_book(log: Log) -> None:
    for number in (5, 6):
        log.write("exit_journal_line_ignored", position_ticket=7, line=number, kind="ExitDone", why="sortie déjà finie")
    (notice,) = log.lines.read()
    assert not notice.urgent and "ignorée" in notice.text and "qu'un seul tourne" in notice.text
    log.write(REBUILT, "info", account_ref=None, open_exits=0)
    assert log.told() == []
