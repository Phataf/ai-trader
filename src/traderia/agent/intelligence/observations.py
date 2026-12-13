"""Fraîcheur, doublons et désaccords des enregistrements normalisés (``core.contracts.financial``).

Complète ``sources.freshness`` et ``sources.dedup``, qui jugent des contenus bruts. Placé dans l'agent, qui
n'importe pas ``traderia.sources`` (ADR 0037) : ce module ne dépend que des contrats du noyau.


- **Doublons.** Une même observation (source, série, période…) publiée plusieurs fois ne compte qu'une fois : la version
  la plus récente connue à l'instant demandé. Si sa valeur est absente, elle est rendue absente : une ancienne valeur
  ne la remplace pas. Deux versions de même rang et de contenu différent sont signalées, jamais départagées au hasard.
- **Fraîcheur.** L'âge se compte depuis la période décrite, pas depuis la collecte : la révision d'une vieille période,
  ou une nouvelle collecte, ne rajeunit pas une série arrêtée.
- **Désaccords.** Deux séries ne sont comparées que si leur équivalence est déclarée, jamais devinée d'après leur nom.
  Plusieurs relais d'un même producteur ne comptent que pour une preuve.

Aucune anticipation : seuls comptent les enregistrements disponibles à l'instant demandé. La fin de validité d'un
millésime (``vintage_end``) n'est pas lue : elle n'est connue qu'après coup. L'appelant fournit des enregistrements
issus de contenus déjà visibles à cet instant (``SourceReadPort``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Final, Literal

from traderia.core.contracts.financial import (
    FundamentalFact,
    MacroObservation,
    PositioningReport,
    SentimentReading,
)

type DatedRecord = MacroObservation | PositioningReport | FundamentalFact | SentimentReading

# Hypothèses H-FRESH-01, à mesurer sur les sources réelles avant tout usage en décision. Âge maximal compté depuis le
# DÉBUT de la période : durée de la période, délai de publication habituel, puis attente de la publication suivante.
# ``OTHER`` n'a pas d'âge par défaut : l'appelant le déclare.
MACRO_MAX_AGE_CALENDAR_DAYS: Final[Mapping[str, int]] = {
    "DAILY": 7,
    "WEEKLY": 21,
    "MONTHLY": 100,
    "QUARTERLY": 220,
    "SEMIANNUAL": 420,
    "ANNUAL": 820,
}
POSITIONING_MAX_AGE_CALENDAR_DAYS: Final = 14  # positions du mardi, publication hebdomadaire, jours fériés
FUNDAMENTAL_MAX_AGE_CALENDAR_DAYS: Final = 200  # fin de période, dépôt annuel compris
SENTIMENT_MAX_AGE: Final = timedelta(hours=6)


@dataclass(frozen=True, slots=True)
class LatestObservations[R: DatedRecord]:
    records: tuple[R, ...]  # une par observation, de la plus ancienne à la plus récente
    ambiguous: tuple[tuple[R, ...], ...]  # versions de même rang et de contenu différent : aucune n'est retenue
    repeated: int  # versions écartées, remplacées ou identiques


@dataclass(frozen=True, slots=True)
class SeriesFreshness:
    status: Literal["FRESH", "STALE", "MISSING"]
    newest_reference: datetime | None
    reason: str


def _series(record: DatedRecord) -> tuple[object, ...]:
    source = record.provenance.source_id
    match record:
        case MacroObservation():
            return (source, record.series_id)
        case PositioningReport():
            return (source, record.report_kind, record.market_code)
        case FundamentalFact():
            return (source, record.cik, record.taxonomy, record.concept, record.unit)
        case SentimentReading():
            return (source, record.subject, record.method)


def _key(record: DatedRecord) -> tuple[object, ...]:
    """Une observation : une série et l'instant décrit. Un cumul annuel et un trimestre finissant le même jour restent
    deux observations."""
    start = record.period_start if isinstance(record, FundamentalFact) else None
    return (*_series(record), reference_instant(record), start)


def _rank(record: DatedRecord) -> tuple[date, datetime, int]:
    """Ordre des versions : date officielle (millésime, dépôt), puis disponibilité, puis révision."""
    match record:
        case MacroObservation():
            official = record.vintage or date.min
        case FundamentalFact():
            official = record.filed
        case _:
            official = date.min
    return (official, record.provenance.available_at, record.provenance.revision)


def _content(record: DatedRecord) -> tuple[object, ...]:
    match record:
        case MacroObservation():
            return (record.value, record.unit)
        case PositioningReport():
            commercial = (record.commercial_long, record.commercial_short)
            return (record.open_interest, record.noncommercial_long, record.noncommercial_short, *commercial)
        case FundamentalFact():
            return (record.value,)
        case SentimentReading():
            return (record.long_fraction, record.short_fraction)


def _stable(record: DatedRecord) -> tuple[str, int, str]:
    """Départage reproductible : l'identifiant du contenu conservé, pas celui de l'enregistrement, recréé à chaque
    normalisation."""
    return (str(record.provenance.source_item_id), record.provenance.revision, record.provenance.source_id)


def reference_instant(record: DatedRecord) -> datetime:
    """Instant décrit par l'enregistrement : début de période, date des positions, fin d'exercice, mesure."""
    match record:
        case MacroObservation():
            day = record.period
        case PositioningReport():
            day = record.as_of
        case FundamentalFact():
            day = record.period_end
        case SentimentReading():
            return record.measured_at
    return datetime.combine(day, time(0), tzinfo=UTC)


def latest_known[R: DatedRecord](records: Iterable[R], instant: datetime) -> LatestObservations[R]:
    """Dernière version de chaque observation, telle qu'elle était connaissable à ``instant``."""
    versions: dict[tuple[object, ...], list[R]] = {}
    for record in records:
        if record.provenance.available_at <= instant:
            versions.setdefault(_key(record), []).append(record)
    kept: list[R] = []
    ambiguous: list[tuple[R, ...]] = []
    repeated = 0
    for group in versions.values():
        best = max(_rank(r) for r in group)
        top = sorted((r for r in group if _rank(r) == best), key=_stable)
        if len({_content(r) for r in top}) > 1:
            ambiguous.append(tuple(top))
            repeated += len(group) - len(top)
        else:
            kept.append(top[0])
            repeated += len(group) - 1
    order = sorted(kept, key=lambda r: (reference_instant(r), _stable(r)))
    return LatestObservations(tuple(order), tuple(ambiguous), repeated)


def default_max_age(record: DatedRecord) -> timedelta:
    match record:
        case MacroObservation():
            days = MACRO_MAX_AGE_CALENDAR_DAYS.get(record.frequency)
            if days is None:
                raise ValueError(f"aucun âge maximal par défaut pour une fréquence {record.frequency} : à déclarer")
        case PositioningReport():
            days = POSITIONING_MAX_AGE_CALENDAR_DAYS
        case FundamentalFact():
            days = FUNDAMENTAL_MAX_AGE_CALENDAR_DAYS
        case SentimentReading():
            return SENTIMENT_MAX_AGE
    return timedelta(days=days)


def assess_series(
    records: Iterable[DatedRecord], instant: datetime, *, max_age: timedelta | None = None
) -> SeriesFreshness:
    """Fraîcheur d'**une** série à ``instant`` : l'appelant ne mélange pas plusieurs séries."""
    latest = latest_known(records, instant)
    candidates = [*latest.records, *(g[0] for g in latest.ambiguous)]
    if len({_series(r) for r in candidates}) > 1:
        raise ValueError("une seule série par évaluation")
    if not candidates:
        return SeriesFreshness("MISSING", None, "aucune observation disponible")
    newest = max(candidates, key=reference_instant)
    reference = reference_instant(newest)
    if any(newest is g[0] for g in latest.ambiguous):
        return SeriesFreshness("MISSING", reference, "dernière observation ambiguë : deux valeurs de même rang")
    if isinstance(newest, MacroObservation) and newest.value is None:
        return SeriesFreshness("MISSING", reference, "valeur absente chez la source pour la dernière période")
    limit = max_age if max_age is not None else default_max_age(newest)
    if instant - reference > limit:
        return SeriesFreshness("STALE", reference, f"dernière période plus ancienne que {limit.days} jours")
    return SeriesFreshness("FRESH", reference, "")


# --- désaccords entre sources -----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SeriesEquivalence:
    """Déclaration relue : ces séries décrivent la même grandeur, dans la même unité. ``producers`` associe chaque série
    à l'organisme qui produit le chiffre : FRED et DBnomics relaient souvent le même producteur."""

    name: str
    producers: Mapping[str, str]  # series_id -> producteur
    version: int  # augmente à chaque changement, citée par les faits qui s'en servent
    reviewed_on: date  # relecture de la déclaration, en PR
    tolerance: Decimal = Decimal("0")  # écart absolu admis (arrondis), jamais relatif

    def __post_init__(self) -> None:
        if len(self.producers) < 2:
            raise ValueError("une équivalence relie au moins deux séries")
        if self.version < 1:
            raise ValueError("une équivalence est versionnée à partir de 1")
        if not self.tolerance.is_finite() or self.tolerance < 0:
            raise ValueError("tolérance négative ou non finie")


@dataclass(frozen=True, slots=True)
class Agreement:
    status: Literal["AGREED", "CONFLICTING", "SINGLE", "MISSING"]
    period: date
    records: tuple[MacroObservation, ...]
    independent_producers: int


def compare_period(
    records: Iterable[MacroObservation], equivalence: SeriesEquivalence, period: date, instant: datetime
) -> Agreement:
    """Compare les séries déclarées équivalentes pour une période. Un désaccord cite toutes les valeurs et n'en choisit
    aucune : la résolution revient au Market Intelligence Engine (3.3)."""
    wanted = [r for r in records if r.series_id in equivalence.producers and r.period == period]
    latest = latest_known(wanted, instant)
    ambiguous = tuple(r for group in latest.ambiguous for r in group)
    known = tuple(r for r in latest.records if r.value is not None)
    producers = len({equivalence.producers[r.series_id] for r in (*known, *ambiguous)})
    if ambiguous:
        return Agreement("CONFLICTING", period, (*known, *ambiguous), producers)
    if not known:
        return Agreement("MISSING", period, (), 0)
    if len({r.unit for r in known}) > 1:
        raise ValueError("séries déclarées équivalentes dans des unités différentes")
    if len({r.series_id for r in known}) == 1:
        return Agreement("SINGLE", period, known, producers)
    values = [r.value for r in known if r.value is not None]
    agreed = max(values) - min(values) <= equivalence.tolerance
    return Agreement("AGREED" if agreed else "CONFLICTING", period, known, producers)
