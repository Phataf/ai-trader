"""Risk Engine (jalon 1.6) : évaluation déterministe d'une intention d'entrée, refus par défaut, sans IA.

L'appelant assemble un ``RiskContext`` immuable (mandat vérifié, registre, symbole, prix, arrêt d'urgence, intégrité,
statut, calendrier, horloge injectée) ; le moteur ne lit ni base, ni courtier, ni horloge système. Toutes les règles
sont évaluées et rapportées ; une pièce absente donne le refus de sa règle ; une exception dans une règle donne un
refus journalisé, jamais avalé. Le dimensionnement ne s'applique qu'après toutes les règles, et ne relève jamais ni
le risque ni le volume.

Le contrat ``RiskDecision`` exige l'identité du mandat et une équité positive : sans registre (ou équité nulle), aucune
décision ne peut être construite et ``RiskInputUnavailableError`` est levée. Sans décision, aucune commande signée
n'existe : l'échec reste fermé.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Final

from traderia.control.risk import rules
from traderia.control.risk.rules import RiskSettings
from traderia.control.risk.sizing import (
    ACCEPTANCE_ACCOUNT,
    RULE_ACCEPTANCE_SCOPE,
    SizedEntry,
    SizingRequest,
    floor_to_step,
    size_acceptance,
    size_entry,
    sizing_capital,
    stop_distance,
)
from traderia.control.simulation import SimulationStatus
from traderia.core.contracts import (
    CalendarEvent,
    CheckResult,
    KillSwitchState,
    Mandate,
    MandateLedgerState,
    OrderType,
    RiskDecision,
    RiskDecisionStatus,
    Side,
    StrategyHorizon,
    SymbolSpec,
    Tick,
    TradeIntent,
    TradingMode,
)
from traderia.core.contracts.enums import Approach
from traderia.core.ids import uuid7
from traderia.core.provenance import EnvironmentKind
from traderia.core.status_journal import VerifiedStatus
from traderia.observability.logging import get_logger

RULE_LEDGER_CONSISTENCY: Final = "risk.ledger.consistency"
RULE_SIZING: Final = "risk.sizing"
ZERO: Final = Decimal("0")
DEFAULT_SETTINGS: Final = RiskSettings()  # immuable : partagé sans risque

_log = get_logger(__name__)


class RiskInputCode(StrEnum):
    """Pourquoi aucune décision n'est possible. Distinct de tout refus par une règle."""

    LEDGER_MISSING = "LEDGER_MISSING"
    EQUITY_NOT_POSITIVE = "EQUITY_NOT_POSITIVE"
    POSITIONS_MISSING = "POSITIONS_MISSING"
    POSITIONS_FOREIGN = "POSITIONS_FOREIGN"
    POSITIONS_STALE = "POSITIONS_STALE"
    POSITIONS_BLOCKED = "POSITIONS_BLOCKED"
    LISTS_AFTER_POSITIONS = "LISTS_AFTER_POSITIONS"
    LISTS_STALE = "LISTS_STALE"
    UNSETTLED_AFTER_START = "UNSETTLED_AFTER_START"
    UNSETTLED_READ_EARLY = "UNSETTLED_READ_EARLY"
    UNSETTLED_STALE = "UNSETTLED_STALE"
    ENTRY_UNSETTLED = "ENTRY_UNSETTLED"
    EXITS_DUE_AFTER_START = "EXITS_DUE_AFTER_START"
    EXITS_DUE_READ_EARLY = "EXITS_DUE_READ_EARLY"
    EXITS_DUE_STALE = "EXITS_DUE_STALE"
    EXIT_DUE = "EXIT_DUE"
    COST_UNKNOWN = "COST_UNKNOWN"
    MEASURES_STALE = "MEASURES_STALE"


class RiskInputUnavailableError(Exception):
    """Pièce sans laquelle le contrat ``RiskDecision`` ne peut être construit (registre absent, équité nulle)."""

    def __init__(self, code: RiskInputCode, message: str) -> None:
        super().__init__(f"{message} : aucune décision possible")
        self.code = code


@dataclass(frozen=True, slots=True)
class RiskContext:
    """Instantané immuable assemblé par l'appelant ; ``None`` signifie « indisponible », donc refus."""

    now: datetime
    mandate: Mandate | None
    mandate_sha256: str | None  # empreinte de l'enveloppe signée, journalisée avec la décision (question 6)
    ledger: MandateLedgerState | None
    spec: SymbolSpec | None
    tick: Tick | None
    environment: EnvironmentKind
    kill_switch: KillSwitchState | None
    integrity_allows_new_risk: bool | None
    integrity_checked_at: datetime | None
    strategy_status: VerifiedStatus | SimulationStatus | None
    registered_horizon: StrategyHorizon | None
    spread_reference_points: Decimal | None
    calendar_captured_at: datetime | None
    open_positions: int
    margin_per_lot: Decimal | None
    server_offset_seconds: int | None
    certificate_verified: bool = False
    calendar_events: tuple[CalendarEvent, ...] = ()
    last_loss_at: datetime | None = None
    cost_per_lot: Decimal = ZERO
    settings: RiskSettings = DEFAULT_SETTINGS


def _unavailable(rule_id: str, what: str) -> CheckResult:
    return CheckResult(rule_id=rule_id, passed=False, detail=f"{what} indisponible")


def _run(rule_id: str, rule: Callable[[], CheckResult]) -> CheckResult:
    try:
        return rule()
    except Exception as error:  # journalisée et transformée en refus, jamais avalée
        _log.error("risk_rule_error", rule_id=rule_id, error_type=type(error).__name__)
        return CheckResult(rule_id=rule_id, passed=False, detail=f"exception {type(error).__name__} : refus")


class RiskEngine:
    def __init__(self, *, decision_id_factory: Callable[[], object] = uuid7) -> None:
        self._decision_id = decision_id_factory

    def evaluate(self, intent: TradeIntent, ctx: RiskContext) -> RiskDecision:
        ledger = ctx.ledger
        if ledger is None:
            raise RiskInputUnavailableError(RiskInputCode.LEDGER_MISSING, "registre virtuel indisponible")
        if ledger.equity <= ZERO:
            raise RiskInputUnavailableError(RiskInputCode.EQUITY_NOT_POSITIVE, "équité du registre nulle ou négative")
        mandate = ctx.mandate
        checks = [*self._entry_checks(intent, ctx, ledger), self._consistency(intent, mandate, ledger)]
        sized: SizedEntry | None = None
        reduced = False
        if mandate is not None and all(check.passed for check in checks):
            outcome = self._size(intent, ctx, mandate, ledger)
            checks.append(outcome[0])
            sized, reduced = outcome[1], outcome[2]
        return self._decide(intent, ctx, ledger, checks, sized, reduced=reduced)

    # --- règles ---------------------------------------------------------------------------------------------------

    def _entry_checks(self, intent: TradeIntent, ctx: RiskContext, ledger: MandateLedgerState) -> list[CheckResult]:
        settings = ctx.settings
        now = ctx.now
        checks = [
            _run(rules.RULE_MANDATE_IN_FORCE, lambda: rules.check_mandate_in_force(mandate=ctx.mandate, now=now)),
            _run(rules.RULE_REAL_LOCKED, lambda: rules.check_real_lock(mode=intent.mode)),
            _run(
                rules.RULE_INTENT_WINDOW, lambda: rules.check_intent_window(intent=intent, now=now, settings=settings)
            ),
            _run(rules.RULE_KILL_SWITCH, lambda: rules.check_kill_switch(state=ctx.kill_switch)),
            _run(
                rules.RULE_INTEGRITY,
                lambda: rules.check_integrity(
                    allows_new_risk=ctx.integrity_allows_new_risk,
                    checked_at=ctx.integrity_checked_at,
                    now=now,
                    settings=settings,
                ),
            ),
            _run(
                rules.RULE_PRICE,
                lambda: rules.check_price(tick=ctx.tick, symbol=intent.symbol, now=now, settings=settings),
            ),
            self._provenance(intent, ctx),
        ]
        mandate = ctx.mandate
        if mandate is None:
            missing = [rule_id for rule_id in rules.ENTRY_RULE_IDS if rule_id not in {c.rule_id for c in checks}]
            return checks + [_unavailable(rule_id, "mandat") for rule_id in missing]
        return checks + self._mandate_checks(intent, ctx, mandate, ledger)

    def _provenance(self, intent: TradeIntent, ctx: RiskContext) -> CheckResult:
        tick = ctx.tick
        if tick is None:
            return _unavailable(rules.RULE_PROVENANCE, "prix")
        return _run(
            rules.RULE_PROVENANCE,
            lambda: rules.check_provenance(
                tick_origin=tick.data_origin,
                intent_origin=intent.data_origin,
                mode=intent.mode,
                environment=ctx.environment,
            ),
        )

    def _mandate_checks(
        self, intent: TradeIntent, ctx: RiskContext, mandate: Mandate, ledger: MandateLedgerState
    ) -> list[CheckResult]:
        limits = mandate.limits
        holding = mandate.holding
        settings = ctx.settings
        now = ctx.now
        source = intent.source
        checks = [
            _run(rules.RULE_ACCOUNT, lambda: rules.check_account(mandate=mandate, account_ref=intent.account_ref)),
            _run(rules.RULE_MODE, lambda: rules.check_mode(mandate=mandate, mode=intent.mode)),
            _run(rules.RULE_APPROACH, lambda: rules.check_approach(mandate=mandate, source=source)),
            _run(rules.RULE_SYMBOL, lambda: rules.check_symbol(mandate=mandate, spec=ctx.spec)),
            _run(
                rules.RULE_STATUS,
                lambda: rules.check_strategy_status(
                    status=ctx.strategy_status,
                    source=source,
                    mandate=mandate,
                    certificate_verified=ctx.certificate_verified,
                    intent_origin=intent.data_origin,
                    account_ref=intent.account_ref,
                ),
            ),
            _run(
                rules.RULE_HORIZON,
                lambda: rules.check_horizon(source=source, registered_horizon=ctx.registered_horizon, holding=holding),
            ),
            _run(
                rules.RULE_WEEKEND,
                lambda: rules.check_weekend(
                    horizon=source.horizon,
                    holding=holding,
                    now=now,
                    settings=settings,
                    server_offset_seconds=ctx.server_offset_seconds,
                ),
            ),
            self._spread(ctx, mandate),
            self._calendar(ctx, mandate),
            _run(rules.RULE_CAPITAL_FLOOR, lambda: rules.check_capital_floor(ledger=ledger, limits=limits)),
            _run(rules.RULE_LOSS_BUDGET, lambda: rules.check_loss_budget(ledger=ledger, budget=mandate.loss_budget)),
            _run(
                rules.RULE_MAX_POSITIONS,
                lambda: rules.check_positions(open_positions=ctx.open_positions, limits=limits, settings=settings),
            ),
            _run(rules.RULE_TRADES_PER_DAY, lambda: rules.check_trades_today(ledger=ledger, limits=limits)),
            _run(
                rules.RULE_LOSS_PAUSE,
                lambda: rules.check_loss_pause(ledger=ledger, limits=limits, last_loss_at=ctx.last_loss_at, now=now),
            ),
            _run(rules.RULE_OPEN_RISK, lambda: rules.check_open_risk(ledger=ledger, limits=limits)),
        ]
        return checks

    def _spread(self, ctx: RiskContext, mandate: Mandate) -> CheckResult:
        tick, spec = ctx.tick, ctx.spec
        if tick is None or spec is None:
            return _unavailable(rules.RULE_SPREAD, "prix ou caractéristiques du symbole")
        return _run(
            rules.RULE_SPREAD,
            lambda: rules.check_spread(
                tick=tick, spec=spec, reference_points=ctx.spread_reference_points, limits=mandate.limits
            ),
        )

    def _calendar(self, ctx: RiskContext, mandate: Mandate) -> CheckResult:
        spec = ctx.spec
        if spec is None:
            return _unavailable(rules.RULE_CALENDAR, "caractéristiques du symbole")
        return _run(
            rules.RULE_CALENDAR,
            lambda: rules.check_calendar(
                captured_at=ctx.calendar_captured_at,
                events=ctx.calendar_events,
                spec=spec,
                holding=mandate.holding,
                now=ctx.now,
                settings=ctx.settings,
            ),
        )

    @staticmethod
    def _consistency(intent: TradeIntent, mandate: Mandate | None, ledger: MandateLedgerState) -> CheckResult:
        if ledger.account_ref != intent.account_ref:
            detail = "registre d'un autre compte"
        elif mandate is not None and (ledger.mandate_id, ledger.mandate_version) != (
            mandate.mandate_id,
            mandate.version,
        ):
            detail = "registre d'un autre mandat ou d'une autre version"
        else:
            return CheckResult(rule_id=RULE_LEDGER_CONSISTENCY, passed=True)
        return CheckResult(rule_id=RULE_LEDGER_CONSISTENCY, passed=False, detail=detail)

    # --- dimensionnement ------------------------------------------------------------------------------------------

    @staticmethod
    def _entry_price(intent: TradeIntent, tick: Tick) -> Decimal:
        if intent.order_type is OrderType.MARKET or intent.entry_price is None:
            return tick.ask if intent.side is Side.BUY else tick.bid
        return intent.entry_price

    def _size(
        self, intent: TradeIntent, ctx: RiskContext, mandate: Mandate, ledger: MandateLedgerState
    ) -> tuple[CheckResult, SizedEntry | None, bool]:
        spec, tick = ctx.spec, ctx.tick
        if spec is None or tick is None:  # déjà refusé par les règles ; garde de typage
            return _unavailable(RULE_SIZING, "symbole ou prix"), None, False
        limits = mandate.limits
        requested = intent.requested_risk_fraction
        fraction = limits.risk_per_trade if requested is None else min(requested, limits.risk_per_trade)
        capital = min(
            sizing_capital(
                trading_capital=ledger.trading_capital, capital_reference=ledger.capital_reference, rules=mandate.sizing
            ),
            ledger.sizing_capital,
        )
        caps = [rules.open_risk_room(ledger=ledger, limits=limits), ledger.loss_budget_headroom]
        per_cycle = mandate.loss_budget.per_cycle_usd
        if per_cycle is not None:
            caps.append(per_cycle - rules.cycle_loss_consumed(ledger) - ledger.open_risk)
        risk_cap = min(cap for cap in caps if cap is not None)
        entry = self._entry_price(intent, tick)
        request = SizingRequest(
            spec=spec,
            side=intent.side,
            entry=entry,
            stop=intent.stop_loss,
            sizing_capital=capital,
            trading_capital=ledger.trading_capital,
            risk_fraction=fraction,
            max_margin_fraction=limits.max_margin_fraction,
            margin_used=ledger.margin_used,
            margin_per_lot=ctx.margin_per_lot if ctx.margin_per_lot is not None else ZERO,
            cost_per_lot=ctx.cost_per_lot,
            risk_cap=risk_cap,
        )
        if intent.source.approach is Approach.ACCEPTANCE_TEST:
            return self._size_acceptance(intent, request, requested=requested, limit=limits.risk_per_trade)
        result = size_entry(request)
        if not isinstance(result, SizedEntry):
            return CheckResult(rule_id=result.rule_id, passed=False, detail=result.detail), None, False
        distance = stop_distance(side=intent.side, entry=entry, stop=intent.stop_loss)
        nominal = ZERO
        if distance is not None:
            by_risk = capital * fraction / result.loss_per_lot
            nominal = floor_to_step(min(by_risk, spec.volume_max), spec.volume_step)
        reduced = (requested is not None and requested > limits.risk_per_trade) or result.volume_lots < nominal
        detail = f"{result.volume_lots} lots, risque {result.risk_amount}, marge {result.margin_required}"
        return CheckResult(rule_id=RULE_SIZING, passed=True, detail=detail), result, reduced

    @staticmethod
    def _size_acceptance(
        intent: TradeIntent, request: SizingRequest, *, requested: Decimal | None, limit: Decimal
    ) -> tuple[CheckResult, SizedEntry | None, bool]:
        """Règle T1 : ordre de recette au volume minimal du symbole, en démo et sur le terminal R seulement."""
        if intent.mode is not TradingMode.DEMO or intent.account_ref != ACCEPTANCE_ACCOUNT:
            detail = "ordre de recette hors du terminal R en démo : refus"
            return CheckResult(rule_id=RULE_ACCEPTANCE_SCOPE, passed=False, detail=detail), None, False
        result = size_acceptance(request)
        if not isinstance(result, SizedEntry):
            return CheckResult(rule_id=result.rule_id, passed=False, detail=result.detail), None, False
        detail = (
            f"{result.volume_lots} lots (minimum du symbole), risque {result.risk_amount}, "
            f"marge {result.margin_required}"
        )
        reduced = requested is not None and requested > limit
        return CheckResult(rule_id=RULE_SIZING, passed=True, detail=detail), result, reduced

    # --- décision -------------------------------------------------------------------------------------------------

    def _decide(
        self,
        intent: TradeIntent,
        ctx: RiskContext,
        ledger: MandateLedgerState,
        checks: list[CheckResult],
        sized: SizedEntry | None,
        *,
        reduced: bool,
    ) -> RiskDecision:
        mandate = ctx.mandate
        mandate_id = mandate.mandate_id if mandate is not None else ledger.mandate_id
        mandate_version = mandate.version if mandate is not None else ledger.mandate_version
        failed = [check.rule_id for check in checks if not check.passed]
        if sized is None or failed:
            status = RiskDecisionStatus.REJECTED
        else:
            status = RiskDecisionStatus.REDUCED if reduced else RiskDecisionStatus.APPROVED
        approved = status is not RiskDecisionStatus.REJECTED and sized is not None
        capital = sized.risk_amount if sized is not None else ZERO
        decision = RiskDecision.model_validate(
            {
                "decision_id": self._decision_id(),
                "intent_id": intent.intent_id,
                "decided_at": ctx.now,
                "status": status,
                "mandate_id": mandate_id,
                "mandate_version": mandate_version,
                "volume_lots": sized.volume_lots if approved and sized else None,
                "risk_amount": sized.risk_amount if approved and sized else None,
                "risk_fraction": self._fraction(capital, ctx, ledger) if approved else None,
                "margin_required": sized.margin_required if approved and sized else None,
                "ledger_equity_before": ledger.equity,
                "checks": tuple(checks),
            }
        )
        _log.info(
            "risk_decision",
            decision_id=str(decision.decision_id),
            intent_id=str(intent.intent_id),
            status=status.value,
            failed_rules=failed,
            mandate_id=mandate_id,
            mandate_version=mandate_version,
            mandate_sha256=ctx.mandate_sha256,
        )
        return decision

    @staticmethod
    def _fraction(risk_amount: Decimal, ctx: RiskContext, ledger: MandateLedgerState) -> Decimal:
        mandate = ctx.mandate
        base = ledger.sizing_capital
        if mandate is not None:
            base = min(
                base,
                sizing_capital(
                    trading_capital=ledger.trading_capital,
                    capital_reference=ledger.capital_reference,
                    rules=mandate.sizing,
                ),
            )
        return risk_amount / base
