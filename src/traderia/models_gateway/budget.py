"""Grand livre des budgets d'IA : réservation atomique avant l'appel, régularisation ensuite (ADR 0037 § 4).

Garanties de l'interface ``BudgetLedger`` (toute implémentation, en mémoire ou persistante) :

1. ``reserve`` vérifie **tous** les plafonds visés et réserve le montant en une seule opération atomique : aucun
   intervalle entre la vérification et l'écriture, donc N appels concurrents ne dépassent jamais un plafond.
2. Un plafond porte sur l'engagé (consommé + réservé), tous modèles et fournisseurs confondus.
3. ``settle`` impute le coût constaté et libère le reste ; une réservation n'est régularisée qu'une fois.
4. Les jours sont des jours UTC de l'horloge injectée, fixés à la réservation.
5. Les budgets du laboratoire sont enregistrés une fois (``ExperimentSpec.model_budget_usd``) et ne s'augmentent pas.
6. Le franchissement de 80 % d'un plafond émet une alerte, une fois par plafond.
7. ``durable`` dit si l'implémentation survit à un redémarrage. L'implémentation en mémoire ne survit pas ; elle se
   reconstruit depuis le journal des appels (``restore``). La version PostgreSQL viendra avec une migration réservée
   auprès de la coordination ; d'ici là, un service qui exige un grand livre durable refuse de démarrer.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from traderia.core.contracts.models import BUDGET_ALERT_FRACTION, ModelBudgetPolicy, ModelCallRecord

ZERO = Decimal("0")

BudgetKey = tuple[str, ...]
"""("global", jour), ("role", rôle, jour), ("experiment", id, jour), ("shadow", jour), ("lab", uuid)."""


@dataclass(frozen=True, slots=True)
class BudgetScope:
    """Ce qu'une réservation vise ; le grand livre en déduit les plafonds."""

    day: date
    role: str
    experiment_id: str | None = None
    lab_experiment_id: UUID | None = None
    shadow: bool = False

    def budget_keys(self) -> tuple[BudgetKey, ...]:
        d = self.day.isoformat()
        keys: list[BudgetKey] = [("global", d), ("role", self.role, d)]
        if self.experiment_id is not None:
            keys.append(("experiment", self.experiment_id, d))
        if self.lab_experiment_id is not None:
            keys.append(("lab", str(self.lab_experiment_id)))
        if self.shadow:
            keys.append(("shadow", d))
        return tuple(keys)


@dataclass(frozen=True, slots=True)
class BudgetAlert:
    key: BudgetKey
    cap: Decimal
    committed: Decimal

    @property
    def fraction(self) -> Decimal:
        return self.committed / self.cap


@dataclass(frozen=True, slots=True)
class ReservationRefused:
    key: BudgetKey
    cap: Decimal
    committed: Decimal
    requested: Decimal

    @property
    def reason(self) -> str:
        return f"plafond {':'.join(self.key)} : engagé {self.committed} + demandé {self.requested} > {self.cap}"


class BudgetLedger(Protocol):
    @property
    def durable(self) -> bool: ...

    def register_lab_experiment(self, lab_experiment_id: UUID, cap: Decimal) -> None: ...

    def reserve(self, reservation_id: UUID, scope: BudgetScope, amount: Decimal) -> ReservationRefused | None: ...

    def settle(self, reservation_id: UUID, actual: Decimal) -> None: ...

    def committed(self, key: BudgetKey) -> Decimal: ...


class BudgetRegistrationError(ValueError):
    """Budget d'une expérience du laboratoire déjà enregistré avec un autre montant : il ne s'augmente pas."""


@dataclass(slots=True)
class _Reservation:
    keys: tuple[BudgetKey, ...]
    amount: Decimal


@dataclass(slots=True)
class _Account:
    spent: Decimal = ZERO
    reserved: Decimal = ZERO
    alerted: bool = False

    @property
    def committed(self) -> Decimal:
        return self.spent + self.reserved


@dataclass
class InMemoryBudgetLedger:
    """Implémentation sûre entre fils d'exécution d'un même processus (verrou unique). Non durable."""

    policy: ModelBudgetPolicy
    on_alert: Callable[[BudgetAlert], None] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _accounts: dict[BudgetKey, _Account] = field(default_factory=dict, init=False, repr=False)
    _reservations: dict[UUID, _Reservation] = field(default_factory=dict, init=False, repr=False)
    _settled: set[UUID] = field(default_factory=set, init=False, repr=False)
    _lab_caps: dict[str, Decimal] = field(default_factory=dict, init=False, repr=False)

    @property
    def durable(self) -> bool:
        return False

    def register_lab_experiment(self, lab_experiment_id: UUID, cap: Decimal) -> None:
        if cap < 0:
            raise BudgetRegistrationError("budget négatif")
        key = str(lab_experiment_id)
        with self._lock:
            existing = self._lab_caps.get(key)
            if existing is not None and existing != cap:
                raise BudgetRegistrationError(
                    "le budget d'une expérience du laboratoire est fixé à son préenregistrement"
                )
            self._lab_caps[key] = cap

    def cap_for(self, key: BudgetKey) -> Decimal | None:
        """Plafond d'une clé ; ``None`` = pas de plafond propre (le plafond global s'applique toujours)."""
        kind = key[0]
        if kind == "global":
            return self.policy.global_daily_usd
        if kind == "role":
            return {str(role): cap for role, cap in self.policy.per_role_daily_usd.items()}.get(key[1])
        if kind == "experiment":
            return self.policy.per_experiment_daily_usd.get(key[1])
        if kind == "shadow":
            return self.policy.shadow_daily_usd
        if kind == "lab":
            return self._lab_caps.get(key[1], ZERO)  # non enregistrée : plafond nul, donc refus
        raise ValueError(f"clé de budget inconnue : {kind}")

    def reserve(self, reservation_id: UUID, scope: BudgetScope, amount: Decimal) -> ReservationRefused | None:
        if amount < 0:
            raise ValueError("réservation négative")
        keys = scope.budget_keys()
        alerts: list[BudgetAlert] = []
        with self._lock:
            if reservation_id in self._reservations or reservation_id in self._settled:
                raise ValueError("identifiant de réservation déjà utilisé")
            for key in keys:
                cap = self.cap_for(key)
                if cap is None:
                    continue
                account = self._accounts.get(key, _Account())
                if account.committed + amount > cap or (cap == 0 and key[0] in {"shadow", "lab"}):
                    return ReservationRefused(key=key, cap=cap, committed=account.committed, requested=amount)
            for key in keys:
                account = self._accounts.setdefault(key, _Account())
                account.reserved += amount
                alerts.extend(self._check_alert(key, account))
            self._reservations[reservation_id] = _Reservation(keys=keys, amount=amount)
        self._emit(alerts)
        return None

    def settle(self, reservation_id: UUID, actual: Decimal) -> None:
        if actual < 0:
            raise ValueError("coût négatif")
        alerts: list[BudgetAlert] = []
        with self._lock:
            reservation = self._reservations.pop(reservation_id, None)
            if reservation is None:
                if reservation_id in self._settled:
                    raise ValueError("réservation déjà régularisée")
                raise ValueError("réservation inconnue")
            self._settled.add(reservation_id)
            for key in reservation.keys:
                account = self._accounts[key]
                account.reserved -= reservation.amount
                account.spent += actual  # un dépassement est imputé tel quel, jamais masqué
                alerts.extend(self._check_alert(key, account))
        self._emit(alerts)

    def committed(self, key: BudgetKey) -> Decimal:
        with self._lock:
            account = self._accounts.get(key)
            return account.committed if account else ZERO

    def spent(self, key: BudgetKey) -> Decimal:
        with self._lock:
            account = self._accounts.get(key)
            return account.spent if account else ZERO

    def pending_reservations(self) -> int:
        with self._lock:
            return len(self._reservations)

    def restore(self, records: Iterable[ModelCallRecord]) -> None:
        """Reconstruit la consommation depuis le journal des appels persisté (après redémarrage). À appeler avant tout
        nouvel appel ; chaque tentative compte pour son coût imputé, au jour UTC de son début."""
        with self._lock:
            if self._reservations or self._accounts:
                raise ValueError("restauration sur un grand livre déjà utilisé")
            for record in records:
                scope = BudgetScope(
                    day=record.started_at.date(),
                    role=record.role,
                    experiment_id=record.experiment_id,
                    lab_experiment_id=record.lab_experiment_id,
                    shadow=record.shadow,
                )
                for key in scope.budget_keys():
                    account = self._accounts.setdefault(key, _Account())
                    account.spent += record.cost_usd
                self._settled.add(record.call_id)
            for key, account in self._accounts.items():
                cap = self.cap_for(key)
                if cap and account.committed >= cap * BUDGET_ALERT_FRACTION:
                    account.alerted = True  # déjà signalé avant le redémarrage

    def _check_alert(self, key: BudgetKey, account: _Account) -> list[BudgetAlert]:
        cap = self.cap_for(key)
        if cap is None or cap == 0 or account.alerted:
            return []
        if account.committed >= cap * BUDGET_ALERT_FRACTION:
            account.alerted = True
            return [BudgetAlert(key=key, cap=cap, committed=account.committed)]
        return []

    def _emit(self, alerts: list[BudgetAlert]) -> None:
        if self.on_alert is not None:
            for alert in alerts:
                self.on_alert(alert)
