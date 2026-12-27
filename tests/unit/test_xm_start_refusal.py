"""Ce que l'écran dit quand le service refuse de démarrer (ADR 0058, § 7).

Une position ouverte n'est alors suivie par personne. L'écran dit donc toujours de regarder le terminal, et ne laisse
jamais croire que le compte est vide : ni la base ni ce programme ne l'ont vérifié.
"""

from __future__ import annotations

import importlib
import re
from datetime import timedelta
from pathlib import Path
from typing import Final

import pytest

from tests.factories import NOW
from traderia.control_service.xm_start import StartStep
from traderia.control_service.xm_start_refusal import KNOWN_OPEN, LOOK, entry_may_be_open, refusal_words
from traderia.core.contracts.enums import CommandStatus

pytestmark = pytest.mark.unit

RUNBOOK: Final = Path(__file__).resolve().parents[2] / "docs" / "runbook" / "service-xm.md"
STALE: Final = importlib.import_module(
    "traderia.storage.db.migrations.versions.0007_broker_budgets"
).LEASE_STALE_SECONDS
AFTER_THE_LEASE_ENDS: Final = f"attendez {STALE} secondes"
S = CommandStatus


@pytest.mark.parametrize("step", StartStep)
@pytest.mark.parametrize("known_open", [False, True])
def test_every_refusal_says_the_step_and_to_look_at_the_terminal(step: StartStep, known_open: bool) -> None:
    said = refusal_words(step, known_open=known_open)
    assert step.value in said[0]
    assert LOOK in said
    assert (KNOWN_OPEN in said) is known_open


@pytest.mark.parametrize("step", StartStep)
def test_no_refusal_lets_believe_that_the_account_is_empty(step: StartStep) -> None:
    """Base muette, base en retard ou base sans position : les trois se disent de la même façon."""
    said = " ".join(refusal_words(step, known_open=False)).lower()
    assert "n'a pas vérifié que le compte est vide" in said
    assert not re.search(r"aucune position|pas de position|sans position|compte à plat", said)


@pytest.mark.parametrize("step", sorted(set(StartStep) - {StartStep.TERMINAL, StartStep.LEASE}))
def test_a_known_position_is_said_right_after_the_cause(step: StartStep) -> None:
    said = refusal_words(step, known_open=True)
    assert said.index(KNOWN_OPEN) == 1 < said.index(LOOK)


@pytest.mark.parametrize("step", [StartStep.TERMINAL, StartStep.LEASE])
def test_a_place_already_taken_says_how_long_to_wait(step: StartStep) -> None:
    """Un programme figé garde son terminal ; arrêté, il garde son bail tant que la base le croit vivant."""
    assert AFTER_THE_LEASE_ENDS in " ".join(refusal_words(step, known_open=False))


@pytest.mark.parametrize("step", [StartStep.TERMINAL, StartStep.LEASE])
@pytest.mark.parametrize("known_open", [False, True])
def test_the_other_program_is_looked_for_before_any_close_by_hand(step: StartStep, known_open: bool) -> None:
    """Le propriétaire lit de haut en bas. Fermer à la main ce qu'un autre service ferme déjà n'est pas anodin."""
    said = refusal_words(step, known_open=known_open)
    [search] = [rank for rank, line in enumerate(said) if "autre programme" in line and "cherchez-le" in line]
    assert search == 1 < said.index(LOOK)
    assert all(rank >= search for rank, line in enumerate(said) if "à la main" in line)


def test_the_page_of_the_owner_gives_the_same_wait_and_the_program_number() -> None:
    rows = {
        cells[1].strip(" `"): " ".join(cells[2:])
        for line in RUNBOOK.read_text(encoding="utf-8").splitlines()
        if len(cells := line.split("|")) == 5
    }
    assert f"{STALE} secondes" in rows["LEASE"] and f"{STALE} secondes" in rows["TERMINAL"]
    assert "numéro du programme" in rows["DECLARATION"]


# --- une entrée partie laisse-t-elle peut-être une position ? ---------------------------------------------------------


@pytest.mark.parametrize("status", [S.PENDING, S.REJECTED, S.CANCELLED, S.EXPIRED, S.FAILED])
def test_an_entry_that_never_took_place_opens_nothing(status: CommandStatus) -> None:
    assert not entry_may_be_open(status, noted_at=NOW, photographed_at=None)


@pytest.mark.parametrize("status", [S.SENDING, S.SENT, S.UNKNOWN])
def test_an_entry_without_a_proven_end_may_be_open(status: CommandStatus) -> None:
    assert entry_may_be_open(status, noted_at=NOW, photographed_at=NOW + timedelta(days=1))


@pytest.mark.parametrize("status", [S.FILLED, S.PARTIALLY_FILLED])
def test_an_executed_entry_may_be_open_until_a_later_photograph(status: CommandStatus) -> None:
    before, after = NOW - timedelta(seconds=1), NOW + timedelta(seconds=1)
    assert entry_may_be_open(status, noted_at=NOW, photographed_at=None)
    assert entry_may_be_open(status, noted_at=NOW, photographed_at=before)
    assert entry_may_be_open(status, noted_at=NOW, photographed_at=NOW)  # au même instant : rien n'est prouvé
    assert entry_may_be_open(status, noted_at=None, photographed_at=after)
    assert not entry_may_be_open(status, noted_at=NOW, photographed_at=after)


def test_every_status_is_judged() -> None:
    """Un état ajouté au contrat vaut « peut-être ouverte » tant que personne ne l'a jugé."""
    judged = {S.PENDING, S.REJECTED, S.CANCELLED, S.EXPIRED, S.FAILED, S.SENDING, S.SENT, S.UNKNOWN, S.FILLED}
    assert set(S) == judged | {S.PARTIALLY_FILLED}
