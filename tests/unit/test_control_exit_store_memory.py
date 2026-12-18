"""Le double en mémoire du journal des sorties passe le contrat commun (1.7.3, lot S1)."""

from __future__ import annotations

import threading

import pytest

from tests.exit_store_contract import ExitStoreContract, opened
from traderia.control.exit_book import ExitDutyStore, MemoryExitDutyStore

pytestmark = pytest.mark.unit


class TestMemoryExitDutyStore(ExitStoreContract):
    def make_store(self) -> ExitDutyStore:
        return MemoryExitDutyStore()


def test_appends_from_several_threads_get_distinct_numbers_in_order() -> None:
    """Le double numérote sous son propre verrou : aucun numéro donné deux fois, aucun trou."""
    store = MemoryExitDutyStore()
    numbers: list[int] = []
    guard = threading.Lock()

    def write(ticket: int) -> None:
        for _ in range(50):
            number = store.append(opened(ticket))
            with guard:
                numbers.append(number)

    threads = [threading.Thread(target=write, args=(t,)) for t in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert sorted(numbers) == list(range(1, 401))
    assert [n for n, _ in store.read_after(0)] == list(range(1, 401))
