"""Les lectures d'une entrée et celles d'une sortie due ne s'emboîtent jamais, dans un sens ni dans l'autre.

``test_mt5_entry_reads.py`` et ``test_mt5_due_exit_reads.py`` prouvent chacun leur bloc contre celui d'une commande
signée. Ici, l'un contre l'autre : une sortie due qui lirait dans le bloc d'une entrée prendrait la réserve des sorties
pour des lectures d'entrée, et un échec de l'entrée arrêterait les siennes.
"""

from __future__ import annotations

import pytest

from tests.unit.test_mt5_due_exit_reads import DUTY, watched
from traderia.mt5.adapter import ExitReadsError

pytestmark = pytest.mark.unit


def test_the_reads_of_a_due_exit_never_open_during_those_of_an_entry() -> None:
    adapter, _ = watched()
    with adapter.entry_reads(), pytest.raises(ExitReadsError, match="déjà ouvert"), adapter.due_exit_reads(DUTY):
        pytest.fail("bloc ouvert")
    with adapter.due_exit_reads(DUTY):  # le refus a rendu la main
        adapter.positions()


def test_the_reads_of_an_entry_never_open_during_those_of_a_due_exit() -> None:
    adapter, _ = watched()
    with adapter.due_exit_reads(DUTY), pytest.raises(ExitReadsError, match="déjà ouvert"), adapter.entry_reads():
        pytest.fail("bloc ouvert")
    with adapter.entry_reads():
        adapter.positions()
