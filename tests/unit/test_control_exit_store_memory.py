"""Le double en mémoire du journal des sorties passe le contrat commun (1.7.3, lot S1)."""

from __future__ import annotations

import pytest

from tests.exit_store_contract import ExitStoreContract
from traderia.control.exit_book import ExitDutyStore, MemoryExitDutyStore

pytestmark = pytest.mark.unit


class TestMemoryExitDutyStore(ExitStoreContract):
    def make_store(self) -> ExitDutyStore:
        return MemoryExitDutyStore()
