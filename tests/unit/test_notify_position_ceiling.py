"""Un mandat au-dessus du plafond de positions : ce que le propriétaire en reçoit, du début à la fin.

Journal de service écrit à la main dans un dossier temporaire. Aucun réseau, aucun coffre, aucune base."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_notify_critical_lines import Log

pytestmark = pytest.mark.unit

ABOVE, WITHIN = "position_ceiling.mandate_above", "position_ceiling.mandate_within"


@pytest.fixture
def log(tmp_path: Path) -> Log:
    return Log(tmp_path)


def test_it_is_told_once_ends_by_its_own_line_and_is_told_again_within_the_hour(log: Log) -> None:
    log.write(ABOVE, mandate_id="m-dix", mandate_positions=10)
    (text,) = log.told()
    assert "mandat signé" in text and "plafond du compte" in text and "m-dix" not in text
    log.write(ABOVE, mandate_id="m-dix", mandate_positions=10)
    assert log.told() == []
    log.write(WITHIN, "info")
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()
    log.ticks.now += 60
    log.write(ABOVE, mandate_id="m-dix", mandate_positions=10)
    assert len(log.told()) == 1


def test_after_a_restart_the_end_still_reaches_the_owner(log: Log) -> None:
    log.write(ABOVE, mandate_id="m-dix", mandate_positions=10)
    log.told()
    log.write("xm_service.started", "info")
    (text,) = log.told()
    assert "à revérifier" in text and "terminé" not in text
    log.write(WITHIN, "info")
    (text,) = log.told()
    assert "terminé" in text and log.lines.open() == ()


def test_an_end_alone_says_nothing(log: Log) -> None:
    log.write(WITHIN, "info")
    assert log.told() == []
