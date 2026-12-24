"""Assemblage et signature des commandes d'ouverture (jalon 1.6, incrément 3, partie pure).

Une ``OrderCommand`` n'existe que pour une intention approuvée par le Risk Engine ET autorisée par le Compliance
Engine, avec des décisions fraîches de cette intention, pour le compte et le mode liés par la configuration. Elle vit
au plus ``command_ttl_seconds`` et jamais plus que son intention ; son commentaire dérive de ``command_id``
(réconciliation) ; elle est signée par la clé active du trousseau HMAC. Tout écart lève ``CommandRefusedError`` :
aucune commande, donc aucun ordre.

L'usage unique des décisions (une décision, une commande) et l'anti-rejeu sont dans ``control/issuance.py``, par
``storage/db/records.py`` (tables en ajout seul de la migration 0001).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final
from uuid import UUID

from pydantic import ValidationError

from traderia.control.keys import HmacKeyRing
from traderia.core.contracts import (
    AuditEvent,
    ComplianceDecision,
    ComplianceStatus,
    OrderCommand,
    OrderType,
    RiskDecision,
    RiskDecisionStatus,
    TradeIntent,
    TradingMode,
)
from traderia.core.ids import order_comment, uuid7
from traderia.core.safety import RealTradingLockedError, ensure_real_trading_unlocked

CLOCK_SKEW: Final = timedelta(seconds=2)
# Hypothèse nommée (docs/runbook/xm-facts.md) : un écart d'exécution de 20 points suffit sur les symboles pilotes
# sans refuser à tort les ordres. PROVISOIRE, à mesurer en démo avec la passerelle (jalon 1.7).
DEVIATION_HYPOTHESIS: Final = "H-XM-EXEC-DEVIATION"


class CommandRefusedError(Exception):
    """Aucune commande ne peut être émise pour cette intention. L'émetteur y note son motif et, si l'audit a réussi,
    l'événement écrit : la trace qui reste due reprend de là (``entry_proofs``)."""

    reason: str = "unknown"
    event: AuditEvent | None = None


@dataclass(frozen=True, slots=True)
class CommandSettings:
    """Réglages bornés. ``max_deviation_points`` est PROVISOIRE (hypothèse ``H-XM-EXEC-DEVIATION``), à mesurer en
    démo avec la passerelle (jalon 1.7)."""

    command_ttl_seconds: int = 30
    decision_max_age_seconds: int = 60  # aligné sur la proposition de l'ADR 0039
    max_deviation_points: int = 20  # PROVISOIRE : DEVIATION_HYPOTHESIS

    def __post_init__(self) -> None:
        bounds = {
            "command_ttl_seconds": (1, 300),
            "decision_max_age_seconds": (1, 300),
            "max_deviation_points": (0, 1000),
        }
        for name, (low, high) in bounds.items():
            value = getattr(self, name)
            if not low <= value <= high:
                raise ValueError(f"{name}={value} hors bornes [{low}, {high}]")


@dataclass(frozen=True, slots=True)
class AccountBinding:
    """Compte visé, tel que la configuration le lie au terminal (aucun numéro réel dans le code ni les tests)."""

    account_ref: str
    mode: TradingMode
    expected_login: int
    expected_server: str
    magic: int


def _check_target(intent: TradeIntent, binding: AccountBinding, now: datetime) -> None:
    if binding.account_ref != intent.account_ref:
        raise CommandRefusedError("compte lié différent du compte de l'intention")
    if binding.mode is not intent.mode:
        raise CommandRefusedError("mode lié différent du mode de l'intention")
    if intent.mode is TradingMode.REAL:
        try:
            ensure_real_trading_unlocked()
        except RealTradingLockedError as error:
            raise CommandRefusedError(f"mode réel verrouillé : {error}") from error
    if now >= intent.expires_at:
        raise CommandRefusedError("intention échue")


def _check_decisions(intent: TradeIntent, risk: RiskDecision, compliance: ComplianceDecision) -> None:
    if risk.intent_id != intent.intent_id:
        raise CommandRefusedError("décision de risque d'une autre intention")
    if risk.status is RiskDecisionStatus.REJECTED or risk.volume_lots is None:
        raise CommandRefusedError("intention refusée par le Risk Engine")
    if compliance.intent_id != intent.intent_id:
        raise CommandRefusedError("décision de conformité d'une autre intention")
    if compliance.status is ComplianceStatus.REJECTED:
        raise CommandRefusedError("intention refusée par le Compliance Engine")
    if compliance.status is ComplianceStatus.DELAYED:
        raise CommandRefusedError(f"intention différée jusqu'à {compliance.not_before}")


def _check_fresh(what: str, decided_at: datetime, now: datetime, max_age: timedelta) -> None:
    if decided_at > now + CLOCK_SKEW:
        raise CommandRefusedError(f"décision {what} datée dans le futur")
    if now - decided_at > max_age:
        raise CommandRefusedError(f"décision {what} périmée")


def assemble_order_command(
    *,
    intent: TradeIntent,
    risk: RiskDecision,
    compliance: ComplianceDecision,
    binding: AccountBinding,
    keyring: HmacKeyRing,
    now: datetime,
    settings: CommandSettings,
    command_id_factory: Callable[[], UUID] = uuid7,
) -> OrderCommand:
    _check_target(intent, binding, now)
    _check_decisions(intent, risk, compliance)
    max_age = timedelta(seconds=settings.decision_max_age_seconds)
    _check_fresh("de risque", risk.decided_at, now, max_age)
    _check_fresh("de conformité", compliance.decided_at, now, max_age)
    command_id = command_id_factory()
    pending = intent.order_type is not OrderType.MARKET
    try:
        command = OrderCommand(
            command_id=command_id,
            intent_id=intent.intent_id,
            risk_decision_id=risk.decision_id,
            compliance_decision_id=compliance.decision_id,
            created_at=now,
            expires_at=min(now + timedelta(seconds=settings.command_ttl_seconds), intent.expires_at),
            account_ref=binding.account_ref,
            mode=binding.mode,
            expected_login=binding.expected_login,
            expected_server=binding.expected_server,
            symbol=intent.symbol,
            side=intent.side,
            order_type=intent.order_type,
            volume_lots=risk.volume_lots,
            price=intent.entry_price if pending else None,
            stop_loss=intent.stop_loss,
            take_profit=intent.take_profit,
            pending_expires_at=intent.pending_expires_at if pending else None,
            max_deviation_points=settings.max_deviation_points,
            magic=binding.magic,
            comment=order_comment(command_id),
            key_id=keyring.active_key_id,
        )
    except ValidationError as error:
        raise CommandRefusedError(f"commande invalide : {error.error_count()} écart(s) au contrat") from error
    return keyring.sign(command)
