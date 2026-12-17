"""Grand livre des budgets d'IA persistant (PostgreSQL), sous le rôle ``tia_models`` (migration 0008).

Même port que ``InMemoryBudgetLedger`` et même suite de conformité ; différences voulues :

- **durable** : il survit à un redémarrage ; la reprise du bail impute en entier toute réservation pendante de la
  génération précédente (``UNCERTAIN``, raison ``RESTART``) ;
- **horloge** : le jour UTC d'une fenêtre est celui de l'horloge de la base, jamais celui de la passerelle
  (``BudgetScope.day`` ne sert qu'au diagnostic) ; ``committed`` lit le jour courant de la base ;
- **bail** : ``open`` prend le bail et sa génération, ``heartbeat`` le renouvelle ; un processus évincé reçoit un refus
  à la réservation (clé ``("lease", "fenced")``) et sa régularisation devient une observation tardive, qui ne fait
  jamais baisser l'engagé ;
- **plafonds** : le jeu effectif est écrit en base au déploiement (``record_caps``) ; le budget d'une expérience du
  laboratoire est lu dans ``lab.experiments``, jamais écrit par la passerelle ;
- **montant signé** (décision V17-k) : avec un ``SpendBound``, la réservation passe par
  ``tia.reserve_model_budget_signed``, qui borne l'engagé du jour par les montants signés dans la même transaction et
  sous les mêmes verrous, puis délègue à ``tia.reserve_model_budget``. Clé du refus : ``("signed", "global", jour)``
  ou ``("signed", enveloppe, jour)``, au jour UTC de la base.

Les montants passent en ``Decimal`` exact (colonnes ``numeric`` non bornées en échelle) ; aucun contenu n'est écrit.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Literal
from uuid import UUID

from sqlalchemy import Engine, text

from traderia.core.contracts.models import Billing
from traderia.core.ports import Clock

from .budget import BudgetAlert, BudgetKey, BudgetRegistrationError, BudgetScope, ReservationRefused, SpendBound
from .caps import AuthorizationReport, CapKey, cap_key, effective_caps, read_policy, verify_authorization
from .envelopes import ZERO_ENVELOPES, check_envelopes

FENCED_KEY: BudgetKey = ("lease", "fenced")
SettleOutcome = Literal["SETTLED", "FENCED"]


class LeaseNotHeldError(RuntimeError):
    """Opération sans bail ouvert, ou bail perdu."""


@dataclass
class PostgresBudgetLedger:
    engine: Engine  # connecté sous le rôle tia_models
    gateway_ref: str
    process_id: UUID
    clock: Clock
    on_alert: Callable[[BudgetAlert], None] | None = None
    _generation: int | None = field(default=None, init=False, repr=False)
    last_settlement: SettleOutcome | None = field(default=None, init=False, repr=False)

    @property
    def durable(self) -> bool:
        return True

    @property
    def generation(self) -> int | None:
        return self._generation

    def open(self) -> int:
        """Prend le bail (ou le reprend s'il est périmé) ; rend la génération."""
        with self.engine.begin() as connection:
            generation = connection.execute(
                text("SELECT tia.acquire_model_gateway_lease(:ref, :pid)"),
                {"ref": self.gateway_ref, "pid": self.process_id},
            ).scalar_one()
        self._generation = int(generation)
        return self._generation

    def heartbeat(self) -> None:
        with self.engine.begin() as connection:
            connection.execute(
                text("SELECT tia.heartbeat_model_gateway_lease(:ref, :pid, :gen)"),
                {"ref": self.gateway_ref, "pid": self.process_id, "gen": self._require_generation()},
            )

    def register_lab_experiment(self, lab_experiment_id: UUID, cap: Decimal) -> None:
        """Vérifie que le budget signé en base vaut ``cap`` ; la passerelle ne l'écrit jamais."""
        with self.engine.connect() as connection:
            stored = connection.execute(
                text("SELECT out_cap FROM tia.lab_model_budget(:id)"), {"id": lab_experiment_id}
            ).scalar_one()
        if stored is None:
            raise BudgetRegistrationError("expérience du laboratoire inconnue ou sans budget de modèles")
        if Decimal(stored) != cap:
            raise BudgetRegistrationError("le budget d'une expérience du laboratoire est fixé à son préenregistrement")

    def reserve(
        self, reservation_id: UUID, scope: BudgetScope, amount: Decimal, bound: SpendBound | None = None
    ) -> ReservationRefused | None:
        if amount < 0:
            raise ValueError("réservation négative")
        if scope.request_id is None:
            raise ValueError("réservation persistante : request_id requis")
        by_name: dict[CapKey, BudgetKey] = {cap_key(key): key for key in scope.budget_keys()}
        params: dict[str, object] = {
            "ref": self.gateway_ref,
            "pid": self.process_id,
            "gen": self._require_generation(),
            "rid": reservation_id,
            "cid": reservation_id,  # la passerelle réserve sous l'identifiant de la tentative
            "req": scope.request_id,
            "keys": sorted(by_name),
            "amount": amount,
            "wall": self.clock.now(),
        }
        statement = "SELECT * FROM tia.reserve_model_budget(:ref, :pid, :gen, :rid, :cid, :req, :keys, :amount, :wall)"
        if bound is not None:
            statement = (
                "SELECT * FROM tia.reserve_model_budget_signed(:ref, :pid, :gen, :rid, :cid, :req, :keys, :amount, "
                ":wall, :daily, :envelope, :roles)"
            )
            params |= {"daily": bound.daily_usd, "envelope": bound.envelope_usd, "roles": list(bound.envelope_roles)}
        with self.engine.begin() as connection:
            row = connection.execute(text(statement), params).one()
        reason, key, cap, committed, alert_keys, alert_caps, alert_committed = row
        if reason == "FENCED":
            return ReservationRefused(key=FENCED_KEY, cap=None, committed=Decimal(0), requested=amount)
        if reason == "SIGNED_EXCEEDED" and bound is not None:
            day = scope.day.isoformat()
            signed_key: BudgetKey = (
                ("signed", "global", day) if key == "signed:global" else ("signed", bound.envelope, day)
            )
            return ReservationRefused(
                key=signed_key, cap=Decimal(cap), committed=Decimal(committed or 0), requested=amount
            )
        if reason is not None:
            refused_key = by_name.get(str(key), (str(key),))
            return ReservationRefused(
                key=refused_key,
                cap=None if cap is None else Decimal(cap),
                committed=Decimal(committed or 0),
                requested=amount,
            )
        self._emit(by_name, alert_keys or [], alert_caps or [], alert_committed or [])
        return None

    def settle(self, reservation_id: UUID, actual: Decimal, billing: Billing = "BILLED") -> None:
        with self.engine.begin() as connection:
            outcome = connection.execute(
                text("SELECT tia.settle_model_budget(:ref, :pid, :gen, :rid, :billing, :actual)"),
                {
                    "ref": self.gateway_ref,
                    "pid": self.process_id,
                    "gen": self._require_generation(),
                    "rid": reservation_id,
                    "billing": billing,
                    "actual": actual,
                },
            ).scalar_one()
        self.last_settlement = "FENCED" if outcome == "FENCED" else "SETTLED"

    def committed(self, key: BudgetKey) -> Decimal:
        with self.engine.connect() as connection:
            value = connection.execute(text("SELECT tia.model_budget_committed(:k)"), {"k": cap_key(key)}).scalar_one()
        return Decimal(value)

    def _require_generation(self) -> int:
        if self._generation is None:
            raise LeaseNotHeldError("bail non ouvert : appeler open() avant toute réservation")
        return self._generation

    def _emit(
        self,
        by_name: Mapping[CapKey, BudgetKey],
        keys: list[str],
        caps: list[Decimal],
        committed: list[Decimal],
    ) -> None:
        if self.on_alert is None:
            return
        for name, cap, value in zip(keys, caps, committed, strict=True):
            self.on_alert(BudgetAlert(key=by_name[name], cap=Decimal(cap), committed=Decimal(value)))


def record_caps(
    engine: Engine,
    caps: Mapping[CapKey, Decimal],
    *,
    policy_version: int,
    policy_sha256: str,
    authorization_sha256: str,
) -> None:
    """Écrit un jeu complet de plafonds (rôle ``tia_ops``, au déploiement) ; il devient le jeu effectif."""
    keys = sorted(caps)
    with engine.begin() as connection:
        connection.execute(
            text("SELECT tia.record_model_budget_caps(:version, :policy, :authorization, :keys, :caps)"),
            {
                "version": policy_version,
                "policy": policy_sha256,
                "authorization": authorization_sha256,
                "keys": keys,
                "caps": [caps[k] for k in keys],
            },
        )


def last_authorization_sha256(engine: Engine) -> str | None:
    """Empreinte de l'autorisation du dernier jeu de plafonds écrit, ou ``None`` avant le premier déploiement."""
    with engine.connect() as connection:
        value = connection.execute(
            text("SELECT authorization_sha256 FROM tia.model_budget_caps ORDER BY set_at DESC LIMIT 1")
        ).scalar_one_or_none()
    return None if value is None else str(value)


def deploy_caps(engine: Engine, *, policy_path: Path, authorization_path: Path, clock: Clock) -> AuthorizationReport:
    """Déploiement des plafonds (rôle ``tia_ops``) après la vérification fermée de l'autorisation (phase 1).

    Une autorisation absente, illisible, non conforme, datée dans le futur ou positive est refusée **avant** toute
    écriture. Chaque fichier est lu une seule fois : le jeu écrit porte l'empreinte des octets analysés.

    Contre une base persistante (``traderia_dev``), seule la coordination l'exécute, après accord du propriétaire ; les
    tests n'utilisent que des bases jetables.
    """
    report = verify_authorization(authorization_path, clock=clock, previous_sha256=last_authorization_sha256(engine))
    policy, policy_sha256 = read_policy(policy_path)
    caps = effective_caps(policy, report.authorization)
    check_envelopes(caps, ZERO_ENVELOPES)  # avant toute écriture : aucune enveloppe n'est ouverte aujourd'hui
    record_caps(
        engine,
        caps,
        policy_version=policy.policy_version,
        policy_sha256=policy_sha256,
        authorization_sha256=report.sha256,
    )
    return report
