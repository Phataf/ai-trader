"""Autorisation de dépense d'IA signée, premier mode (ADR 0041 révisée, décision n°7 du propriétaire), étape N7-1.

Contenu signé et contrôle **avant chaque appel payant**, sans mémoire d'un résultat précédent :

- le fichier d'autorisation est relu à chaque appel ; absent, illisible, non signé ou nul, il coupe ;
- la signature est vérifiée par un port injecté. Le vérificateur de l'enveloppe signée vient avec le contrat (N7-3) ;
  les tests utilisent des clés éphémères ;
- seule une clé ``aispend-*`` autorise ; une clé ``owner-*`` ne le peut jamais ;
- la période est demi-ouverte, tient dans un seul mois civil UTC et dure 30 jours au plus depuis l'émission ;
- installation, passerelle, rôle de base et empreinte de la politique doivent être ceux signés ;
- une horloge qui recule coupe ; un document signé dans le futur est refusé ;
- chaque appel consomme une seule enveloppe (traders, laboratoire, commun) : une enveloppe nulle ferme ses rôles.

Pas encore ici (N7-2) : registre en ajout seul, anti-rejeu par séquence, première autorisation de 7 jours au plus,
révocations, témoin hors du poste et arrêt à 26 h, cache du contrôle complet de 15 minutes. Jusque-là, le contrôle
complet est refait à chaque appel. Les montants réservés restent bornés par les plafonds du grand livre.

Aucun plafond du fournisseur n'est vérifié ici : le document porte l'**attestation** du propriétaire qu'il les a vus
bloquer, sur l'organisation et sur l'espace de travail, avec la recharge automatique coupée.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Annotated, Final, Literal, Protocol
from uuid import UUID

from pydantic import Field, model_validator

from traderia.config.loading import ConfigError
from traderia.core.contracts.base import ContractModel, NonNegativeDecimal, Sha256Hex, ShortText, UtcDatetime
from traderia.core.ports import Clock

from .budget import BudgetScope
from .envelopes import Envelope, EnvelopeError, check_scope

MAX_VALIDITY: Final = timedelta(days=30)
CAPS_SEEN_WITHIN: Final = timedelta(days=7)  # relevé des plafonds et de la recharge, avant la signature
REFUSAL_SEEN_WITHIN: Final = timedelta(days=90)  # refus réellement constaté chez le fournisseur
SPEND_KEY_PREFIX: Final = "aispend-"

CapLevel = Literal["ORGANIZATION", "WORKSPACE"]
Month = Annotated[str, Field(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]


def month_end(instant: datetime) -> datetime:
    """Premier instant du mois civil UTC suivant : borne exclue de toute autorisation commencée ce mois-ci."""
    moment = instant.astimezone(UTC)
    year, month = (moment.year + 1, 1) if moment.month == 12 else (moment.year, moment.month + 1)
    return datetime(year, month, 1, tzinfo=UTC)


class ProviderCapStatement(ContractModel):
    """Plafond réglé chez le fournisseur, relevé par le propriétaire, et refus qu'il a réellement constaté."""

    level: CapLevel
    amount_usd: NonNegativeDecimal
    period: Month  # mois civil UTC
    seen_on: date
    refusal_seen_on: date


class SpendEnvelopes(ContractModel):
    traders_daily_usd: NonNegativeDecimal
    lab_daily_usd: NonNegativeDecimal
    common_daily_usd: NonNegativeDecimal

    def amount(self, envelope: Envelope) -> NonNegativeDecimal:
        return {"TRADERS": self.traders_daily_usd, "LAB": self.lab_daily_usd, "COMMON": self.common_daily_usd}[envelope]


class SpendAuthorizationPayload(ContractModel):
    """Contenu signé par une clé ``aispend-*``. Emplacement du contrat définitif : à fixer avec N7-3."""

    document_id: UUID
    issued_at: UtcDatetime
    valid_from: UtcDatetime
    valid_until: UtcDatetime  # exclue
    daily_usd: NonNegativeDecimal
    envelopes: SpendEnvelopes
    deployment_id: UUID
    policy_sha256: Sha256Hex
    gateway_ref: Annotated[str, Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_.\-]+$")]
    base_role: Annotated[str, Field(pattern=r"^tia_[a-z_]{2,30}$")]
    sequence: Annotated[int, Field(ge=1)]
    provider_caps: Annotated[tuple[ProviderCapStatement, ...], Field(max_length=2)] = ()
    auto_reload_disabled: bool = False
    auto_reload_seen_on: date | None = None
    note: ShortText = ""

    @model_validator(mode="after")
    def _bounds(self) -> SpendAuthorizationPayload:
        if self.valid_from < self.issued_at:
            raise ValueError("période commencée avant l'émission")
        if self.valid_until <= self.valid_from:
            raise ValueError("période vide ou inversée")
        if self.valid_until - self.issued_at > MAX_VALIDITY:
            raise ValueError("plus de 30 jours depuis l'émission")
        if self.valid_until > month_end(self.valid_from):
            raise ValueError("autorisation à cheval sur deux mois civils UTC")
        envelopes = self.envelopes
        if envelopes.traders_daily_usd + envelopes.lab_daily_usd + envelopes.common_daily_usd > self.daily_usd:
            raise ValueError("les enveloppes dépassent le montant journalier")
        if self.daily_usd > 0:
            self._positive()
        return self

    def _positive(self) -> None:
        issued_on = self.issued_at.date()
        if not self.auto_reload_disabled or not _recent(self.auto_reload_seen_on, issued_on, CAPS_SEEN_WITHIN):
            raise ValueError("recharge automatique non constatée coupée dans les 7 jours avant la signature")
        caps = {c.level: c for c in self.provider_caps}
        if len(self.provider_caps) != 2 or set(caps) != {"ORGANIZATION", "WORKSPACE"}:
            raise ValueError("il faut un plafond de l'organisation et un de l'espace de travail")
        period = f"{self.valid_from:%Y-%m}"
        for statement in self.provider_caps:
            if statement.period != period or f"{statement.seen_on:%Y-%m}" != period:
                raise ValueError("plafond relevé pour un autre mois que la période autorisée")
            if not _recent(statement.seen_on, issued_on, CAPS_SEEN_WITHIN):
                raise ValueError("plafond relevé plus de 7 jours avant la signature, ou après")
            if not _recent(statement.refusal_seen_on, issued_on, REFUSAL_SEEN_WITHIN):
                raise ValueError("refus du plafond non constaté dans les 90 jours avant la signature")
        if caps["WORKSPACE"].amount_usd > caps["ORGANIZATION"].amount_usd:
            raise ValueError("plafond de l'espace de travail supérieur à celui de l'organisation")


def _recent(day: date | None, reference: date, window: timedelta) -> bool:
    return day is not None and reference - window <= day <= reference


class SpendRefusedError(Exception):
    """Dépense payante refusée. Le motif ne cite ni contenu signé, ni clé, ni chemin du coffre."""


@dataclass(frozen=True, slots=True)
class VerifiedAuthorization:
    key_id: str
    payload: SpendAuthorizationPayload


class AuthorizationVerifier(Protocol):
    def verify(self, raw: bytes) -> VerifiedAuthorization:
        """Vérifie la signature et le contenu, ou lève ``SpendRefusedError``. Ne garde rien d'un appel à l'autre."""
        ...


class SpendGate(Protocol):
    def admit(self, scope: BudgetScope) -> str | None:
        """Motif du refus d'un appel payant, ou ``None``. Appelé avant chaque réservation payante."""
        ...


class _ClosedSpendGate:
    def admit(self, scope: BudgetScope) -> str | None:
        return "aucune autorisation signée branchée : IA payante refusée"


CLOSED_SPEND_GATE: Final[SpendGate] = _ClosedSpendGate()


@dataclass(frozen=True, slots=True)
class SpendExpectations:
    """Ce que le document doit viser sur cette installation."""

    deployment_id: UUID
    gateway_ref: str
    base_role: str
    max_validity_calendar_days: int = 30  # la configuration ne peut que réduire

    def __post_init__(self) -> None:
        if not 1 <= self.max_validity_calendar_days <= MAX_VALIDITY.days:
            raise ConfigError("durée maximale d'une autorisation : de 1 à 30 jours")


class SignedSpendGate:
    def __init__(
        self,
        *,
        authorization_path: Path,
        policy_path: Path,
        verifier: AuthorizationVerifier,
        clock: Clock,
        expected: SpendExpectations,
    ) -> None:
        self._authorization = authorization_path
        self._policy = policy_path
        self._verifier = verifier
        self._clock = clock
        self._expected = expected
        self._latest: datetime | None = None  # en mémoire seulement ; le plancher durable vient avec N7-2

    def admit(self, scope: BudgetScope) -> str | None:
        try:
            self._check(scope)
        except SpendRefusedError as exc:
            return str(exc)
        return None

    def _check(self, scope: BudgetScope) -> None:
        now = self._clock.now()
        if self._latest is not None and now < self._latest:
            raise SpendRefusedError("horloge reculée : IA payante refusée")
        self._latest = now
        verified = self._verifier.verify(_read(self._authorization, "fichier d'autorisation"))
        if not verified.key_id.startswith(SPEND_KEY_PREFIX):
            raise SpendRefusedError("seule une clé de dépense peut autoriser")
        document, expected = verified.payload, self._expected
        if document.daily_usd <= 0:
            raise SpendRefusedError("autorisation nulle : IA payante coupée")
        # Défense en profondeur, hors de portée d'un test : le contenu signé exige déjà ``issued_at <= valid_from`` et
        # ``valid_until <= month_end(valid_from)``. Ces deux contrôles ne tiendraient seuls que si cette règle cédait.
        if document.issued_at > now:
            raise SpendRefusedError("autorisation signée dans le futur")
        if not document.valid_from <= now < min(document.valid_until, month_end(document.valid_from)):
            raise SpendRefusedError("hors de la période autorisée")
        if document.valid_until - document.issued_at > timedelta(days=expected.max_validity_calendar_days):
            raise SpendRefusedError("période plus longue que la durée configurée")
        targets = (document.deployment_id, document.gateway_ref, document.base_role)
        if targets != (expected.deployment_id, expected.gateway_ref, expected.base_role):
            raise SpendRefusedError("autorisation d'une autre installation, passerelle ou rôle de base")
        if hashlib.sha256(_read(self._policy, "politique de budgets")).hexdigest() != document.policy_sha256:
            raise SpendRefusedError("politique de budgets différente de celle signée")
        try:
            envelope = check_scope(scope)
        except EnvelopeError as exc:
            raise SpendRefusedError(str(exc)) from None
        if document.envelopes.amount(envelope) <= 0:
            raise SpendRefusedError(f"enveloppe {envelope} nulle")


def _read(path: Path, what: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        raise SpendRefusedError(f"{what} absent ou illisible : IA payante refusée") from None
