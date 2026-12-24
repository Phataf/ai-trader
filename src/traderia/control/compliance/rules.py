"""Règles d'entrée du Compliance Engine : une fonction pure par règle, un ``rule_id`` stable, refus par défaut.

Elles s'appliquent après le Risk Engine, sur l'intention et sa décision de risque approuvée. Une pièce absente
(historique des intentions, positions, prix, caractéristiques du symbole) donne un refus, jamais une valeur supposée.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final
from uuid import UUID

from traderia.control.compliance.instruments import EXACT_NAMES, Instruments, linked
from traderia.control.compliance.ports import BudgetAvailability
from traderia.core.contracts import (
    CheckResult,
    FillingMode,
    OrderType,
    PositionState,
    RateLimitPolicy,
    RiskDecision,
    RiskDecisionStatus,
    Side,
    SymbolSpec,
    Tick,
    TradeIntent,
    TradingMode,
)

ZERO: Final = Decimal("0")

RULE_RISK_DECISION: Final = "compliance.risk_decision"
RULE_INTENT_WINDOW: Final = "compliance.intent.window"
RULE_DUPLICATE: Final = "compliance.duplicate_intent"
RULE_AVERAGING_DOWN: Final = "compliance.averaging_down"
RULE_INTER_ACCOUNT: Final = "compliance.inter_account_opposite"
RULE_TRADE_MODE: Final = "compliance.symbol.trade_mode"
RULE_STOPS_LEVEL: Final = "compliance.symbol.stops_level"
RULE_FILLING: Final = "compliance.symbol.filling"
RULE_VOLUME: Final = "compliance.symbol.volume"
RULE_RATE: Final = "compliance.rate"
RULE_SAME_ACCOUNT_HEDGING: Final = "compliance.same_account_hedging"  # ADR 0040, option A
RULE_INSTRUMENT: Final = "compliance.instrument"
RULE_INTER_AVERAGING: Final = "compliance.inter_account_averaging_down"

ENTRY_RULE_IDS: Final = (
    RULE_RISK_DECISION,
    RULE_INTENT_WINDOW,
    RULE_DUPLICATE,
    RULE_AVERAGING_DOWN,
    RULE_INTER_ACCOUNT,
    RULE_TRADE_MODE,
    RULE_STOPS_LEVEL,
    RULE_FILLING,
    RULE_VOLUME,
    RULE_RATE,
    RULE_SAME_ACCOUNT_HEDGING,
    RULE_INSTRUMENT,
    RULE_INTER_AVERAGING,
)
# Règles dont l'échec diffère l'intention (DELAYED) au lieu de la refuser.
DELAYING_RULE_IDS: Final = frozenset({RULE_RATE})

# Garde de chaque pratique interdite de config/compliance.yaml : une règle nommée, ou une garantie structurelle.
PRACTICE_GUARDS: Final = {
    "latency_arbitrage": "risk.holding.min_holding (détention minimale) ; aucun ordre fondé sur un écart de flux",
    "price_feed_delay_sniping": "risk.data.price (fraîcheur du prix) et risk.holding.min_holding",
    "quote_error_exploitation": "risk.market.spread (référence mesurée) et risk.data.price",
    "inter_account_hedging": RULE_INTER_ACCOUNT,
    "bonus_abuse": "structurel : aucune opération de fonds ni de bonus dans le code (règle absolue 1)",
    "martingale": "structurel : le dimensionnement ne relève jamais le risque après une perte (AC1-33) ; "
    "risk.ledger.loss_pause",
    "averaging_down": RULE_AVERAGING_DOWN,
    "same_account_hedging": RULE_SAME_ACCOUNT_HEDGING,
}

# Hypothèse nommée (docs/runbook/xm-facts.md) : un niveau de stop nul signifie un niveau flottant ; la distance
# minimale retenue est alors le spread courant, à confirmer en démo par order_check.
STOPS_LEVEL_ZERO_HYPOTHESIS: Final = "H-XM-LIM-STOPS-ZERO"
TRADE_MODE_DISABLED, TRADE_MODE_LONG_ONLY, TRADE_MODE_SHORT_ONLY, TRADE_MODE_CLOSE_ONLY, TRADE_MODE_FULL = range(5)
MARKET_FILLINGS: Final = frozenset({FillingMode.FOK, FillingMode.IOC})
UNKNOWN_INSTRUMENT: Final = "instrument inconnu"


@dataclass(frozen=True, slots=True)
class ComplianceSettings:
    """Réglages bornés du Compliance Engine. Aucun ne désactive une règle (ADR 0040 : la couverture dans un même compte
    est une pratique interdite obligatoire)."""

    unknown_budget_retry_seconds: int = 5

    def __post_init__(self) -> None:
        if not 1 <= self.unknown_budget_retry_seconds <= 60:
            raise ValueError(f"unknown_budget_retry_seconds={self.unknown_budget_retry_seconds} hors bornes [1, 60]")


def _ok(rule_id: str, detail: str = "") -> CheckResult:
    return CheckResult(rule_id=rule_id, passed=True, detail=detail)


def _no(rule_id: str, detail: str) -> CheckResult:
    return CheckResult(rule_id=rule_id, passed=False, detail=detail)


@dataclass(frozen=True, slots=True)
class IntentFootprint:
    """Trace d'une intention déjà reçue, pour les doublons et le rejeu."""

    intent_id: UUID
    account_ref: str
    symbol: str
    side: Side
    strategy_id: str
    created_at: datetime

    @classmethod
    def of(cls, intent: TradeIntent) -> IntentFootprint:
        return cls(
            intent_id=intent.intent_id,
            account_ref=intent.account_ref,
            symbol=intent.symbol,
            side=intent.side,
            strategy_id=intent.source.strategy_id,
            created_at=intent.created_at,
        )

    def same_target(self, other: IntentFootprint, instruments: Instruments = EXACT_NAMES) -> bool:
        """Un instrument inconnu ne prouve pas que la cible diffère : elle est alors tenue pour la même."""
        same = (self.account_ref, self.side, self.strategy_id) == (other.account_ref, other.side, other.strategy_id)
        mine, theirs = (self.account_ref, self.symbol), (other.account_ref, other.symbol)
        return same and linked(instruments, mine, theirs) is not False


# --- chaîne de décision ---------------------------------------------------------------------------------------------


def check_risk_decision(*, intent: TradeIntent, decision: RiskDecision | None) -> CheckResult:
    if decision is None:
        return _no(RULE_RISK_DECISION, "décision de risque indisponible")
    if decision.intent_id != intent.intent_id:
        return _no(RULE_RISK_DECISION, "décision de risque d'une autre intention")
    if decision.status is RiskDecisionStatus.REJECTED or decision.volume_lots is None:
        return _no(RULE_RISK_DECISION, "intention refusée par le Risk Engine")
    return _ok(RULE_RISK_DECISION)


def check_intent_window(*, intent: TradeIntent, now: datetime) -> CheckResult:
    if now >= intent.expires_at:
        return _no(RULE_INTENT_WINDOW, "intention échue")
    return _ok(RULE_INTENT_WINDOW)


def check_duplicate(
    *,
    intent: TradeIntent,
    recent: Iterable[IntentFootprint] | None,
    now: datetime,
    policy: RateLimitPolicy,
    instruments: Instruments = EXACT_NAMES,
) -> CheckResult:
    if recent is None:
        return _no(RULE_DUPLICATE, "historique des intentions indisponible")
    mine = IntentFootprint.of(intent)
    window = timedelta(seconds=policy.duplicate_intent_window_seconds)
    for seen in recent:
        if seen.intent_id == intent.intent_id:
            return _no(RULE_DUPLICATE, "intention déjà reçue : rejeu refusé")
        if seen.same_target(mine, instruments) and abs(now - seen.created_at) <= window:
            return _no(RULE_DUPLICATE, "intention identique dans la fenêtre des doublons")
    return _ok(RULE_DUPLICATE)


# --- pratiques interdites -------------------------------------------------------------------------------------------


def _losing(held: PositionState) -> bool:
    return held.profit + held.swap < ZERO


def check_instrument(
    *,
    intent: TradeIntent,
    positions: Iterable[PositionState] | None,
    resting_orders: Iterable[RestingOpening] | None,
    instruments: Instruments,
) -> CheckResult:
    """L'instrument est déclaré, pour le symbole demandé et pour tout ce qui est ouvert, ou peut s'ouvrir, dans le
    compte. Les règles qui comparent des positions en dépendent : un inconnu n'est jamais « aucun lien ».

    Une lecture absente est refusée par ``check_same_account_hedging``, et par ``check_averaging_down`` pour les
    positions ; pas par cette règle, qui juge ce qui a été lu."""
    ref = intent.account_ref
    if instruments.of(ref, intent.symbol) is None:
        return _no(RULE_INSTRUMENT, f"instrument du symbole {intent.symbol} non déclaré pour ce compte")
    held = {p.symbol for p in positions or ()} | {o.symbol for o in resting_orders or ()}
    unknown = sorted(symbol for symbol in held if instruments.of(ref, symbol) is None)
    if unknown:
        return _no(RULE_INSTRUMENT, f"instrument inconnu dans le compte : {', '.join(unknown)}")
    return _ok(RULE_INSTRUMENT)


def check_averaging_down(
    *, intent: TradeIntent, positions: Iterable[PositionState] | None, instruments: Instruments = EXACT_NAMES
) -> CheckResult:
    """Ajouter à une position perdante du même instrument et du même côté (moyenne à la baisse, grille) est refusé."""
    if positions is None:
        return _no(RULE_AVERAGING_DOWN, "positions du compte indisponibles")
    asked = (intent.account_ref, intent.symbol)
    for held in positions:
        if held.side is not intent.side or not _losing(held):
            continue
        if linked(instruments, (intent.account_ref, held.symbol), asked) is not False:
            return _no(RULE_AVERAGING_DOWN, "ajout à une position perdante : moyenne à la baisse refusée")
    return _ok(RULE_AVERAGING_DOWN)


def _found_abroad(
    intent: TradeIntent,
    other_accounts: Mapping[str, Iterable[PositionState]],
    instruments: Instruments,
    concerned: Callable[[PositionState], bool],
    what: str,
) -> str | None:
    """Ce que tiennent les autres comptes : une position concernée du même instrument, ou un instrument inconnu."""
    asked = (intent.account_ref, intent.symbol)
    hits: set[str] = set()
    unknown: set[str] = set()
    for account, positions in other_accounts.items():
        if account == intent.account_ref:
            continue
        for held in positions:
            link = linked(instruments, (account, held.symbol), asked)
            if link is None:
                unknown.add(account)
            elif link and concerned(held):
                hits.add(account)
    named = ((what, hits), (UNKNOWN_INSTRUMENT, unknown))
    found = [f"{text} sur {', '.join(sorted(refs))}" for text, refs in named if refs]
    return " ; ".join(found) or None


def _between_accounts(rule_id: str, finding: str | None, *, warn: bool) -> CheckResult:
    if finding is None:
        return _ok(rule_id)
    return _ok(rule_id, f"avertissement : {finding}") if warn else _no(rule_id, finding)


def check_inter_account_opposite(
    *,
    intent: TradeIntent,
    other_accounts: Mapping[str, Iterable[PositionState]] | None,
    mode: TradingMode,
    policy: RateLimitPolicy,
    instruments: Instruments = EXACT_NAMES,
) -> CheckResult:
    """Positions opposées entre comptes (clause 67.4) : avertissement en démo, refus en réel, selon la politique."""
    action = policy.inter_account_opposite_positions.get(mode)
    if action is None:
        return _no(RULE_INTER_ACCOUNT, f"aucune politique pour le mode {mode.value}")
    finding: str | None = "positions des autres comptes inconnues"
    if other_accounts is not None:
        finding = _found_abroad(
            intent, other_accounts, instruments, lambda held: held.side is not intent.side, "position opposée"
        )
    return _between_accounts(RULE_INTER_ACCOUNT, finding, warn=action == "warn")


def check_inter_account_averaging_down(
    *,
    intent: TradeIntent,
    other_accounts: Mapping[str, Iterable[PositionState]] | None,
    mode: TradingMode,
    instruments: Instruments = EXACT_NAMES,
) -> CheckResult:
    """Même instrument, même côté, position perdante sur un autre compte. Les comptes de démo sont indépendants : un
    avertissement seulement. Tout autre mode refuse. Aucun réglage ne change cet effet."""
    finding: str | None = "positions des autres comptes inconnues"
    if other_accounts is not None:
        finding = _found_abroad(
            intent,
            other_accounts,
            instruments,
            lambda held: held.side is intent.side and _losing(held),
            "position perdante de même sens",
        )
    return _between_accounts(RULE_INTER_AVERAGING, finding, warn=mode is TradingMode.DEMO)


# --- contraintes de l'instrument ------------------------------------------------------------------------------------


def check_trade_mode(*, spec: SymbolSpec, side: Side) -> CheckResult:
    mode = spec.trade_mode
    if mode == TRADE_MODE_FULL:
        return _ok(RULE_TRADE_MODE)
    if (mode == TRADE_MODE_LONG_ONLY and side is Side.BUY) or (mode == TRADE_MODE_SHORT_ONLY and side is Side.SELL):
        return _ok(RULE_TRADE_MODE)
    return _no(RULE_TRADE_MODE, f"mode de négociation {mode} : entrée {side.value} interdite")


def _distance_refusal(label: str, distance: Decimal, minimum: Decimal) -> str | None:
    if distance < minimum:
        return f"{label} à {distance}, sous la distance minimale {minimum}"
    return None


def _pending_refusal(intent: TradeIntent, entry: Decimal, tick: Tick, minimum: Decimal) -> str | None:
    buy = intent.side is Side.BUY
    reference = tick.ask if buy else tick.bid
    below = intent.order_type is OrderType.LIMIT if buy else intent.order_type is OrderType.STOP
    gap = reference - entry if below else entry - reference
    if gap <= ZERO:
        return "ordre en attente du mauvais côté du prix courant"
    return _distance_refusal("ordre en attente", gap, minimum)


def check_stops_level(*, intent: TradeIntent, spec: SymbolSpec, tick: Tick | None) -> CheckResult:
    """Distance minimale (``stops_level``) du stop, de l'objectif et d'un ordre en attente, comme MT5 la vérifie."""
    if tick is None:
        return _no(RULE_STOPS_LEVEL, "aucun prix")
    minimum = spec.stops_level_points * spec.point if spec.stops_level_points > 0 else tick.ask - tick.bid
    buy = intent.side is Side.BUY
    refusal: str | None = None
    if intent.order_type is OrderType.MARKET or intent.entry_price is None:
        base = tick.bid if buy else tick.ask  # prix de déclenchement du stop et de l'objectif
    else:
        base = intent.entry_price
        refusal = _pending_refusal(intent, base, tick, minimum)
    if refusal is None:
        stop_gap = base - intent.stop_loss if buy else intent.stop_loss - base
        refusal = _distance_refusal("stop", stop_gap, minimum)
    target = intent.take_profit
    if refusal is None and target is not None:
        refusal = _distance_refusal("objectif", target - base if buy else base - target, minimum)
    if refusal is not None:
        suffix = f" ({STOPS_LEVEL_ZERO_HYPOTHESIS})" if spec.stops_level_points == 0 else ""
        return _no(RULE_STOPS_LEVEL, refusal + suffix)
    return _ok(RULE_STOPS_LEVEL)


def check_filling(*, intent: TradeIntent, spec: SymbolSpec) -> CheckResult:
    if intent.order_type is not OrderType.MARKET:
        return _ok(RULE_FILLING, "ordre en attente : remplissage RETURN, sans drapeau (H-SYM-02)")
    if MARKET_FILLINGS.isdisjoint(spec.filling_modes):
        return _no(RULE_FILLING, "aucun mode de remplissage FOK ou IOC pour un ordre au marché")
    return _ok(RULE_FILLING)


def check_volume(*, volume_lots: Decimal, spec: SymbolSpec) -> CheckResult:
    if volume_lots % spec.volume_step != 0:
        return _no(RULE_VOLUME, "volume non multiple du pas")
    if not spec.volume_min <= volume_lots <= spec.volume_max:
        return _no(RULE_VOLUME, "volume hors des bornes du symbole")
    return _ok(RULE_VOLUME)


# --- débits (lecture seule du budget partagé) -----------------------------------------------------------------------


def check_rate(
    *, availability: BudgetAvailability | None, now: datetime, settings: ComplianceSettings
) -> tuple[CheckResult, datetime | None]:
    """Différer quand le prochain appel dépasserait une clé, ou quand le budget est inconnu (jamais de passage sur un
    budget inconnu : « budget indisponible = aucun appel »). Rend le résultat et ``not_before``."""
    retry = now + timedelta(seconds=settings.unknown_budget_retry_seconds)
    if availability is None or not availability.remaining:
        return _no(RULE_RATE, "budget indisponible : aucun appel, intention différée"), retry
    exhausted = sorted(key for key, left in availability.remaining.items() if left <= 0)
    if exhausted:
        free_at = availability.next_free_at
        not_before = free_at if free_at is not None and free_at > now else retry
        return _no(RULE_RATE, f"plafond atteint : {', '.join(exhausted)}"), not_before
    return _ok(RULE_RATE), None


# --- couverture dans un même compte (ADR 0040, option A) ------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class RestingOpening:
    """Ordre en attente du compte : il peut ouvrir une position à tout moment (ADR 0040, invariant 1)."""

    symbol: str
    side: Side


def check_same_account_hedging(
    *,
    intent: TradeIntent,
    positions: Iterable[PositionState] | None,
    resting_orders: Iterable[RestingOpening] | None,
    unsettled_entries: Sequence[UUID] | None,
    settings: ComplianceSettings,
    instruments: Instruments = EXACT_NAMES,
) -> CheckResult:
    """Ouverture opposée sur le même instrument dans le même compte : refusée, toujours (ADR 0040, invariants 1 et 3).

    Trois lectures du compte : positions, ordres en attente, entrées signées sans issue réconciliée (``UNKNOWN``
    compris). Une entrée sans issue refuse quel que soit son sens : elle a pu ouvrir une position encore invisible, et
    cette règle ne connaît ni son symbole ni son sens. C'est plus strict que l'invariant 1, qui ne vise que le même
    symbole en sens opposé, et cohérent avec ``ENTRY_UNSETTLED`` du Risk Engine. Une lecture absente refuse."""
    del settings  # aucun réglage ne désactive cette règle
    refusal = _hedging_refusal(intent, positions, resting_orders, unsettled_entries, instruments)
    return _ok(RULE_SAME_ACCOUNT_HEDGING) if refusal is None else _no(RULE_SAME_ACCOUNT_HEDGING, refusal)


def _hedging_refusal(
    intent: TradeIntent,
    positions: Iterable[PositionState] | None,
    resting_orders: Iterable[RestingOpening] | None,
    unsettled_entries: Sequence[UUID] | None,
    instruments: Instruments,
) -> str | None:
    """Le premier motif de refus, dans l'ordre des lectures ; ``None`` : aucune ouverture opposée connue."""
    if positions is None or resting_orders is None or unsettled_entries is None:
        missing = [
            what
            for what, reading in (
                ("positions", positions),
                ("ordres en attente", resting_orders),
                ("entrées signées sans issue", unsettled_entries),
            )
            if reading is None
        ]
        return f"{missing[0]} du compte indisponibles"

    def opposite(symbol: str, side: Side) -> bool:
        held, asked = (intent.account_ref, symbol), (intent.account_ref, intent.symbol)
        return side is not intent.side and linked(instruments, held, asked) is not False

    found = (
        (any(opposite(p.symbol, p.side) for p in positions), "position opposée"),
        (any(opposite(o.symbol, o.side) for o in resting_orders), "ordre en attente opposé"),
        (bool(unsettled_entries), "entrée signée sans issue, de sens inconnu,"),
    )
    return next((f"{what} dans le même compte" for hit, what in found if hit), None)
