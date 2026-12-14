"""Deux enveloppes de budget d'IA, traders et laboratoire, sous le plafond global (orientation du propriétaire du
2026-12-13). Les deux montants valent 0.

Aucun contrat ne change : chaque appel porte déjà un rôle, et chaque rôle a un plafond journalier réservé en base. Il
suffit que chaque rôle appartienne à une seule enveloppe, que les plafonds d'une enveloppe n'excèdent pas son montant, et
que les deux enveloppes n'excèdent pas le global. Épuiser l'une ne peut alors plus bloquer l'autre.

Le contrôle porte sur les plafonds **effectifs**, donc après l'autorisation : un plafond global abaissé par elle
casserait l'isolation même si la politique est bien écrite. Tant que tout vaut 0, il passe et rien n'est dépensé.

Il n'est pas encore branché sur le déploiement des plafonds : ce branchement et le test par la réservation en base
demandent un accord et un créneau PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from traderia.core.contracts.models import ALL_ROLES

from .budget import BudgetScope
from .caps import CapKey

Envelope = Literal["TRADERS", "LAB"]
ENVELOPE_OF_ROLE: Final[Mapping[str, Envelope]] = {
    "NEWS_TRIAGE": "TRADERS",
    "MARKET_SCAN": "TRADERS",
    "TRADE_DECISION": "TRADERS",
    "POSITION_MANAGEMENT": "TRADERS",
    "PERIODIC_REVIEW": "TRADERS",
    "RESEARCH": "LAB",
    "EVALUATION": "LAB",
}
"""Un rôle absent d'ici (``CONVERSATION``) n'a pas d'enveloppe : son plafond doit être nul."""


class EnvelopeError(ValueError):
    """Les plafonds ne garantissent pas la séparation des budgets. Ne cite que des rôles et des montants."""


@dataclass(frozen=True, slots=True)
class BudgetEnvelopes:
    traders_daily_usd: Decimal = Decimal(0)
    lab_daily_usd: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        for amount in (self.traders_daily_usd, self.lab_daily_usd):
            if not amount.is_finite() or amount < 0:
                raise EnvelopeError("une enveloppe est un montant positif ou nul")

    def amount(self, envelope: Envelope) -> Decimal:
        return self.traders_daily_usd if envelope == "TRADERS" else self.lab_daily_usd


ZERO_ENVELOPES: Final = BudgetEnvelopes()


def check_envelopes(caps: Mapping[CapKey, Decimal], envelopes: BudgetEnvelopes) -> None:
    """Refuse un jeu de plafonds où une enveloppe pourrait entamer l'autre, ou le plafond global."""
    if envelopes.traders_daily_usd + envelopes.lab_daily_usd > caps["global"]:
        raise EnvelopeError("la somme des deux enveloppes dépasse le plafond global effectif")
    totals: dict[Envelope, Decimal] = {"TRADERS": Decimal(0), "LAB": Decimal(0)}
    for role in ALL_ROLES:
        cap = caps.get(f"role:{role}")
        if cap is None:
            raise EnvelopeError(f"rôle {role} sans plafond")
        envelope = ENVELOPE_OF_ROLE.get(role)
        if envelope is None:
            if cap > 0:
                raise EnvelopeError(f"rôle {role} hors enveloppe : son plafond doit être nul")
            continue
        totals[envelope] += cap
    for name, total in totals.items():
        if total > envelopes.amount(name):
            raise EnvelopeError(f"enveloppe {name} : plafonds de rôles {total} > {envelopes.amount(name)}")


def check_scope(scope: BudgetScope) -> Envelope:
    """Enveloppe d'un appel. Une expérience du laboratoire ne passe pas par un rôle de trader, ni l'inverse."""
    envelope = ENVELOPE_OF_ROLE.get(scope.role)
    if envelope is None:
        raise EnvelopeError(f"rôle {scope.role} hors enveloppe")
    if scope.lab_experiment_id is not None and envelope != "LAB":
        raise EnvelopeError("une expérience du laboratoire consomme le budget du laboratoire")
    if scope.experiment_id is not None and envelope != "TRADERS":
        raise EnvelopeError("une expérience de trading consomme le budget des traders")
    return envelope
