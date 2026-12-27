"""Un compte déclaré en UTC, dont les lectures ne se disent pas simulées, ne démarre pas (ADR 0058, § 7).

``HeldPositions`` convertit l'heure d'ouverture d'une position sans connaître sa source : sous une fausse convention
UTC, elle serait fausse de plusieurs heures, sans aucune erreur. La garde de ``test_runtime_clock_source.py`` ne regarde
que les modules qui construisent un convertisseur ; l'assemblage reçoit le sien, et le vérifie donc lui-même.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any, NoReturn

import pytest
from structlog.testing import capture_logs

from tests.simulation_support import SESSION
from tests.unit.test_xm_assembly import Service, SessionWorld
from tests.unit.test_xm_service import PACING, Alerts
from traderia.control_service.xm_start import StartStep, Taking
from traderia.core.contracts import DataOrigin
from traderia.mt5.account_reads import AccountReads
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.guardian_bridge import HeartbeatWriter
from traderia.mt5.timestamps import ClockError, TimestampConvention, TimestampNormalizer
from traderia.runtime.xm_assembly import Awaited
from traderia.runtime.xm_checks import EntryCheck
from traderia.runtime.xm_service import Machine, machine, start

pytestmark = pytest.mark.unit

ASKS = (
    "connect",
    "terminal_info",
    "account_info",
    "positions",
    "open_orders",
    "history_orders",
    "history_deals",
    "symbol_info",
    "last_tick",
)


class Measured(Service):
    """Le même compte, dont l'heure se mesure au lieu d'être déclarée en UTC."""

    def awaited(self, without: EntryCheck | None = None) -> Awaited:
        return replace(
            super().awaited(without), normalizer=TimestampNormalizer(SESSION, TimestampConvention.SERVER_LOCAL)
        )


def never(name: str) -> Callable[..., NoReturn]:
    def asked(*_asked: Any, **_named: Any) -> NoReturn:
        pytest.fail(f"{name} appelé pendant l'assemblage")

    return asked


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SessionWorld:
    """Des lectures qui ne se disent pas simulées. L'assemblage ne demande rien au terminal et ne convertit rien."""
    made = SessionWorld(tmp_path)
    monkeypatch.setattr(AccountReads, "data_origin", property(lambda _reads: DataOrigin.EXTERNAL_HISTORICAL))
    monkeypatch.setattr(TimestampNormalizer, "to_utc_msc", never("to_utc_msc"))
    for name in ASKS:
        monkeypatch.setattr(FakeBroker, name, never(name))
    return made


def starts(world: SessionWorld, service: type[Service], done: list[str]) -> None:
    """Le vrai démarrage, avec un bail pris avant l'assemblage."""

    def build() -> Machine:
        return machine(
            service(world).made,
            account_ref=SESSION,
            kill_switch=world.kill_switch,
            writer=HeartbeatWriter(world.files, world.clock),
            alerts=Alerts(done),
            clock=world.clock,
        )

    lease = Taking(StartStep.LEASE, lambda: done.append("bail pris"), lambda: done.append("bail rendu"))
    start([lease], build, account_ref=SESSION, pacing=PACING, sleep=never("sleep"))


def refusals(logs: list[Any]) -> list[Mapping[str, Any]]:
    return [line for line in logs if line["event"] == "xm_service.start_refused"]


def test_an_hour_declared_in_utc_refuses_the_start_and_gives_everything_back(world: SessionWorld) -> None:
    done: list[str] = []
    with capture_logs() as logs, pytest.raises(ClockError):
        starts(world, Service, done)
    assert done == ["bail pris", "bail rendu"]
    [refused] = refusals(logs)
    assert (refused["reasons"], refused["error_type"]) == (["ASSEMBLY"], "ClockError")


def test_an_hour_to_be_measured_starts_with_the_same_readings(world: SessionWorld) -> None:
    """Un contrôle trop large refuserait un vrai compte bien déclaré."""
    done: list[str] = []
    with capture_logs() as logs:
        starts(world, Measured, done)
    assert done == ["bail pris"] and refusals(logs) == []
