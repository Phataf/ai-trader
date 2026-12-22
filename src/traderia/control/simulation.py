"""Ce qui est réservé à la **simulation** : une portée, le statut d'une stratégie non admise et la clé éphémère.

La portée ne s'ouvre que si quatre faits sont vrais ensemble : base de type ``SIMULATION``, courtier de provenance
``SIMULATED``, compte de session ``sim-sNN`` et cible DEV-SIM. Un fait illisible refuse comme un fait faux. Le statut
et la clé ne se construisent qu'avec elle ; hors d'elle, la clé des commandes vient du coffre-fort et le statut d'une
stratégie vient du journal vérifié du laboratoire.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from traderia.config.accounts import SimulatedAccountConfig
from traderia.control.keys import HmacKeyRing
from traderia.core.contracts import DataOrigin, StrategyHorizon, StrategyRef
from traderia.core.provenance import EnvironmentKind
from traderia.core.signing import MIN_HMAC_KEY_BYTES

NO_ADMISSION: Final = "statut de simulation, aucune admission"
_NAME_BYTES: Final = 8
_SHA256: Final = re.compile(r"[0-9a-f]{64}")
_VERSION: Final = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")


class SimulationScopeError(RuntimeError):
    """Portée refusée, avec toutes ses raisons. Le message nomme les faits, jamais les valeurs lues."""

    def __init__(self, *refusals: str) -> None:
        self.refusals = refusals
        super().__init__("portée de simulation refusée : " + " ; ".join(refusals))


@dataclass(frozen=True, slots=True)
class SimulationScope:
    """``None`` pour un fait qui n'a pas pu être lu. ``target_refusals`` : raisons de la garde de DEV-SIM, vides si la
    cible est la bonne."""

    environment: EnvironmentKind | None
    broker_origin: DataOrigin | None
    account: SimulatedAccountConfig | None
    target_refusals: tuple[str, ...] | None

    def __post_init__(self) -> None:
        checks = (
            (self.environment is EnvironmentKind.SIMULATION, "base sans type SIMULATION"),
            (self.broker_origin is DataOrigin.SIMULATED, "courtier autre que le courtier factice du service"),
            (type(self.account) is SimulatedAccountConfig, "compte autre qu'un compte de session"),
            (self.target_refusals == (), "cible autre que DEV-SIM, ou illisible"),
        )
        if refusals := tuple(reason for passed, reason in checks if not passed):
            raise SimulationScopeError(*refusals)

    @property
    def account_ref(self) -> str:
        if self.account is None:  # impossible après la construction
            raise SimulationScopeError("compte non lu")
        return self.account.account_ref


def require_scope(scope: object) -> SimulationScope:
    if type(scope) is not SimulationScope:
        raise SimulationScopeError("aucune portée de simulation ouverte")
    return scope


@dataclass(frozen=True, slots=True)
class SimulationStatus:
    """Stratégie exacte que la configuration du service simulé déclare. Ce n'est pas un statut du laboratoire, et rien
    ne le convertit en un tel statut."""

    scope: SimulationScope
    strategy_id: str
    version: str
    artifact_sha256: str
    config_sha256: str
    horizon: StrategyHorizon

    def __post_init__(self) -> None:
        require_scope(self.scope)
        exact = (
            bool(self.strategy_id.strip()),
            _VERSION.fullmatch(self.version) is not None,
            _SHA256.fullmatch(self.artifact_sha256) is not None,
            _SHA256.fullmatch(self.config_sha256) is not None,
            isinstance(self.horizon, StrategyHorizon),
        )
        if not all(exact):
            raise ValueError("déclaration inexacte : identifiant, version, empreintes ou horizon")

    def names(self, source: StrategyRef) -> bool:
        """``source`` est exactement la stratégie déclarée."""
        return (
            source.strategy_id == self.strategy_id
            and source.strategy_version == self.version
            and source.artifact_sha256 == self.artifact_sha256
            and source.config_sha256 == self.config_sha256
            and source.horizon is self.horizon
        )


def ephemeral_keyring(scope: SimulationScope, *, token: Callable[[int], bytes] = secrets.token_bytes) -> HmacKeyRing:
    """Trousseau d'un seul démarrage : une clé tirée au hasard, en mémoire seulement. Son nom vient d'un autre tirage ;
    il porte la session et ne dit rien de la clé."""
    name = f"{require_scope(scope).account_ref}-{token(_NAME_BYTES).hex()}"
    return HmacKeyRing(name, {name: token(MIN_HMAC_KEY_BYTES)})


__all__ = [
    "NO_ADMISSION",
    "SimulationScope",
    "SimulationScopeError",
    "SimulationStatus",
    "ephemeral_keyring",
    "require_scope",
]
