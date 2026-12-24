"""Durée minimale du segment final scellé, vérifiée à l'enregistrement d'une confirmation.

Le protocole de la version 2 des seuils (``config/lab/validation.yaml``, ``frozen.sealed_trading_days``) exige 120 jours
de trading au moins. Le registre n'a pas les données : il compte les jours du lundi au vendredi entièrement compris
dans le segment, un **majorant** (un jour férié ne se voit que dans les barres). Sous le minimum, aucune donnée ne peut
le combler : l'enregistrement est refusé. Le compte exact se fait avant l'exposition (``lab/backtest/sealed.py``).

- **Sans condition de date** : la règle vaut pour tout nouvel enregistrement. Une date écrite par l'appelant ne la lève
  donc pas. Les expériences déjà au registre ne repassent jamais ici : aucun refus rétroactif.
- **Portée** : toute confirmation sur des données de marché, quelle que soit son affirmation (``TECHNICAL`` comprise),
  car elle consommerait les mêmes prix. Une confirmation ``SIMULATED`` n'ouvre aucun segment de marché.

Le minimum est écrit ici, sans paramètre ni réglage : le registre ne peut pas importer ``lab.validation``, qui dépend de
lui. Un test exige qu'il reste celui des seuils."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Final

from traderia.core.contracts.enums import DataOrigin
from traderia.core.contracts.lab import ExperimentSpec

from .errors import LabRegistryError

SEALED_TRADING_DAYS_MIN: Final = 120
_ONE_DAY: Final = timedelta(days=1)
_SATURDAY: Final = 5


class SealedSegmentTooShortError(LabRegistryError):
    """Le segment scellé ne peut pas atteindre la durée minimale : expérience refusée à l'enregistrement."""


def confirms_on_market_data(spec: ExperimentSpec) -> bool:
    """Vrai si l'expérience ouvrirait le segment scellé de données de marché, réelles ou historiques."""
    return spec.purpose == "CONFIRMATORY" and any(origin is not DataOrigin.SIMULATED for origin in spec.data_origins)


def weekdays_within(start: datetime, end: datetime) -> int:
    """Jours UTC du lundi au vendredi entièrement compris dans ``[start, end)``."""
    start, end = start.astimezone(UTC), end.astimezone(UTC)
    first = start.replace(hour=0, minute=0, second=0, microsecond=0)
    if first < start:
        first += _ONE_DAY
    whole = max(0, (end - first) // _ONE_DAY)
    return sum((first + index * _ONE_DAY).weekday() < _SATURDAY for index in range(whole))


def check_sealed_length(spec: ExperimentSpec) -> None:
    """Refuse une confirmation sur des données de marché sans segment scellé d'au moins 120 jours."""
    if not confirms_on_market_data(spec):
        return
    if spec.split is None:  # déjà refusé par le contrat ; jamais admis en silence ici
        raise SealedSegmentTooShortError("confirmation sur des données de marché sans segment scellé")
    days = weekdays_within(spec.split.validation_end, spec.split.end)
    if days < SEALED_TRADING_DAYS_MIN:
        raise SealedSegmentTooShortError(
            f"segment scellé trop court : {days} jours du lundi au vendredi, {SEALED_TRADING_DAYS_MIN} jours de "
            "trading au moins"
        )
