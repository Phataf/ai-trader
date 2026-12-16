"""Relevé de tarifs daté d'un fournisseur distant : sans relevé valable, aucun appel payant.

Le registre (contrat figé) porte un prix, mais ni sa date ni sa source. Ce relevé les ajoute sans changer le contrat :
il cite les pages officielles lues, le jour de lecture et une durée de validité. La passerelle refuse un modèle distant
absent du relevé, un relevé périmé ou daté dans le futur, et un prix du registre **inférieur** au relevé. Un prix plus
élevé est admis : la réservation reste un majorant.

Paliers : certains modèles coûtent plus cher au-delà d'une taille de requête. Le palier exigé est celui que permet
``max_context_tokens`` du registre, limite que la passerelle contrôle avant toute réservation.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from traderia.config.loading import load_yaml_model
from traderia.core.contracts.base import PositiveDecimal, ShortText
from traderia.core.contracts.models import ModelRegistryEntry

MAX_TARIFF_VALIDITY_CALENDAR_DAYS: Final = 30


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class TariffTier(_Frozen):
    """Prix en USD par million de jetons. ``max_prompt_tokens`` compte tous les jetons d'entrée, cache compris."""

    max_prompt_tokens: Annotated[int, Field(gt=0)] | None  # None : sans limite de taille
    input: PositiveDecimal
    output: PositiveDecimal
    cache_write_5m: PositiveDecimal
    cache_write_1h: PositiveDecimal
    cache_read: PositiveDecimal


class ModelTariff(_Frozen):
    provider_model_id: Annotated[str, Field(min_length=1, max_length=120)]
    tiers: Annotated[tuple[TariffTier, ...], Field(min_length=1)]
    training_data_cutoff: date  # dernier jour du mois déclaré par le fournisseur
    not_retired_before: date

    @model_validator(mode="after")
    def _coherence(self) -> ModelTariff:
        limits = [t.max_prompt_tokens for t in self.tiers]
        bounded = [limit for limit in limits[:-1] if limit is not None]
        if limits[-1] is not None or len(bounded) != len(limits) - 1 or bounded != sorted(set(bounded)):
            raise ValueError("paliers croissants, le dernier sans limite")
        return self

    def tier_for(self, prompt_tokens: int) -> TariffTier:
        return next(t for t in self.tiers if t.max_prompt_tokens is None or prompt_tokens <= t.max_prompt_tokens)


class TariffSheet(_Frozen):
    provider: Annotated[str, Field(min_length=1, max_length=60)]
    read_on: date
    valid_calendar_days: Annotated[int, Field(ge=1, le=MAX_TARIFF_VALIDITY_CALENDAR_DAYS)]
    source_urls: Annotated[tuple[Annotated[str, Field(pattern=r"^https://")], ...], Field(min_length=1)]
    models: Annotated[tuple[ModelTariff, ...], Field(min_length=1)]
    note: ShortText = ""
    schema_version: Literal[1] = 1

    @model_validator(mode="after")
    def _coherence(self) -> TariffSheet:
        ids = [m.provider_model_id for m in self.models]
        if len(set(ids)) != len(ids):
            raise ValueError("modèle relevé deux fois")
        return self

    @property
    def last_valid_day(self) -> date:
        return self.read_on + timedelta(days=self.valid_calendar_days)

    def refusal(self, entry: ModelRegistryEntry, now: datetime) -> str | None:
        """Motif court du refus, ou ``None``. Les jours sont des jours UTC de l'horloge injectée."""
        today = now.date()
        tariff = next((m for m in self.models if m.provider_model_id == entry.provider_model_id), None)
        if entry.provider != self.provider or tariff is None:
            return "absent"
        if today < self.read_on:
            return "future"
        if today > self.last_valid_day:
            return "expired"
        tier = tariff.tier_for(entry.capabilities.max_context_tokens)
        cached = entry.price_cached_input_per_mtok_usd
        if (
            entry.price_input_per_mtok_usd < tier.input
            or entry.price_output_per_mtok_usd < tier.output
            or Decimal(0) < cached < tier.cache_read
        ):
            return "understated"
        return None


def load_tariffs(path: Path) -> TariffSheet:
    return load_yaml_model(path, TariffSheet)
