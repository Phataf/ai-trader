"""Limites du Compliance Engine (ADR 0024) : débits hiérarchiques, reconnexion, pratiques interdites.

Une requête au terminal respecte **toutes** les limites qui la concernent : système, VPS, terminal, compte, catégorie
et, s'il y a lieu, symbole. Le partage du budget global est statique : chaque niveau reçoit une part fixe telle que la
somme des parts ne dépasse jamais le niveau supérieur, quel que soit le nombre de terminaux réellement actifs ; un
terminal de plus que prévu est refusé au démarrage. Après un redémarrage ou une reconnexion, les seaux repartent vides
(aucune rafale de rattrapage).

Version 2 (ADR 0040 et amendement de l'ADR 0024, approuvés le 2026-12-14), une seule montée pour les deux :

- ``same_account_hedging`` devient une pratique interdite obligatoire ;
- **parts fixes** du gardien MQL5 et du connecteur, par compte, pour le trading et les lectures : leur somme ne dépasse
  jamais le plafond du compte. La part du gardien est toujours écrite, même nulle ;
- **réserve des sorties** dans la part du connecteur : les demandes ordinaires s'arrêtent avant, les sorties gardent
  tout. Ni nulle, ni égale au total.

Aucun plafond n'est relevé. Une configuration de version 1 est refusée, jamais complétée.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, ClassVar, Final, Literal

from pydantic import Field, model_validator

from .base import ContractModel, PositiveDecimal
from .enums import RequestCategory, TradingMode

REQUIRED_FORBIDDEN_PRACTICES: Final = frozenset(
    {
        "latency_arbitrage",
        "price_feed_delay_sniping",
        "quote_error_exploitation",
        "inter_account_hedging",
        "bonus_abuse",
        "martingale",
        "averaging_down",
        "same_account_hedging",  # ADR 0040, option A
    }
)
SHARED_CATEGORIES: Final = frozenset({RequestCategory.TRADE, RequestCategory.INFO})
"""Catégories où le gardien et le connecteur se partagent le compte, et où les sorties ont une réserve."""


class TokenBucket(ContractModel):
    """Seau à jetons : débit moyen, rafale et plafond par minute glissante."""

    per_second: PositiveDecimal
    burst: Annotated[int, Field(ge=1)]
    per_minute: Annotated[int, Field(ge=1)]

    @model_validator(mode="after")
    def _coherence(self) -> TokenBucket:
        if self.per_minute > self.per_second * 60:
            raise ValueError("per_minute ne peut dépasser per_second x 60")
        return self

    def fits_within(self, parent: TokenBucket, shares: int = 1) -> bool:
        """Vrai si ``shares`` seaux comme celui-ci tiennent ensemble dans ``parent``."""
        return (
            self.per_second * shares <= parent.per_second
            and self.burst * shares <= parent.burst
            and self.per_minute * shares <= parent.per_minute
        )


type CategoryLimits = dict[RequestCategory, TokenBucket]


class SenderShares(ContractModel):
    """Part fixe de chaque expéditeur, par minute et par compte. Chacun la tient seul, sans voir l'autre."""

    guardian: Annotated[int, Field(ge=0)]
    connector: Annotated[int, Field(ge=1)]


class ExitReserveShare(ContractModel):
    """Ce que les demandes ordinaires du connecteur laissent toujours aux sorties."""

    burst: Annotated[int, Field(ge=0)]
    per_minute: Annotated[int, Field(ge=1)]


class ReconnectPolicy(ContractModel):
    initial_seconds: Annotated[int, Field(ge=1)] = 1
    max_seconds: Annotated[int, Field(ge=1, le=3600)] = 300
    jitter_fraction: Annotated[Decimal, Field(ge=0, le=Decimal("0.5"))] = Decimal("0.25")
    max_in_10_minutes: Annotated[int, Field(ge=1, le=20)] = 5  # au-delà : pause et alerte

    @model_validator(mode="after")
    def _coherence(self) -> ReconnectPolicy:
        if self.max_seconds < self.initial_seconds:
            raise ValueError("max_seconds >= initial_seconds")
        return self


class RateLimitPolicy(ContractModel):
    """Configuration chargée depuis ``config/compliance.yaml`` ; toute modification exige une ADR et l'accord du
    propriétaire. Le contrat refuse une hiérarchie incohérente ou un partage qui dépasserait le plafond global."""

    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0040 et amendement de l'ADR 0024 : une seule montée

    max_vps: Annotated[int, Field(ge=1, le=4)] = 1
    max_terminals_per_vps: Annotated[int, Field(ge=1, le=10)]
    accounts_per_terminal: Literal[1] = 1  # ADR 0003 : un terminal par compte
    system: CategoryLimits
    per_vps: CategoryLimits
    per_terminal: CategoryLimits
    per_account: CategoryLimits
    per_symbol: CategoryLimits = Field(default_factory=dict)
    modification_min_interval_seconds_per_position: Annotated[int, Field(ge=1)] = 10
    price_polling_min_interval_seconds: Annotated[int, Field(ge=1)] = 1
    duplicate_intent_window_seconds: Annotated[int, Field(ge=1)] = 30
    buckets_start_empty_after_restart: Literal[True] = True
    reconnect: ReconnectPolicy = ReconnectPolicy()
    inter_account_opposite_positions: dict[TradingMode, Literal["warn", "reject"]]
    forbidden_practices: tuple[str, ...]
    policy_version: Literal[2]
    sender_shares: dict[RequestCategory, SenderShares]
    exit_reserves: dict[RequestCategory, ExitReserveShare]

    def connector_per_minute(self, category: RequestCategory) -> int:
        """Plafond par minute du connecteur pour un compte : sa part fixe, ou tout le compte hors part du gardien."""
        share = self.sender_shares.get(category)
        return self.per_account[category].per_minute if share is None else share.connector

    def ordinary_per_minute(self, category: RequestCategory) -> int:
        """Ce que les demandes ordinaires peuvent prendre : la part du connecteur moins la réserve des sorties."""
        reserve = self.exit_reserves.get(category)
        return self.connector_per_minute(category) - (0 if reserve is None else reserve.per_minute)

    @model_validator(mode="after")
    def _coherence(self) -> RateLimitPolicy:
        complete = set(RequestCategory)
        for name in ("system", "per_vps", "per_terminal", "per_account"):
            if set(getattr(self, name)) != complete:
                raise ValueError(f"{name} définit une limite pour chaque catégorie de requête")
        levels = (
            ("per_vps", self.per_vps, self.system, self.max_vps),
            ("per_terminal", self.per_terminal, self.per_vps, self.max_terminals_per_vps),
            ("per_account", self.per_account, self.per_terminal, self.accounts_per_terminal),
        )
        for name, child, parent, shares in levels:
            for category, bucket in child.items():
                if not bucket.fits_within(parent[category], shares):
                    raise ValueError(f"{name}.{category.value} : la somme des parts dépasse le niveau supérieur")
        for category, bucket in self.per_symbol.items():
            if not bucket.fits_within(self.per_account[category]):
                raise ValueError(f"per_symbol.{category.value} dépasse la limite du compte")
        min_interval = self.price_polling_min_interval_seconds
        poll = self.per_symbol.get(RequestCategory.PRICE_POLL)
        if poll is None or poll.per_second * min_interval > 1:
            raise ValueError("per_symbol.PRICE_POLL doit respecter l'intervalle minimal d'interrogation des prix")
        if self.inter_account_opposite_positions.get(TradingMode.REAL) != "reject":
            raise ValueError("en réel, les positions opposées entre comptes sont refusées (clause 67.4)")
        missing = REQUIRED_FORBIDDEN_PRACTICES - set(self.forbidden_practices)
        if missing:
            raise ValueError(f"pratiques interdites manquantes : {sorted(missing)}")
        self._check_shares()
        return self

    def _check_shares(self) -> None:
        if set(self.sender_shares) != SHARED_CATEGORIES or set(self.exit_reserves) != SHARED_CATEGORIES:
            raise ValueError("parts des expéditeurs et réserve des sorties : TRADE et INFO, et rien d'autre")
        for category in sorted(SHARED_CATEGORIES):
            account, share, reserve = (
                self.per_account[category],
                self.sender_shares[category],
                self.exit_reserves[category],
            )
            if share.guardian + share.connector > account.per_minute:
                raise ValueError(f"sender_shares.{category.value} : le gardien et le connecteur dépassent le compte")
            if reserve.per_minute >= share.connector:
                raise ValueError(f"exit_reserves.{category.value} : rien ne resterait aux demandes ordinaires")
            if reserve.burst >= min(account.burst, self.per_terminal[category].burst):
                raise ValueError(f"exit_reserves.{category.value} : la réserve prendrait toute la rafale")
