"""Assemble le ``ComplianceContext`` d'une intention (jalon 1.7). Fonction pure : ne lit rien, n'envoie rien.

L'appelant fournit ce qu'il a lu. Une pièce absente, périmée, d'un autre compte, d'un autre symbole ou d'une autre
provenance devient ``None`` : la règle qui en dépend refuse. Aucune règle ni limite n'est jugée ici.

Ce tri est nécessaire : les règles ne comparent ni le compte ni le symbole des caractéristiques qu'elles reçoivent.

- **Positions** : celles d'un instantané dont le terminal ou le compte est bloqué sont tenues pour inconnues.
- **Doublons** : l'intention est enregistrée avant d'être jugée, donc l'historique la contient. Elle n'est son propre
  rejeu que si une commande l'a déjà consommée. Un historique qui ne la contient pas a été lu trop tôt.
- **Autres comptes** : tous les comptes attendus, ou inconnu. Un seul manquant suffit.

Limites : ``PositionState`` ne décrit que des positions, donc un ordre en attente échappe aux règles de moyenne à la
baisse et de couverture. Une entrée envoyée après la lecture des positions leur échappe aussi.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from traderia.control.compliance.engine import DEFAULT_SETTINGS, ComplianceContext
from traderia.control.compliance.rules import ComplianceSettings, IntentFootprint
from traderia.control.readings import AssemblyLimits, account_refusal, spec_refusal, tick_refusal
from traderia.core.contracts import (
    AccountSnapshot,
    PositionState,
    RateLimitPolicy,
    RiskDecision,
    SymbolSpec,
    Tick,
    TradeIntent,
)
from traderia.observability.logging import get_logger

__all__ = ["AssemblyLimits", "ComplianceReadings", "IntentHistory", "compliance_context"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class IntentHistory:
    """Toutes les intentions enregistrées depuis ``since``, et celles qu'une commande a déjà consommées."""

    since: datetime
    intents: tuple[TradeIntent, ...]
    commanded: frozenset[UUID]


@dataclass(frozen=True, slots=True, kw_only=True)
class ComplianceReadings:
    """Ce que l'appelant a lu ; ``None`` : lecture absente ou en échec, jamais « vide »."""

    risk_decision: RiskDecision | None
    spec: SymbolSpec | None
    tick: Tick | None
    account: AccountSnapshot | None
    other_accounts: tuple[AccountSnapshot, ...] | None
    history: IntentHistory | None


def compliance_context(
    intent: TradeIntent,
    readings: ComplianceReadings,
    *,
    now: datetime,
    policy: RateLimitPolicy,
    expected_others: frozenset[str],
    limits: AssemblyLimits,
    settings: ComplianceSettings = DEFAULT_SETTINGS,
) -> ComplianceContext:
    """``expected_others`` : comptes actifs autres que celui de l'intention, selon la configuration."""
    refusals = {
        "spec": spec_refusal(intent, readings.spec, now, limits),
        "tick": tick_refusal(intent, readings.tick),
        "account": account_refusal(intent, intent.account_ref, readings.account, now, limits),
        "history": _history_refusal(intent, readings.history, now, policy),
    }
    others = _others(intent, readings.other_accounts, expected_others - {intent.account_ref}, now, limits)
    for piece, code in (refusals | {"other_accounts": None if others is not None else "INCOMPLETE"}).items():
        if code is not None:
            _log.warning(
                "compliance_piece_dropped",
                piece=piece,
                code=code,
                intent_id=str(intent.intent_id),
                account_ref=intent.account_ref,
            )
    return ComplianceContext(
        now=now,
        policy=policy,
        risk_decision=readings.risk_decision,
        spec=readings.spec if refusals["spec"] is None else None,
        tick=readings.tick if refusals["tick"] is None else None,
        recent_intents=_footprints(intent, readings.history) if refusals["history"] is None else None,
        positions=readings.account.positions if readings.account and refusals["account"] is None else None,
        other_accounts=others,
        settings=settings,
    )


def _history_refusal(
    intent: TradeIntent, history: IntentHistory | None, now: datetime, policy: RateLimitPolicy
) -> str | None:
    if history is None:
        return "MISSING"
    if history.since > now - timedelta(seconds=policy.duplicate_intent_window_seconds):
        return "TOO_SHORT"
    return None if any(seen.intent_id == intent.intent_id for seen in history.intents) else "INTENT_NOT_IN_HISTORY"


def _footprints(intent: TradeIntent, history: IntentHistory | None) -> tuple[IntentFootprint, ...] | None:
    if history is None:
        return None
    return tuple(
        IntentFootprint.of(seen)
        for seen in history.intents
        if seen.intent_id != intent.intent_id or seen.intent_id in history.commanded
    )


def _others(
    intent: TradeIntent,
    snapshots: tuple[AccountSnapshot, ...] | None,
    expected: frozenset[str],
    now: datetime,
    limits: AssemblyLimits,
) -> dict[str, tuple[PositionState, ...]] | None:
    if snapshots is None:
        return None
    found: dict[str, tuple[PositionState, ...]] = {}
    for account_ref in expected:
        of_account = [s for s in snapshots if s.account_ref == account_ref]
        if len(of_account) != 1 or account_refusal(intent, account_ref, of_account[0], now, limits) is not None:
            return None
        found[account_ref] = of_account[0].positions
    return found
