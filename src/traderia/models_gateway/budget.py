"""Grand livre des budgets d'IA : réservation atomique avant l'appel, régularisation ensuite (ADR 0037 § 4).

Garanties de l'interface ``BudgetLedger`` (toute implémentation, en mémoire ou persistante) :

1. ``reserve`` vérifie **tous** les plafonds visés et réserve le montant en une seule opération atomique : aucun
   intervalle entre la vérification et l'écriture, donc N appels concurrents ne dépassent jamais un plafond.
2. Un plafond porte sur l'engagé (consommé + réservé), tous modèles et fournisseurs confondus.
3. ``settle`` impute le coût constaté et libère le reste ; une réservation n'est régularisée qu'une fois. Une
   tentative non facturée coûte 0 ; une facturation incertaine impute la réservation entière.
4. Les jours sont des jours UTC de l'horloge injectée, fixés à la réservation.
5. Les budgets du laboratoire sont enregistrés une fois (``ExperimentSpec.model_budget_usd``) et ne s'augmentent pas.
   Leur plafond porte sur toute la vie de l'expérience.
6. Le franchissement de 80 % d'un plafond émet une alerte, une fois par plafond.
7. Une clé sans plafond est refusée. Les plafonds journaliers sont ``caps.effective_caps(politique, autorisation)`` :
   la politique bornée par l'autorisation explicite du propriétaire, un plafond par rôle (le global par défaut) et
   par expérience configurée. Un plafond nul laisse passer un appel à coût nul (modèle factice ou local), sauf pour
   les clés ``shadow`` et ``lab``, où un plafond nul refuse tout.
8. ``durable`` dit si l'implémentation survit à un redémarrage. L'implémentation en mémoire ne survit pas ; elle se
   reconstruit depuis le journal des appels (``restore``). La version PostgreSQL viendra avec une migration réservée
   auprès de la coordination ; d'ici là, un service qui exige un grand livre durable refuse de démarrer.
9. Montant signé (ADR 0041 révisée, décision V17-k) : avec un ``SpendBound``, ``reserve`` refuse aussi, dans la même
   opération atomique, toute réservation qui porterait l'engagé du jour au-delà du montant quotidien signé ou du
   montant signé de l'enveloppe de l'appel. Le plafond effectif est le plus petit des deux, base et signature : un
   plafond relevé en base (rôle ``tia_ops``) ne relève jamais la dépense. Clé du refus : ``("signed", "global", jour)``
   ou ``("signed", enveloppe, jour)``.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from traderia.core.contracts.models import BUDGET_ALERT_FRACTION, Billing, ModelBudgetPolicy, ModelCallRecord

from .caps import ModelSpendAuthorization, cap_key, effective_caps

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
    request_id: UUID | None = None  # requête d'origine, consignée avec la réservation persistante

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
class SpendBound:
    """Montants signés qui bornent l'engagé du jour UTC de la réservation (ADR 0041 révisée) : le montant quotidien de
    l'autorisation, et celui de l'enveloppe de l'appel, partagé par les rôles qu'elle regroupe. Rendu par la porte
    signée à chaque appel payant, jamais conservé."""

    daily_usd: Decimal
    envelope: str
    envelope_usd: Decimal
    envelope_roles: tuple[str, ...]

    def __post_init__(self) -> None:
        for amount in (self.daily_usd, self.envelope_usd):
            if not amount.is_finite() or amount < 0:
                raise ValueError("un montant signé est un montant positif ou nul")
        if not self.envelope_roles:
            raise ValueError("une enveloppe signée regroupe au moins un rôle")

    def covers(self, reserved: SpendBound) -> bool:
        """Vrai si ces montants, relus à l'envoi, couvrent ceux de la réservation : même enveloppe, mêmes rôles, et
        chaque montant au moins égal. L'engagé vérifié sous les montants de la réservation tient alors sous ceux-ci."""
        return (
            self.envelope == reserved.envelope
            and self.envelope_roles == reserved.envelope_roles
            and self.daily_usd >= reserved.daily_usd
            and self.envelope_usd >= reserved.envelope_usd
        )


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
    cap: Decimal | None  # None : aucun plafond pour cette clé, donc refus
    committed: Decimal
    requested: Decimal

    @property
    def reason(self) -> str:
        if self.cap is None:
            return f"plafond {':'.join(self.key)} : aucun plafond configuré, refus"
        return f"plafond {':'.join(self.key)} : engagé {self.committed} + demandé {self.requested} > {self.cap}"


class BudgetLedger(Protocol):
    @property
    def durable(self) -> bool: ...

    def register_lab_experiment(self, lab_experiment_id: UUID, cap: Decimal) -> None: ...

    def reserve(
        self, reservation_id: UUID, scope: BudgetScope, amount: Decimal, bound: SpendBound | None = None
    ) -> ReservationRefused | None: ...

    def settle(self, reservation_id: UUID, actual: Decimal, billing: Billing = "BILLED") -> None: ...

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
    authorization: ModelSpendAuthorization  # explicite : aucun défaut du code ne relève un plafond
    on_alert: Callable[[BudgetAlert], None] | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)
    _accounts: dict[BudgetKey, _Account] = field(default_factory=dict, init=False, repr=False)
    _reservations: dict[UUID, _Reservation] = field(default_factory=dict, init=False, repr=False)
    _settled: set[UUID] = field(default_factory=set, init=False, repr=False)
    _lab_caps: dict[str, Decimal] = field(default_factory=dict, init=False, repr=False)
    _caps: dict[str, Decimal] = field(default_factory=dict, init=False, repr=False)

    def __post_init__(self) -> None:
        self._caps = effective_caps(self.policy, self.authorization)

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
        """Plafond d'une clé ; ``None`` = pas de plafond : la réservation est refusée."""
        if key[0] == "lab":
            return self._lab_caps.get(key[1])  # non enregistrée : refus
        return self._caps.get(cap_key(key))

    def reserve(
        self, reservation_id: UUID, scope: BudgetScope, amount: Decimal, bound: SpendBound | None = None
    ) -> ReservationRefused | None:
        if amount < 0:
            raise ValueError("réservation négative")
        keys = scope.budget_keys()
        alerts: list[BudgetAlert] = []
        with self._lock:
            if reservation_id in self._reservations or reservation_id in self._settled:
                raise ValueError("identifiant de réservation déjà utilisé")
            if bound is not None:  # sous le même verrou que l'écriture : aucun intervalle
                beyond = self._beyond_signed(scope, amount, bound)
                if beyond is not None:
                    return beyond
            for key in keys:
                cap = self.cap_for(key)
                account = self._accounts.get(key, _Account())
                if cap is None:  # clé sans plafond : refus (décision de la coordination du 2026-12-07)
                    return ReservationRefused(key=key, cap=None, committed=account.committed, requested=amount)
                if account.committed + amount > cap or (cap == 0 and key[0] in {"shadow", "lab"}):
                    return ReservationRefused(key=key, cap=cap, committed=account.committed, requested=amount)
            for key in keys:
                account = self._accounts.setdefault(key, _Account())
                account.reserved += amount
                alerts.extend(self._check_alert(key, account))
            self._reservations[reservation_id] = _Reservation(keys=keys, amount=amount)
        self._emit(alerts)
        return None

    def _beyond_signed(self, scope: BudgetScope, amount: Decimal, bound: SpendBound) -> ReservationRefused | None:
        """Refus si l'engagé du jour, plus la réservation, dépasse un montant signé. Appelé sous le verrou."""
        day = scope.day.isoformat()
        total = self._committed_unlocked(("global", day))
        if total + amount > bound.daily_usd:
            return ReservationRefused(
                key=("signed", "global", day), cap=bound.daily_usd, committed=total, requested=amount
            )
        envelope_key: BudgetKey = ("signed", bound.envelope, day)
        if scope.role not in bound.envelope_roles:  # appel hors de l'enveloppe signée : refus, rien n'est réservé
            return ReservationRefused(key=envelope_key, cap=bound.envelope_usd, committed=ZERO, requested=amount)
        used = sum((self._committed_unlocked(("role", role, day)) for role in bound.envelope_roles), ZERO)
        if used + amount > bound.envelope_usd:
            return ReservationRefused(key=envelope_key, cap=bound.envelope_usd, committed=used, requested=amount)
        return None

    def _committed_unlocked(self, key: BudgetKey) -> Decimal:
        account = self._accounts.get(key)
        return account.committed if account else ZERO

    def settle(self, reservation_id: UUID, actual: Decimal, billing: Billing = "BILLED") -> None:
        if actual < 0:
            raise ValueError("coût négatif")
        if billing == "NOT_BILLED" and actual != 0:
            raise ValueError("une tentative non facturée ne coûte rien")
        alerts: list[BudgetAlert] = []
        with self._lock:
            reservation = self._reservations.get(reservation_id)
            if reservation is None:
                if reservation_id in self._settled:
                    raise ValueError("réservation déjà régularisée")
                raise ValueError("réservation inconnue")
            if billing == "UNCERTAIN" and actual != reservation.amount:
                raise ValueError("une facturation incertaine impute la réservation entière")
            del self._reservations[reservation_id]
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
