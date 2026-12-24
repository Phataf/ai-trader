"""Assemble le ``ComplianceContext`` d'une intention (jalon 1.7). Fonction pure : ne lit rien, n'envoie rien.

L'appelant fournit ce qu'il a lu. Une pièce absente, périmée, d'un autre compte, d'un autre symbole ou d'une autre
provenance devient ``None`` : la règle qui en dépend refuse. Aucune règle ni limite n'est jugée ici.

Ce tri est nécessaire : les règles ne comparent ni le compte ni le symbole des caractéristiques qu'elles reçoivent.

- **Positions** : celles d'un instantané dont le terminal ou le compte est bloqué sont tenues pour inconnues.
- **Doublons** : l'intention est enregistrée avant d'être jugée, donc l'historique la contient. Elle n'est son propre
  rejeu que si une commande l'a déjà consommée. Un historique qui ne la contient pas a été lu trop tôt.
- **Autres comptes** : tous les comptes attendus, ou inconnu. Un seul manquant suffit.

- **Ordres en attente** : lus avant les positions, dans la même passe, et au plus aussi vieux qu'elles le peuvent.
- **Entrées sans issue** : décrites au plus tard au début de la passe, lues après l'instant décrit, et récentes.

Limites : un ordre en attente échappe encore à la règle de moyenne à la baisse, qui ne lit que les positions. La
règle de couverture lit les trois (ADR 0040, invariant 1).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from traderia.control.compliance.engine import DEFAULT_SETTINGS, ComplianceContext
from traderia.control.compliance.instruments import EXACT_NAMES, Instruments
from traderia.control.compliance.rules import ComplianceSettings, IntentFootprint, RestingOpening
from traderia.control.readings import AssemblyLimits, account_refusal, spec_refusal, tick_refusal
from traderia.control.risk.assemble import UnsettledEntries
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

__all__ = ["AssemblyLimits", "ComplianceReadings", "IntentHistory", "RestingReading", "compliance_context"]

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class IntentHistory:
    """Toutes les intentions enregistrées depuis ``since``, et celles qu'une commande a déjà consommées."""

    since: datetime
    intents: tuple[TradeIntent, ...]
    commanded: frozenset[UUID]


@dataclass(frozen=True, slots=True, kw_only=True)
class RestingReading:
    """Ordres en attente du compte de l'intention, lus au début de la passe, avant ses positions."""

    orders: tuple[RestingOpening, ...]
    listed_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class ComplianceReadings:
    """Ce que l'appelant a lu ; ``None`` : lecture absente ou en échec, jamais « vide »."""

    risk_decision: RiskDecision | None
    spec: SymbolSpec | None
    tick: Tick | None
    account: AccountSnapshot | None
    other_accounts: tuple[AccountSnapshot, ...] | None
    history: IntentHistory | None
    resting: RestingReading | None
    unsettled: UnsettledEntries | None


def compliance_context(
    intent: TradeIntent,
    readings: ComplianceReadings,
    *,
    now: datetime,
    policy: RateLimitPolicy,
    expected_others: frozenset[str],
    limits: AssemblyLimits,
    settings: ComplianceSettings = DEFAULT_SETTINGS,
    instruments: Instruments = EXACT_NAMES,
) -> ComplianceContext:
    """``expected_others`` : comptes actifs autres que celui de l'intention, selon la configuration. ``instruments`` :
    déclaration des symboles ; sans elle, les règles comparent les noms exacts."""
    account = account_refusal(intent, intent.account_ref, readings.account, now, limits)
    resting = _resting_refusal(readings.resting, readings.account if account is None else None, now, limits)
    refusals = {
        "spec": spec_refusal(intent, readings.spec, now, limits),
        "tick": tick_refusal(intent, readings.tick),
        "account": account,
        "history": _history_refusal(intent, readings.history, now, policy),
        "resting": resting,
        "unsettled": _unsettled_refusal(readings.unsettled, readings.resting if resting is None else None, now, limits),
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
        resting_orders=readings.resting.orders if readings.resting and refusals["resting"] is None else None,
        unsettled_entries=(
            readings.unsettled.command_ids if readings.unsettled and refusals["unsettled"] is None else None
        ),
        other_accounts=others,
        settings=settings,
        instruments=instruments,
    )


def _resting_refusal(
    resting: RestingReading | None, account: AccountSnapshot | None, now: datetime, limits: AssemblyLimits
) -> str | None:
    """Un ordre exécuté entre deux lectures faites dans l'autre ordre échapperait aux deux. ``account`` : l'instantané
    retenu, ou ``None`` s'il est écarté (ses positions sont alors inconnues et la règle refuse déjà)."""
    if resting is None:
        return "MISSING"
    if not limits.recent(resting.listed_at, now, limits.account_max_age_seconds):
        return "STALE"
    if account is not None and resting.listed_at > account.captured_at:
        return "AFTER_POSITIONS"
    return None


def _unsettled_refusal(
    unsettled: UnsettledEntries | None, resting: RestingReading | None, now: datetime, limits: AssemblyLimits
) -> str | None:
    """Mêmes horloges que le Risk Engine : une entrée aboutie après le début de la passe reste sans issue pour elle.
    ``resting`` : la lecture retenue, ou ``None`` si elle est écartée (sa règle refuse déjà)."""
    if unsettled is None:
        return "MISSING"
    if not limits.recent(unsettled.read_at, now, limits.account_max_age_seconds):
        return "STALE"
    if resting is not None and unsettled.as_of > resting.listed_at:
        return "AFTER_START"
    if unsettled.read_at < unsettled.as_of:
        return "READ_EARLY"
    return None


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
