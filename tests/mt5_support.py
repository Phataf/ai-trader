"""Outillage des tests de l'adaptateur MT5 : configuration de démo fictive, temps monotone simulé, limites livrées."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from tests.fake_broker_support import LOGIN, SERVER, make_broker
from tests.mt5_simulator import SimulatedMt5
from traderia.core.contracts.compliance import RateLimitPolicy
from traderia.mt5.accounts import DemoAccountConfig
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.rate_limit import RateLimiter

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
