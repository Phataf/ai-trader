"""Réglages de la collecte (jalon 1.5 ; plan validé par le propriétaire le 2026-12-07).

Tout est configurable ; rien n'est codé en dur pour un symbole. Les valeurs par défaut sont les réglages initiaux
validés :

- univers progressif : phase pilote de 3 instruments, puis 6, puis 12 après validation de la consommation et de la
  qualité. La liste ordonnée des symboles (noms exacts relevés chez XM) est fournie par la découverte ou le classement
  dynamique ; seuls les ``N`` premiers de la phase active sont collectés ;
- fréquences de COLLECTE (ticks toutes les 15 s, barres M1 toutes les 60 s) : elles n'imposent rien à la future
  gestion des risques, qui lit le marché à sa propre fréquence ;
- historique initial : 30 jours de barres M1 et 7 jours de ticks, par lots bornés, **désactivé par défaut** : aucune
  collecte volumineuse avant la validation des protections de provenance et des migrations ;
- deux racines distinctes, l'une opérationnelle, l'autre de simulation, jamais l'une dans l'autre ;
- plancher d'espace libre vérifié avant chaque écriture.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from traderia.config.loading import read_yaml
from traderia.core.contracts.market import Timeframe
from traderia.core.provenance import EnvironmentKind

Phase = Literal["PILOT", "EXTENDED", "FULL"]
PHASE_SIZES: Final[dict[Phase, int]] = {"PILOT": 3, "EXTENDED": 6, "FULL": 12}
Stream = Literal["ticks", "bars-M1"]
STREAMS: Final[tuple[Stream, ...]] = ("ticks", "bars-M1")
STREAM_TIMEFRAME: Final[dict[Stream, Timeframe]] = {"bars-M1": "M1"}

_FROZEN = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)
PositiveSeconds = Annotated[int, Field(gt=0, le=86_400)]


class UniverseSettings(BaseModel):
    model_config = _FROZEN

    active_phase: Phase = "PILOT"
    symbols: tuple[Annotated[str, Field(min_length=1, max_length=32)], ...] = ()

    @model_validator(mode="after")
    def _distinct(self) -> UniverseSettings:
        if len(set(self.symbols)) != len(self.symbols):
            raise ValueError("univers : symbole en double")
        return self

    @property
    def active(self) -> tuple[str, ...]:
        """Symboles collectés : les premiers de la liste ordonnée, au plus la taille de la phase active."""
        return self.symbols[: PHASE_SIZES[self.active_phase]]


class PollSettings(BaseModel):
    """Relève courante. ``*_overlap_seconds`` : recouvrement relu à chaque relève (ticks tardifs, révisions)."""

    model_config = _FROZEN

    tick_poll_seconds: PositiveSeconds = 15
    bar_poll_seconds: PositiveSeconds = 60
    tick_lag_seconds: Annotated[int, Field(ge=0, le=60)] = 1
    bar_close_grace_seconds: Annotated[int, Field(ge=0, le=60)] = 2
    tick_overlap_seconds: Annotated[int, Field(ge=0, le=600)] = 5
    bar_overlap_seconds: Annotated[int, Field(ge=0, le=3600)] = 120
    live_window_seconds: PositiveSeconds = 300  # une lecture plus ancienne que cela est un rattrapage (BACKFILL)
    max_catchup_batches: Annotated[int, Field(gt=0, le=1000)] = 12  # lots par relève après une coupure


class BackfillSettings(BaseModel):
    model_config = _FROZEN

    enabled: bool = False  # aucune collecte volumineuse sans décision explicite
    bars_m1_days: Annotated[int, Field(ge=0, le=3650)] = 30
    ticks_days: Annotated[int, Field(ge=0, le=365)] = 7
    max_bar_batch_minutes: Annotated[int, Field(gt=0, le=100_000)] = 1440
    max_tick_batch_minutes: Annotated[int, Field(gt=0, le=1440)] = 60
    max_batches_per_run: Annotated[int, Field(gt=0, le=10_000)] = 4


class CollectionSettings(BaseModel):
    model_config = _FROZEN

    account_ref: Annotated[str, Field(pattern=r"^xm-demo-[a-z0-9][a-z0-9\-]*$", max_length=40)]
    operational_root: Path
    simulation_root: Path
    min_free_gb: Annotated[int, Field(gt=0, le=10_000)] = 20
    universe: UniverseSettings = UniverseSettings()
    poll: PollSettings = PollSettings()
    backfill: BackfillSettings = BackfillSettings()

    @model_validator(mode="after")
    def _separate_roots(self) -> CollectionSettings:
        operational, simulation = self.operational_root.resolve(), self.simulation_root.resolve()
        if (
            operational == simulation
            or operational.is_relative_to(simulation)
            or simulation.is_relative_to(operational)
        ):
            raise ValueError("racines opérationnelle et de simulation : distinctes, jamais l'une dans l'autre")
        return self

    def root_for(self, kind: EnvironmentKind) -> Path:
        return self.operational_root if kind is EnvironmentKind.OPERATIONAL else self.simulation_root

    @property
    def min_free_bytes(self) -> int:
        return self.min_free_gb * 1024**3

    def poll_interval(self, stream: Stream) -> timedelta:
        seconds = self.poll.tick_poll_seconds if stream == "ticks" else self.poll.bar_poll_seconds
        return timedelta(seconds=seconds)


def load_collection_settings(path: Path) -> CollectionSettings:
    return CollectionSettings.model_validate(read_yaml(path).get("collection"))
