"""Trois enveloppes de budget d'IA, traders, laboratoire et commun, sous le plafond global (orientations du
propriétaire des 2026-12-13 et 2026-12-14). Les trois montants valent 0.

Aucun contrat ne change : chaque appel porte déjà un rôle, et chaque rôle a un plafond journalier réservé en base. Il
suffit que chaque rôle appartienne à une seule enveloppe, que ses plafonds n'excèdent pas le montant de l'enveloppe, et
que les enveloppes n'excèdent pas le global. Épuiser l'une ne peut alors plus bloquer les autres.

Le contrôle porte sur les plafonds **effectifs**, donc après l'autorisation : un plafond global abaissé par elle
casserait l'isolation même si la politique est bien écrite. Tant que tout vaut 0, il passe et rien n'est dépensé.

Deux branchements : ``deploy_caps`` contrôle les plafonds avant de les écrire, et la passerelle contrôle l'enveloppe de
chaque appel avant de réserver. Les montants restent une constante nulle du code : une valeur positive viendra d'une
autorisation signée (ADR 0041), jamais d'un simple fichier.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal, Protocol

from traderia.core.contracts.models import ALL_ROLES

from .budget import BudgetScope, SpendBound
from .caps import CapKey

Envelope = Literal["TRADERS", "LAB", "COMMON"]
ENVELOPE_OF_ROLE: Final[Mapping[str, Envelope]] = {
    "NEWS_TRIAGE": "COMMON",  # les mêmes faits servent à tous les traders
    "MARKET_SCAN": "TRADERS",
    "TRADE_DECISION": "TRADERS",
    "POSITION_MANAGEMENT": "TRADERS",
    "PERIODIC_REVIEW": "TRADERS",
    "RESEARCH": "LAB",
    "EVALUATION": "LAB",
    "CONVERSATION": "COMMON",
}
"""Un rôle absent d'ici n'a pas d'enveloppe : son plafond doit être nul et ses appels sont refusés."""


class EnvelopeError(ValueError):
    """Les plafonds ne garantissent pas la séparation des budgets. Ne cite que des rôles et des montants."""


@dataclass(frozen=True, slots=True)
class BudgetEnvelopes:
    traders_daily_usd: Decimal = Decimal(0)
    lab_daily_usd: Decimal = Decimal(0)
    common_daily_usd: Decimal = Decimal(0)

    def __post_init__(self) -> None:
        for amount in (self.traders_daily_usd, self.lab_daily_usd, self.common_daily_usd):
            if not amount.is_finite() or amount < 0:
                raise EnvelopeError("une enveloppe est un montant positif ou nul")

    def amount(self, envelope: Envelope) -> Decimal:
        return {
            "TRADERS": self.traders_daily_usd,
            "LAB": self.lab_daily_usd,
            "COMMON": self.common_daily_usd,
        }[envelope]

    @property
    def total(self) -> Decimal:
        return self.traders_daily_usd + self.lab_daily_usd + self.common_daily_usd


ZERO_ENVELOPES: Final = BudgetEnvelopes()


def check_envelopes(caps: Mapping[CapKey, Decimal], envelopes: BudgetEnvelopes) -> None:
    """Refuse un jeu de plafonds où une enveloppe pourrait entamer l'autre, ou le plafond global."""
    if envelopes.total > caps["global"]:
        raise EnvelopeError("la somme des enveloppes dépasse le plafond global effectif")
    totals: dict[Envelope, Decimal] = {"TRADERS": Decimal(0), "LAB": Decimal(0), "COMMON": Decimal(0)}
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


class EnvelopeAmounts(Protocol):
    """Montants par enveloppe : ``BudgetEnvelopes`` ou les enveloppes d'une autorisation signée."""

    def amount(self, envelope: Envelope) -> Decimal: ...


def signed_bound(envelopes: EnvelopeAmounts, *, daily_usd: Decimal, envelope: Envelope) -> SpendBound:
    """Montants signés d'un appel : le quotidien, puis l'enveloppe et les rôles qui la partagent (ordre de la table)."""
    roles = tuple(role for role, owner in ENVELOPE_OF_ROLE.items() if owner == envelope)
    return SpendBound(
        daily_usd=daily_usd, envelope=envelope, envelope_usd=envelopes.amount(envelope), envelope_roles=roles
    )
