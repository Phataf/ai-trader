"""Outillage des tests de l'adaptateur MT5 : configuration de démo fictive, temps monotone simulé, limites livrées."""

from __future__ import annotations

import random
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from tests.fake_broker_support import LOGIN, PASSWORD, SERVER, make_broker
from tests.mt5_simulator import SimulatedMt5
from traderia.core.contracts.compliance import RateLimitPolicy, ReconnectPolicy
from traderia.core.ports import FixedClock, InMemorySecretStore
from traderia.core.provenance import EnvironmentKind, ReceiptAuthority
from traderia.mt5.accounts import DemoAccountConfig
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.rate_limit import RateLimiter
from traderia.mt5.reconcile import OutstandingBook
from traderia.mt5.scheduler import PriorityCallScheduler
from traderia.mt5.service import ConnectorService
from traderia.mt5.session import SessionSupervisor

COMPLIANCE = Path(__file__).resolve().parents[1] / "config" / "compliance.yaml"
ACCOUNT_REF = "xm-demo-test"


class FakeTime:
    """Temps monotone simulé : ``sleep`` avance l'horloge et note chaque attente."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def policy() -> RateLimitPolicy:
    data: dict[str, Any] = yaml.safe_load(COMPLIANCE.read_text(encoding="utf-8"))["compliance"]
    return RateLimitPolicy.model_validate(data)


def demo_config(**overrides: Any) -> DemoAccountConfig:
    base: dict[str, Any] = {
        "account_ref": ACCOUNT_REF,
        "mode": "DEMO",
        "approach": "DETERMINISTIC",
        "login": LOGIN,
        "server": SERVER,
        "terminal_path": "C:\\TraderIA\\terminals\\test\\terminal64.exe",
        "account_type": "ULTRA_LOW_MICRO",
        "expected_currency": "USD",
        "expected_leverage": 100,
        "secret_ref": f"{ACCOUNT_REF}.password",
    }
    base.update(overrides)
    return DemoAccountConfig.model_validate(base)


def make_adapter(
    broker: FakeBroker | None = None,
    *,
    config: DemoAccountConfig | None = None,
    trading_enabled: bool = False,
    time: FakeTime | None = None,
    stopout_mode: int = 0,
) -> tuple[Mt5Broker, SimulatedMt5, FakeTime]:
    fake = broker if broker is not None else make_broker(connect=False)
    sim = SimulatedMt5(fake, stopout_mode=stopout_mode)
    clock = time or FakeTime()
    limiter = RateLimiter(policy(), monotonic=clock.monotonic, sleep=clock.sleep)
    adapter = Mt5Broker(
        sim,
        config or demo_config(),
        limiter,
        trading_enabled=trading_enabled,
        monotonic=clock.monotonic,
    )
    return adapter, sim, clock


class TickingTime(FakeTime):
    """Le temps simulé avance à chaque lecture : l'ordonnanceur, qui attend en temps réel, voit les budgets revenir."""

    def monotonic(self) -> float:
        self.now += 0.5
        return self.now


class AuditTrail:
    """Double d'``AuditLog`` : garde les événements en mémoire."""

    def __init__(self) -> None:
        self.events: list[tuple[str, str, str | None, dict[str, Any]]] = []

    def record(
        self,
        category: str,
        action: str,
        *,
        subject_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> object:
        self.events.append((category, action, subject_id, dict(payload or {})))
        return None


WALL_START = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)


def build_service(
    kind: EnvironmentKind, *, official: bool = False
) -> tuple[ConnectorService, Mt5Broker, SimulatedMt5, ReceiptAuthority, AuditTrail]:
    """Service complet sur le module simulé. ``official=True`` simule le paquet officiel (tests de provenance)."""
    time = TickingTime()
    adapter, sim, _ = make_adapter(make_broker(connect=False), time=time)
    adapter._official = official
    supervisor = SessionSupervisor(
        adapter,
        demo_config(),
        InMemorySecretStore({f"{ACCOUNT_REF}.password": PASSWORD.reveal()}),
        ReconnectPolicy(),
        monotonic=time.monotonic,
        sleep=time.sleep,
        rng=random.Random(3),  # noqa: S311 - gigue reproductible, aucun usage cryptographique
    )
    audit = AuditTrail()
    authority = ReceiptAuthority(FixedClock(WALL_START), audit)
    service = ConnectorService(
        adapter,
        supervisor,
        PriorityCallScheduler(adapter._limiter, monotonic=time.monotonic),
        environment_kind=lambda: kind,
        receipts=authority,
        outstanding=OutstandingBook(audit),
        clock=FixedClock(WALL_START),
    )
    return service, adapter, sim, authority, audit
