"""Une position que le programme ne peut plus fermer : ce que le propriétaire en reçoit, du début à la fin.

Journal de service écrit à la main dans un dossier temporaire. Aucun réseau, aucun coffre, aucune base."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_notify_critical_lines import Log
from tests.unit.test_notify_damaged_close_line import DAMAGED, RESTORED
from tests.unit.test_notify_durable import REF, SENT, Channel, Post
from traderia.control_service.damaged_closes import FREE, HELD
from traderia.notify.critical_lines import CriticalLines

pytestmark = pytest.mark.unit


@pytest.fixture
def log(tmp_path: Path) -> Log:
    return Log(tmp_path)


def test_the_message_says_what_to_do_and_never_which_position(log: Log) -> None:
    log.write(HELD, position_tickets=[501])
    (text,) = log.told()
    assert "ne peut plus fermer" in text and "MetaTrader 5" in text and "Trade" in text
    assert "Regardez son stop" in text and "Ne corrigez rien dans la base" in text
    assert "501" not in text


def test_the_end_of_one_position_leaves_the_alert_of_the_other(log: Log) -> None:
    log.write(HELD, position_tickets=[501, 502])
    assert len(log.told()) == 1
    log.write(FREE, "info", position_tickets=[501])
    assert log.told() == [] and len(log.lines.open()) == 1
    log.write(FREE, "info", position_tickets=[502])
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()
    assert not [ask for ask in ("Vous seul", "MetaTrader", "Regardez", "corrigez", "numéro") if ask in text]


def test_an_end_that_names_nobody_closes_the_whole_alert_and_a_second_one_is_told(log: Log) -> None:
    log.write(HELD, position_tickets=[501, 502])
    log.told()
    log.write(FREE, "info", position_tickets=[])
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()
    log.ticks.now += 60
    log.write(HELD, position_tickets=[501])
    assert len(log.told()) == 1


@pytest.mark.parametrize(("event", "fields"), [(FREE, {"position_tickets": []}), (RESTORED, {})])
def test_an_end_written_at_each_start_says_nothing(log: Log, event: str, fields: dict[str, object]) -> None:
    log.write(event, "info", **fields)
    assert log.told() == []


def test_a_repair_seen_at_the_start_ends_the_alert_of_the_program_before(log: Log) -> None:
    log.write(DAMAGED, command_id="premiere")
    assert len(log.told()) == 1
    log.start()
    log.write("xm_service.started", "info")
    log.write(RESTORED, "info")
    assert log.lines.read() is not None and log.lines.open() == ()


def test_the_line_written_every_five_minutes_never_makes_a_message_by_itself(tmp_path: Path, log: Log) -> None:
    """Par la voie entière. Le rappel du téléphone, toutes les trente minutes, vient du programme d'alerte."""
    post = Post(tmp_path, Channel(SENT))
    lines = CriticalLines(
        log.path, account_ref=REF, monotonic=post.ticks, journal=post.journal, stop_asked=lambda: False
    )
    for _ in range(5):
        log.write(HELD, position_tickets=[501])
        lines.read()
        post.wait(300)
    assert len(post.telegram.texts) == 1 and len(lines.open()) == 1
