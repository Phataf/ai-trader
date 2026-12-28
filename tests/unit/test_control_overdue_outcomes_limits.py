"""Position sans stop dont l'entrée reste sans issue : quatre limites que des défauts injectés ont montrées sans essai.

La durée s'écrit ici en nombre : changer la constante doit faire échouer un essai.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.unit import test_runtime_xm_reading as real_reading
from tests.unit.test_control_overdue_outcomes import after, entry
from tests.unit.test_control_unprotected import MAGIC, Bench
from tests.unit.test_mt5_reconcile import MAGIC as READ_MAGIC
from traderia.control.unprotected import EntryRecord, StopWatch
from traderia.core.contracts.enums import CommandStatus

pytestmark = pytest.mark.unit

S = CommandStatus
WAIT = 60  # secondes, décision du propriétaire


@pytest.fixture
def account() -> Bench:
    return Bench()


def test_the_wait_is_sixty_seconds(account: Bench) -> None:
    held = account.open()
    account.entries = [entry()]
    assert after(account, WAIT - 0.5).overdue == ()
    account.now += 0.5
    assert [one.ticket for one in account.look().overdue] == [held.ticket]


def test_an_entry_another_position_needs_proves_nothing(account: Bench) -> None:
    """L'issue inconnue pourrait expliquer les deux positions, l'entrée exécutée la première seulement. L'issue inconnue
    est donc celle de la seconde : la première ne se ferme pas à ce titre."""
    _first, second = account.open(), account.open()
    account.entries = [entry(), entry(S.FILLED, before=[second.ticket])]
    assert [one.ticket for one in after(account, WAIT).overdue] == [second.ticket]


@pytest.mark.parametrize("magic", [0, MAGIC + 1], ids=["a-la-main", "autre-programme"])
def test_a_position_of_someone_else_never_holds_ours(account: Bench, magic: int) -> None:
    held = account.open()
    account.open(magic=magic)
    account.entries = [entry()]
    assert [one.ticket for one in after(account, WAIT).overdue] == [held.ticket]


def test_the_wait_is_measured_by_the_hour_of_the_real_reading() -> None:
    """``runtime.xm_reading`` donne l'heure : figée, la position attendrait sans fin."""
    bench, watch = real_reading.Bench(), StopWatch(magic=READ_MAGIC)
    bare = replace(real_reading.OURS, stop_loss=None)
    bench.account.held = (bare,)
    bench.records = [
        EntryRecord(
            symbol=bare.symbol, side=bare.side, status=S.UNKNOWN, volume=bare.volume, numbers_before=frozenset()
        )
    ]
    assert watch.look(bench.reader.read().stops).overdue == ()
    bench.now += WAIT
    assert [one.ticket for one in watch.look(bench.reader.read().stops).overdue] == [bare.ticket]
