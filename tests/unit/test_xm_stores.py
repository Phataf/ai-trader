"""Les deux jeux de ports du service XM : ce que l'assemblage reçoit de la base (ADR 0058, § 2).

Aucune connexion ne s'ouvre ici : ce qui est remis à chaque pièce suffit. L'effet des limites sur le serveur se prouve
dans ``tests/integration/test_pg_service_limits.py``, celui des reprises de l'audit dans
``tests/integration/test_pg_audit_without_lock.py``.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy import Engine

from tests.control_path_support import MAGIC, RING
from tests.factories import NOW
from tests.simulation_support import SESSION
from tests.unit.test_runtime_service_limits import DATABASE, LIMITS, given
from traderia.config.accounts import SimulatedAccountConfig
from traderia.control.exit_store_pg import PgExitDutyStore
from traderia.control.kill_switch import KillSwitch
from traderia.core.ports import FixedClock
from traderia.runtime import xm_stores
from traderia.runtime.simulated_stores import CONTROL_ROLE, EXECUTION_ROLE
from traderia.runtime.xm_assembly import ControlSide
from traderia.storage.db.streams import SERVICE_RETRIES, PgChainedStream

pytestmark = pytest.mark.unit

OTHER = "sim-s02"
ACCOUNT = SimulatedAccountConfig(account_ref=SESSION, expected_currency="USD", expected_leverage=500)


def opened(*stop_accounts: str) -> ControlSide:
    return xm_stores.control_side(
        xm_stores.service_connection(DATABASE, CONTROL_ROLE),
        account=ACCOUNT,
        magic=MAGIC,
        keyring=RING,
        kill_switch=cast(KillSwitch, object()),  # jamais interrogé à la construction
        stop_accounts=stop_accounts,
        clock=FixedClock(NOW),
    )


@pytest.mark.parametrize("role", [CONTROL_ROLE, EXECUTION_ROLE])
def test_each_connection_of_the_service_carries_the_two_limits(role: str) -> None:
    """Sans elles, une ligne occupée retiendrait la boucle, donc toutes les fermetures."""
    assert given(xm_stores.service_connection(DATABASE, role)) == LIMITS


def test_the_book_of_the_exits_receives_a_limited_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    """``PgExitDutyStore.append`` ne peut pas raccourcir sa propre durée : celle de sa connexion doit exister."""
    given_to_the_book: list[dict[str, str]] = []

    class Noted(PgExitDutyStore):
        def __init__(self, engine: Engine, **over: Any) -> None:
            given_to_the_book.append(given(engine))
            super().__init__(engine, **over)

    monkeypatch.setattr(xm_stores, "PgExitDutyStore", Noted)
    opened(SESSION)
    assert given_to_the_book == [LIMITS]


def test_the_copy_of_the_emergency_stop_covers_every_account_of_the_desk(monkeypatch: pytest.MonkeyPatch) -> None:
    """La base n'a qu'une ligne d'état : regarder ce compte seul effacerait à l'écran l'arrêt de l'autre."""
    seen: list[tuple[str, ...]] = []

    def noted(_engine: Any, _stops: Any, accounts: tuple[str, ...]) -> Any:
        seen.append(accounts)
        return object()

    monkeypatch.setattr(xm_stores, "KillSwitchCopy", noted)
    opened(SESSION, OTHER)
    assert seen == [(SESSION, OTHER)]


@pytest.mark.parametrize("accounts", [(), (OTHER,)], ids=["aucun", "un-autre"])
def test_an_account_missing_from_the_emergency_stop_refuses_the_start(accounts: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="arrêt d'urgence"):
        opened(*accounts)


def test_the_audit_tries_again_when_its_number_is_taken(monkeypatch: pytest.MonkeyPatch) -> None:
    """Sans reprise, deux programmes qui écrivent ensemble perdraient une ligne d'audit."""
    seen: dict[str, Any] = {}

    def noted(engine: Any, table: str, name: str, **over: Any) -> Any:
        seen[name] = over.get("retries")
        return PgChainedStream(engine, table, name, **over)

    monkeypatch.setattr(xm_stores, "PgChainedStream", noted)
    opened(SESSION)
    assert seen["services.audit"] is SERVICE_RETRIES
