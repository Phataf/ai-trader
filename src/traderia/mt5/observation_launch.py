"""Squelette du texte n° 2 : lanceur de l'observation du compte A, ``python -m traderia.mt5.observation_launch``."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Final

from traderia.core.contracts import RateLimitPolicy

from .host import HostUnreadableError, LocalMachine
from .official import OfficialModuleUnavailableError, load_official_module
from .rate_limit import RateLimiter

__all__ = ["HostUnreadableError", "OfficialModuleUnavailableError", "load_official_module"]

ACCOUNTS: Final = Path("config/demo/accounts.yaml")
COMPLIANCE: Final = Path("config/compliance.yaml")


def local_machine() -> LocalMachine:
    raise NotImplementedError


def build_limiter(policy: RateLimitPolicy) -> RateLimiter:
    raise NotImplementedError


def main(argv: Sequence[str] | None = None) -> int:
    raise NotImplementedError


def configure_logging(**_: object) -> None:
    raise NotImplementedError


def run() -> int:
    raise NotImplementedError
