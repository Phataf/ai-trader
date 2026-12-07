"""Budgets de consommation des sources : quotas par jour et par mois, intervalle minimal, coût d'abonnement.

Réservation atomique avant l'appel ; alerte à 80 %, coupure à 100 %. Un appel échoué reste compté : la source l'a
reçu. Les fenêtres sont le jour et le mois UTC de l'horloge injectée.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from traderia.core.contracts.sources import SourceDescriptor

ALERT_FRACTION = Decimal("0.8")


@dataclass(frozen=True, slots=True)
class SourceBudgetAlert:
    source_id: str
    window: str  # "day" ou "month"
    used: int
    quota: int


@dataclass(frozen=True, slots=True)
class SourceRefusal:
    source_id: str
    reason: str  # code stable : QUOTA_DAY, QUOTA_MONTH, MIN_INTERVAL, BILLING_NOT_BUDGETED, PAID_WITHOUT_BUDGET,
    # SUBSCRIPTIONS_CAP


@dataclass(slots=True)
class _Usage:
    day: str = ""
    day_count: int = 0
    month: str = ""
    month_count: int = 0
    last_call: datetime | None = None


class SourceBudget:
    """Compteurs en mémoire ; la version persistante suivra le même port (numéro de migration à attribuer)."""

    def __init__(
        self,
        *,
        subscriptions_cap_usd: Decimal = Decimal("0"),
        on_alert: Callable[[SourceBudgetAlert], None] | None = None,
    ) -> None:
        if subscriptions_cap_usd < 0:
            raise ValueError("plafond d'abonnements négatif")
        self._cap = subscriptions_cap_usd
        self._on_alert = on_alert
        self._lock = threading.Lock()
        self._usage: dict[str, _Usage] = {}

    def subscriptions_allowed(self, descriptors: list[SourceDescriptor]) -> SourceRefusal | None:
        """Refuse le démarrage d'une source active payante tant que le plafond est nul (0 USD tant que le propriétaire
        n'autorise rien). Une facturation à l'usage ou inconnue n'a pas de budget borné : elle est toujours refusée.
        Les abonnements actifs tiennent dans le plafond mensuel."""
        active = [d for d in descriptors if d.status == "ACTIVE"]
        for d in active:
            if d.billing in {"USAGE", "UNKNOWN"}:
                return SourceRefusal(d.source_id, "BILLING_NOT_BUDGETED")
            if d.paid and self._cap == 0:
                return SourceRefusal(d.source_id, "PAID_WITHOUT_BUDGET")
        total = sum((d.cost_monthly_usd for d in active), Decimal("0"))
        if total > self._cap:
            return SourceRefusal("*", "SUBSCRIPTIONS_CAP")
        return None

    def reserve(self, descriptor: SourceDescriptor, at: datetime) -> SourceRefusal | None:
        day, month = at.strftime("%Y-%m-%d"), at.strftime("%Y-%m")
        alerts: list[SourceBudgetAlert] = []
        with self._lock:
            usage = self._usage.setdefault(descriptor.source_id, _Usage())
            if usage.day != day:
                usage.day, usage.day_count = day, 0
            if usage.month != month:
                usage.month, usage.month_count = month, 0
            if usage.last_call is not None and at - usage.last_call < timedelta(
                seconds=descriptor.min_interval_seconds
            ):
                return SourceRefusal(descriptor.source_id, "MIN_INTERVAL")
            if descriptor.quota_per_day is not None and usage.day_count >= descriptor.quota_per_day:
                return SourceRefusal(descriptor.source_id, "QUOTA_DAY")
            if descriptor.quota_per_month is not None and usage.month_count >= descriptor.quota_per_month:
                return SourceRefusal(descriptor.source_id, "QUOTA_MONTH")
            usage.day_count += 1
            usage.month_count += 1
            usage.last_call = at
            for window, used, quota in (
                ("day", usage.day_count, descriptor.quota_per_day),
                ("month", usage.month_count, descriptor.quota_per_month),
            ):
                if quota and used == _alert_threshold(quota):
                    alerts.append(SourceBudgetAlert(descriptor.source_id, window, used, quota))
        if self._on_alert is not None:
            for alert in alerts:
                self._on_alert(alert)
        return None

    def used(self, source_id: str) -> tuple[int, int]:
        with self._lock:
            usage = self._usage.get(source_id, _Usage())
            return usage.day_count, usage.month_count


def _alert_threshold(quota: int) -> int:
    """Premier appel qui atteint 80 % du quota (au moins 1)."""
    threshold = (Decimal(quota) * ALERT_FRACTION).to_integral_value(rounding="ROUND_CEILING")
    return max(1, int(threshold))
