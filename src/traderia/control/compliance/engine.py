"""Compliance Engine (jalon 1.6, incrément 2) : évaluation déterministe d'une intention déjà approuvée par le Risk
Engine, sans IA, refus par défaut.

L'appelant assemble un ``ComplianceContext`` immuable ; le moteur lit seulement le budget de requêtes par le port de
lecture (aucune réservation). Toutes les règles sont évaluées et rapportées ; une pièce absente donne le refus de sa
règle ; une exception dans une règle donne un refus journalisé. Seul le budget de requêtes diffère l'intention
(``DELAYED``) ; un budget inconnu la diffère aussi, jamais ne la laisse passer ; un refus l'emporte sur un report.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from traderia.control.compliance import rules
from traderia.control.compliance.instruments import EXACT_NAMES, Instruments
from traderia.control.compliance.ports import BudgetAvailability, BudgetAvailabilityPort
from traderia.control.compliance.rules import ComplianceSettings, IntentFootprint, RestingOpening
from traderia.core.contracts import (
    CheckResult,
    ComplianceDecision,
    ComplianceStatus,
    PositionState,
    RateLimitPolicy,
    RequestCategory,
    RiskDecision,
    SymbolSpec,
    Tick,
    TradeIntent,
)
from traderia.core.ids import uuid7
from traderia.observability.logging import get_logger

DEFAULT_SETTINGS: Final = ComplianceSettings()  # immuable : partagé sans risque
WARNING_PREFIX: Final = "avertissement"

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ComplianceContext:
    """Instantané immuable assemblé par l'appelant ; ``None`` signifie « indisponible », donc refus."""

    now: datetime
    policy: RateLimitPolicy
    risk_decision: RiskDecision | None
    spec: SymbolSpec | None
    tick: Tick | None
    recent_intents: tuple[IntentFootprint, ...] | None
    positions: tuple[PositionState, ...] | None  # positions du compte de l'intention
    resting_orders: tuple[RestingOpening, ...] | None  # ordres en attente du même compte, lus avant ses positions
    unsettled_entries: tuple[UUID, ...] | None  # entrées signées du même compte sans issue réconciliée
    other_accounts: Mapping[str, tuple[PositionState, ...]] | None
    settings: ComplianceSettings = DEFAULT_SETTINGS
    instruments: Instruments = EXACT_NAMES  # le jugement des entrées donne toujours la déclaration des comptes


def _unavailable(rule_id: str, what: str) -> CheckResult:
    return CheckResult(rule_id=rule_id, passed=False, detail=f"{what} indisponible")


def _run(rule_id: str, rule: Callable[[], CheckResult]) -> CheckResult:
    try:
        return rule()
    except Exception as error:  # journalisée et transformée en refus, jamais avalée
        _log.error("compliance_rule_error", rule_id=rule_id, error_type=type(error).__name__)
        return CheckResult(rule_id=rule_id, passed=False, detail=f"exception {type(error).__name__} : refus")


class ComplianceEngine:
    def __init__(self, *, budget: BudgetAvailabilityPort, decision_id_factory: Callable[[], UUID] = uuid7) -> None:
        self._budget = budget
        self._decision_id = decision_id_factory

    def evaluate(self, intent: TradeIntent, ctx: ComplianceContext) -> ComplianceDecision:
        checks = [*self._intent_checks(intent, ctx), *self._instrument_checks(intent, ctx)]
        rate, not_before = rules.check_rate(
            availability=self._availability(intent, ctx), now=ctx.now, settings=ctx.settings
        )
        checks.append(rate)
        failed = [check.rule_id for check in checks if not check.passed]
        if any(rule_id not in rules.DELAYING_RULE_IDS for rule_id in failed):
            status, not_before = ComplianceStatus.REJECTED, None
        elif failed:
            status = ComplianceStatus.DELAYED
        else:
            status, not_before = ComplianceStatus.ALLOWED, None
        decision = ComplianceDecision(
            decision_id=self._decision_id(),
            intent_id=intent.intent_id,
            decided_at=ctx.now,
            status=status,
            not_before=not_before,
            checks=tuple(checks),
        )
        _log.info(
            "compliance_decision",
            decision_id=str(decision.decision_id),
            intent_id=str(intent.intent_id),
            status=status.value,
            failed_rules=failed,
            warnings=[c.rule_id for c in checks if c.passed and c.detail.startswith(WARNING_PREFIX)],
            not_before=not_before.isoformat() if not_before is not None else None,
        )
        return decision

    def _availability(self, intent: TradeIntent, ctx: ComplianceContext) -> BudgetAvailability | None:
        try:
            return self._budget.availability(intent.account_ref, RequestCategory.TRADE, ctx.now)
        except Exception as error:  # budget illisible : traité comme inconnu, donc report, et journalisé
            _log.error("compliance_budget_error", error_type=type(error).__name__)
            return None

    @staticmethod
    def _intent_checks(intent: TradeIntent, ctx: ComplianceContext) -> list[CheckResult]:
        return [
            _run(
                rules.RULE_RISK_DECISION,
                lambda: rules.check_risk_decision(intent=intent, decision=ctx.risk_decision),
            ),
            _run(rules.RULE_INTENT_WINDOW, lambda: rules.check_intent_window(intent=intent, now=ctx.now)),
            _run(
                rules.RULE_INSTRUMENT,
                lambda: rules.check_instrument(
                    intent=intent,
                    positions=ctx.positions,
                    resting_orders=ctx.resting_orders,
                    instruments=ctx.instruments,
                ),
            ),
            _run(
                rules.RULE_DUPLICATE,
                lambda: rules.check_duplicate(
                    intent=intent,
                    recent=ctx.recent_intents,
                    now=ctx.now,
                    policy=ctx.policy,
                    instruments=ctx.instruments,
                ),
            ),
            _run(
                rules.RULE_AVERAGING_DOWN,
                lambda: rules.check_averaging_down(intent=intent, positions=ctx.positions, instruments=ctx.instruments),
            ),
            _run(
                rules.RULE_SAME_ACCOUNT_HEDGING,
                lambda: rules.check_same_account_hedging(
                    intent=intent,
                    positions=ctx.positions,
                    resting_orders=ctx.resting_orders,
                    unsettled_entries=ctx.unsettled_entries,
                    settings=ctx.settings,
                    instruments=ctx.instruments,
                ),
            ),
            _run(
                rules.RULE_INTER_ACCOUNT,
                lambda: rules.check_inter_account_opposite(
                    intent=intent,
                    other_accounts=ctx.other_accounts,
                    mode=intent.mode,
                    policy=ctx.policy,
                    instruments=ctx.instruments,
                ),
            ),
            _run(
                rules.RULE_INTER_AVERAGING,
                lambda: rules.check_inter_account_averaging_down(
                    intent=intent,
                    other_accounts=ctx.other_accounts,
                    mode=intent.mode,
                    instruments=ctx.instruments,
                ),
            ),
        ]

    @staticmethod
    def _instrument_checks(intent: TradeIntent, ctx: ComplianceContext) -> list[CheckResult]:
        spec = ctx.spec
        if spec is None:
            return [
                _unavailable(rule_id, "caractéristiques du symbole")
                for rule_id in (rules.RULE_TRADE_MODE, rules.RULE_STOPS_LEVEL, rules.RULE_FILLING, rules.RULE_VOLUME)
            ]
        decision = ctx.risk_decision
        volume = decision.volume_lots if decision is not None else None
        return [
            _run(rules.RULE_TRADE_MODE, lambda: rules.check_trade_mode(spec=spec, side=intent.side)),
            _run(rules.RULE_STOPS_LEVEL, lambda: rules.check_stops_level(intent=intent, spec=spec, tick=ctx.tick)),
            _run(rules.RULE_FILLING, lambda: rules.check_filling(intent=intent, spec=spec)),
            _unavailable(rules.RULE_VOLUME, "volume approuvé")
            if volume is None
            else _run(rules.RULE_VOLUME, lambda: rules.check_volume(volume_lots=volume, spec=spec)),
        ]
