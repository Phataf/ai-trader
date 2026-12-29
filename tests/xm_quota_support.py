"""Le quota d'un vrai terminal, ajouté au courtier factice : chaque lecture prend sa place dans la base.

Le vrai connecteur réserve avant chaque appel (``Mt5Broker._take_read``), et la base refuse sous un bail muet depuis
trente secondes (``tia.reserve_broker_budget``, migration 0007). Le courtier factice ne réserve rien : sans ce double,
un essai laisserait lire là où le service ne le pourrait plus. La place d'un envoi se prend pendant sa préparation,
après des lectures que la base a déjà refusées dans ce cas : elle n'a pas de double ici.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

import pytest

from tests.unit.test_runtime_xm_failures import LOCK_WAITED, caused
from tests.unit.test_xm_recovery_fake_broker import SILENCE, World
from traderia.mt5.account_reads import AccountReads
from traderia.storage.db.budget import SharedBudgetUnavailableError

READS: Final = (
    "attest",
    "terminal_info",
    "account_info",
    "positions",
    "open_orders",
    "history_orders",
    "history_deals",
    "symbol_info",
    "last_tick",
    "calc_margin",
)


def reads_take_quota(monkeypatch: pytest.MonkeyPatch, world: World) -> list[str]:
    """À appeler avant de bâtir le service. Rend les lectures que la base a refusées, dans l'ordre."""
    refused: list[str] = []

    def reserving(name: str) -> Callable[..., Any]:
        real = getattr(AccountReads, name)

        def read(reads: AccountReads, *args: Any, **named: Any) -> Any:
            row = world.lease
            if row is None or world.clock.now() - row.beaten_at >= SILENCE:
                refused.append(name)
                raise caused(SharedBudgetUnavailableError("battement du bail périmé"), LOCK_WAITED)
            return real(reads, *args, **named)

        return read

    for name in READS:
        monkeypatch.setattr(AccountReads, name, reserving(name))
    return refused


__all__ = ["READS", "reads_take_quota"]
