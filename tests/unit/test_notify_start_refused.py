"""Un service qui refuse de démarrer le dit tout de suite au propriétaire : une position ouverte n'est suivie par
personne.

La ligne vient du vrai démarrage (``take_in_order``), jamais d'un nom recopié ici. Journal factice sur le poste : aucun
réseau, aucune base, aucun terminal.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from structlog.testing import capture_logs

from tests.unit.test_notify_critical_lines import Log
from tests.unit.test_notify_durable import REF
from traderia.control_service.xm_start import StartStep, Taking, take_in_order

pytestmark = pytest.mark.unit


class RefusedError(Exception):
    pass


def refuse() -> None:
    raise RefusedError


def refused_at(step: StartStep, log: Log) -> None:
    with capture_logs() as lines, pytest.raises(RefusedError):
        take_in_order([Taking(step=step, take=refuse)], account_ref=REF)
    (line,) = lines
    log.write(line["event"], line["log_level"], reasons=line["reasons"])


@pytest.mark.parametrize("step", list(StartStep))
def test_a_refused_start_is_urgent_and_asks_to_look_at_the_terminal(tmp_path: Path, step: StartStep) -> None:
    log = Log(tmp_path)
    refused_at(step, log)
    (notice,) = log.lines.read()
    assert notice.urgent and notice.text.startswith("ALERTE")
    assert "ne surveille rien et ne ferme rien" in notice.text and "Regardez le terminal" in notice.text


def test_it_never_asks_to_close_since_another_program_may_hold_the_account(tmp_path: Path) -> None:
    log = Log(tmp_path)
    refused_at(StartStep.LEASE, log)
    (text,) = log.told()
    assert "Fermez" not in text and "peut-être" in text


def test_the_start_that_succeeds_ends_it_and_asks_for_nothing(tmp_path: Path) -> None:
    log = Log(tmp_path)
    refused_at(StartStep.CONNECTION, log)
    log.told()
    log.write("xm_service.started", "info")
    (text,) = log.told()
    assert "terminé" in text and "Regardez" not in text and log.lines.open() == ()
