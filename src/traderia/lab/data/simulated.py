"""Générateur déterministe de barres ``SIMULATED`` : marche aléatoire log-normale à régimes de volatilité (chaîne de
Markov), avec fermeture de fin de semaine. Même générateur, même version, même graine et mêmes paramètres = mêmes
barres, à l'octet près une fois écrites.

Usage : tests du moteur et des contrôles, témoins, expériences de méthode (le laboratoire sait-il retrouver un régime
connu ?). Jamais une preuve : un jeu ``SIMULATED`` ne fonde ni une confirmation, ni une connaissance établie.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import (
    DataQualityReport,
    DatasetDescriptor,
    GeneratorSpec,
    dataset_content_digest,
    quality_verdict,
)
from traderia.core.contracts.market import Timeframe
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.storage.market import TIMEFRAMES

from .catalog import DatasetCatalog, LabDataError, snapshot_files, write_bar_snapshot
from .quality import CHECKER_VERSION, DEFAULT_THRESHOLDS, check_bars

GENERATOR_NAME: Final = "regime-gbm-bars"
GENERATOR_VERSION: Final = "1.0.0"
SUBSTEPS: Final = 4  # points par barre pour former ouverture, plus haut, plus bas et clôture
_YEAR_SECONDS: Final = 365.25 * 86400
_WEEK_SECONDS: Final = 7 * 86400
_FRIDAY_CLOSE: Final = 4 * 86400 + 21 * 3600  # vendredi 21 h UTC, en secondes depuis lundi 0 h
_SUNDAY_OPEN: Final = 6 * 86400 + 21 * 3600  # dimanche 21 h UTC


def simulated_price_source(seed: int) -> str:
    """Source de prix d'un jeu simulé : générateur et graine (segments scellés, ADR 0035 §2.5)."""
    return f"sim-{GENERATOR_NAME}-seed-{seed}"


class VolatilityRegime(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(pattern=r"^[a-z0-9][a-z0-9_.\-]+$")
    annual_volatility: float = Field(gt=0, le=5)
    annual_drift: float = Field(ge=-5, le=5, default=0.0)
    mean_duration_bars: int = Field(ge=1)


class SimulationParameters(BaseModel):
    """Paramètres du générateur ; ils entrent tels quels dans ``GeneratorSpec.parameters``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: str = Field(pattern=r"^[A-Za-z0-9._#\-]+$", max_length=32)
    timeframe: Timeframe
    start: datetime
    bars: int = Field(ge=2, le=5_000_000)
    initial_price: Decimal = Field(gt=0, allow_inf_nan=False)
    digits: int = Field(ge=0, le=8)
    spread_points: int = Field(ge=0)
    tick_volume: int = Field(ge=0, default=60)
    regimes: tuple[VolatilityRegime, ...] = Field(min_length=1)
    weekend_closure: bool = True

    @field_validator("start")
    @classmethod
    def _utc_aligned(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != timedelta(0):
            raise ValueError("début en UTC")
        return value


def _open_times(params: SimulationParameters) -> list[datetime]:
    step = int(TIMEFRAMES[params.timeframe].total_seconds())
    moment = int(params.start.timestamp())
    if moment % step:
        raise LabDataError("début non aligné sur l'unité de temps")
    times: list[datetime] = []
    while len(times) < params.bars:
        in_week = (moment - 4 * 86400) % _WEEK_SECONDS  # 1970-01-05 était un lundi
        closed = params.weekend_closure and _FRIDAY_CLOSE <= in_week < _SUNDAY_OPEN
        if not closed:
            times.append(datetime.fromtimestamp(moment, tz=UTC))
        moment += step
    return times


def generate_bars(params: SimulationParameters, *, seed: int, account_ref: str = "sim-lab") -> list[Bar]:
    """Barres simulées déterministes. Les prix sont arrondis à ``digits`` ; le plus haut et le plus bas sont pris
    parmi les points arrondis, ce qui garantit des barres cohérentes."""
    if not account_ref.startswith("sim-"):
        raise LabDataError("un jeu simulé est rangé sous une étiquette sim-… (jamais un compte)")
    rng = np.random.Generator(np.random.PCG64(seed))
    times = _open_times(params)
    dt = TIMEFRAMES[params.timeframe].total_seconds() / _YEAR_SECONDS / SUBSTEPS
    regimes = params.regimes
    state = 0
    quantum = Decimal(1).scaleb(-params.digits)
    price = math.log(float(params.initial_price))
    bars = []
    for moment in times:
        regime = regimes[state]
        sigma, mu = regime.annual_volatility, regime.annual_drift
        shocks = rng.standard_normal(SUBSTEPS)
        path = [price]
        for shock in shocks.tolist():
            price += (mu - 0.5 * sigma * sigma) * dt + sigma * math.sqrt(dt) * shock
            path.append(price)
        points = [Decimal(repr(math.exp(p))).quantize(quantum) for p in path]
        if min(points) <= 0:
            raise LabDataError("prix simulé nul : augmentez digits ou le prix initial")
        bars.append(
            Bar(
                account_ref=account_ref,
                symbol=params.symbol,
                timeframe=params.timeframe,
                open_time_utc=moment,
                open=points[0],
                high=max(points),
                low=min(points),
                close=points[-1],
                tick_volume=params.tick_volume,
                spread_points=params.spread_points,
                data_origin=DataOrigin.SIMULATED,
            )
        )
        if len(regimes) > 1 and rng.random() < 1.0 / regime.mean_duration_bars:
            drawn = int(rng.integers(0, len(regimes) - 1))
            state = drawn + 1 if drawn >= state else drawn  # passe toujours à un autre régime
    return bars


def generate_simulated(
    catalog: DatasetCatalog,
    params: SimulationParameters,
    *,
    seed: int,
    dataset_id: str,
    version: str,
    title: str,
    clock: Clock,
    account_ref: str = "sim-lab",
) -> tuple[DatasetDescriptor, DataQualityReport]:
    """Génère, contrôle et enregistre un jeu ``SIMULATED`` dans le catalogue."""
    catalog.prepare(dataset_id, version)  # refuse une version enregistrée, retire les restes
    acquired_at = clock.now()
    bars = generate_bars(params, seed=seed, account_ref=account_ref)
    try:
        data_root = catalog.data_dir(dataset_id, version)
        written = write_bar_snapshot(data_root, bars, ingested_at=acquired_at)
        files = snapshot_files(data_root, written)
        parameters: Mapping[str, JsonValue] = params.model_dump(mode="json")
        generator = GeneratorSpec(
            generator=GENERATOR_NAME, generator_version=GENERATOR_VERSION, seed=seed, parameters=dict(parameters)
        )
        step = TIMEFRAMES[params.timeframe]
        descriptor = DatasetDescriptor(
            dataset_id=dataset_id,
            version=version,
            title=title,
            data_origin=DataOrigin.SIMULATED,
            kind="BARS",
            symbols=(params.symbol,),
            timeframe=params.timeframe,
            period_start=bars[0].open_time_utc,
            period_end=bars[-1].open_time_utc + step,
            acquired_at=acquired_at,
            adapter=GENERATOR_NAME,
            adapter_version=GENERATOR_VERSION,
            source_ref=f"générateur {GENERATOR_NAME} {GENERATOR_VERSION}, graine {seed}",
            account_ref=account_ref,
            price_source=simulated_price_source(seed),
            time_basis="UTC (généré)",
            generator=generator,
            files=files,
            row_count=len(bars),
            content_sha256=dataset_content_digest(files),
            notes="Données synthétiques : jamais une preuve ni une mesure XM.",
        )
        findings = check_bars(
            bars,
            symbol=params.symbol,
            timeframe=params.timeframe,
            has_spread=True,
            has_volume=True,
            thresholds=DEFAULT_THRESHOLDS,
        )
        report = DataQualityReport(
            report_id=uuid7(),
            dataset_id=dataset_id,
            dataset_version=version,
            content_sha256=descriptor.content_sha256,
            data_origin=DataOrigin.SIMULATED,
            checked_at=acquired_at,
            checker_version=CHECKER_VERSION,
            rows_checked=len(bars),
            thresholds=DEFAULT_THRESHOLDS.as_dict(),
            findings=tuple(findings),
            verdict=quality_verdict(findings),
        )
        catalog.register(descriptor, report)
    except BaseException:
        catalog.discard_unregistered(dataset_id, version)  # aucune version à moitié écrite
        raise
    return descriptor, report
