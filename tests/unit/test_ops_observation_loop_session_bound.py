"""Borne de la session de 480 minutes (corrections avant lancement, point c).

Aucun passage ne commence s'il ne peut pas finir dans la borne : avant chaque passage, maintenant + 240 s (borne d'un
passage) doit rester au plus au début de la session + 480 minutes. Sinon la boucle finit normalement
(``BORNE_DE_DUREE``, code 0), sans lancer. Tables, horloge et lanceur sont ceux du banc (``SIMULATED``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.ops_loop_support import WINDOWS, Bench, Outcome

pytestmark = [pytest.mark.unit, WINDOWS]

MINUTE = 60


def _first_pass_lasting(minutes: int, seconds: int = 0) -> list[Outcome]:
    # La fausse horloge avance de la durée du premier passage ; le second suit la règle de la borne.
    return [Outcome(seconds=minutes * MINUTE + seconds), Outcome()]


def test_no_pass_starts_when_it_could_not_end_within_the_session(tmp_path: Path) -> None:
    result = Bench(tmp_path, outcomes=_first_pass_lasting(477)).run()
    assert (result["code"], result["motif"], result["invocations"], result["prouves"]) == (0, "BORNE_DE_DUREE", 1, 1)


def test_a_pass_one_second_too_late_does_not_start(tmp_path: Path) -> None:
    result = Bench(tmp_path, outcomes=_first_pass_lasting(476, 1)).run()
    assert (result["code"], result["motif"], result["invocations"]) == (0, "BORNE_DE_DUREE", 1)


def test_a_pass_that_ends_exactly_at_the_bound_still_starts(tmp_path: Path) -> None:
    result = Bench(tmp_path, outcomes=_first_pass_lasting(476)).run()
    assert (result["code"], result["motif"], result["invocations"], result["prouves"]) == (0, "BORNE_DE_DUREE", 2, 2)


def test_a_30_minute_period_makes_16_passes_at_most(tmp_path: Path) -> None:
    result = Bench(tmp_path, period="30").run()
    assert (result["code"], result["motif"], result["invocations"], result["prouves"]) == (0, "BORNE_DE_DUREE", 16, 16)
