"""Outillage des tests du service de contrôle **simulé** : une session, son compte fictif et son mandat signé.

La clé du propriétaire est tirée au hasard à chaque exécution : aucune clé littérale, aucun fichier de clé. Le courtier
est réduit à ce que la portée lit de lui, sa provenance.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.factories import NOW, mandate, strategy
from traderia.config.accounts import SimulatedAccountConfig
from traderia.control.simulation import SimulationScope, SimulationStatus
from traderia.core.contracts import DataOrigin, LossBudget, Mandate, SignedEnvelope, StrategyRef
from traderia.core.provenance import EnvironmentKind
from traderia.core.signing import seal

SESSION = "sim-s01"
OWNER_KEY_ID = "owner-2026"
OWNER = Ed25519PrivateKey.generate()
KEYS = {OWNER_KEY_ID: OWNER.public_key()}


def session_account(account_ref: str = SESSION, **over: Any) -> SimulatedAccountConfig:
    base: dict[str, Any] = {"account_ref": account_ref, "expected_currency": "USD", "expected_leverage": 100}
    base.update(over)
    return SimulatedAccountConfig.model_validate(base)


def scope(**over: Any) -> SimulationScope:
    """Les quatre faits vrais ensemble, sauf ceux que l'appelant change."""
    facts: dict[str, Any] = {
        "environment": EnvironmentKind.SIMULATION,
        "broker_origin": DataOrigin.SIMULATED,
        "account": session_account(),
        "target_refusals": (),
    }
    facts.update(over)
    return SimulationScope(**facts)


def declared(source: StrategyRef | None = None, **over: Any) -> SimulationStatus:
    """Statut de simulation déclaré pour cette stratégie exacte."""
    ref = source or strategy()
    fields: dict[str, Any] = {
        "scope": scope(),
        "strategy_id": ref.strategy_id,
        "version": ref.strategy_version,
        "artifact_sha256": ref.artifact_sha256,
        "config_sha256": ref.config_sha256,
        "horizon": ref.horizon,
    }
    fields.update(over)
    return SimulationStatus(**fields)


def session_mandate(account_ref: str = SESSION, **over: Any) -> Mandate:
    base: dict[str, Any] = {
        "mandate_id": account_ref,
        "account_refs": (account_ref,),
        "loss_budget": LossBudget(total_usd=Decimal(20)),
    }
    base.update(over)
    return mandate(**base)


def signed(document: Mandate, *, key_id: str = OWNER_KEY_ID, signer: Ed25519PrivateKey = OWNER) -> SignedEnvelope:
    return seal(document, signer, key_id, NOW - timedelta(hours=1))
