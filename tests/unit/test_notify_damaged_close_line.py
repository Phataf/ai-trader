"""Une fermeture signée abîmée en base : ce que le propriétaire en reçoit, du début à la fin.

Journal de service écrit à la main dans un dossier temporaire. Aucun réseau, aucun coffre, aucune base."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_notify_critical_lines import Log
from tests.unit.test_notify_durable import REF, SENT, Channel, Post
from traderia.notify.critical_lines import CriticalLines

pytestmark = pytest.mark.unit

DAMAGED, RESTORED = "management_command_record_damaged", "management_command_record_restored"


@pytest.fixture
def log(tmp_path: Path) -> Log:
    return Log(tmp_path)


def test_it_is_told_once_ends_by_its_own_line_and_is_told_again_within_the_hour(log: Log) -> None:
    log.write(DAMAGED, command_id="premiere")
    (text,) = log.told()
    assert "ne se lit plus" in text and "n'ouvre plus de position" in text and "premiere" not in text
    log.write(DAMAGED, command_id="seconde")  # même effet, donc même alerte
    assert log.told() == []
    log.write(RESTORED, "warning")
    (text,) = log.told()
    assert "terminé" in text and "Regardez" not in text and log.lines.open() == ()
    log.ticks.now += 60
    log.write(DAMAGED, command_id="premiere")
    assert len(log.told()) == 1


def test_the_line_written_every_five_minutes_never_makes_a_message_by_itself(tmp_path: Path, log: Log) -> None:
    """Par la voie entière : le journal du service, l'incident, le regroupement, puis le téléphone. Avant trente
    minutes, aucun rappel du compte n'est dû : un second message viendrait donc de la ligne répétée."""
    post = Post(tmp_path, Channel(SENT))
    lines = CriticalLines(
        log.path, account_ref=REF, monotonic=post.ticks, journal=post.journal, stop_asked=lambda: False
    )

    def every_five_minutes(times: int) -> None:
        for _ in range(times):
            for command in ("premiere", "seconde"):
                log.write(DAMAGED, command_id=command)
            lines.read()
            post.wait(300)
            assert len(lines.open()) == 1  # toujours en cours

    every_five_minutes(5)
    (text,) = post.telegram.texts
    assert "ne se lit plus" in text
    every_five_minutes(19)  # deux heures en tout
    assert not [text for text in post.telegram.texts if "ne se répète plus" in text]
    log.write(RESTORED, "warning")
    lines.read()
    post.wait(1)
    assert "terminé" in post.telegram.texts[-1] and lines.open() == ()


def test_an_end_alone_says_nothing(log: Log) -> None:
    log.write(RESTORED, "warning")
    assert log.told() == []
