"""Fenêtres chronologiques du laboratoire, en jours de trading (jalon 2.4, incrément 1).

- **Calendrier** : les jours de trading sont les dates UTC qui portent au moins une barre du jeu de données
  (hypothèse nommée ``H-VAL-01``). Le laboratoire n'invente aucun calendrier de marché : il compte les jours que les
  données montrent. Un calendrier de séances XM remplacera cette règle quand le chantier 1 fournira les horaires de
  séance mesurés.
- **Jours entiers** : une région ``[start, end)`` ne contient que les jours de trading entièrement compris entre ses
  bornes ; un jour coupé par une borne n'est jamais lu.
- **Séparation préenregistrée** (``ChronologicalSplit``) : entraînement, validation (éventuellement vide), segment
  scellé. L'embargo retire les ``embargo_trading_days`` derniers jours de trading de chaque segment qui en précède un
  autre ; le segment scellé reste tel que déclaré (il s'identifie par son contenu).
- **Walk-forward** ancré (entraînement croissant depuis le début) ou glissant (longueur fixe) ; ``embargo`` jours de
  trading entre l'entraînement et le test ; fenêtres de test disjointes (pas au moins égal à la longueur du test).
  Aucune fenêtre ne touche la période du segment scellé.
- **Purge** : une observation (un trade) n'appartient à un segment que si toute sa durée de détention y tient,
  ``start <= opened_at`` et ``closed_at < end``. Celles qui chevauchent une borne sont retirées et comptées, jamais
  ignorées en silence.
- **Sous-périodes** : années civiles UTC, ou périodes déclarées (régimes nommés), disjointes et dans la région.

Les durées se nomment par leur unité (``*_trading_days``) ; aucune fin de cycle financier ne touche ces fenêtres
(règle absolue 12).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from typing import Final, Literal, Protocol

from traderia.core.contracts.lab import ChronologicalSplit, SealedSegment

from .errors import SealedSegmentOverlapError, ValidationRuleError

TRADING_DAY_HYPOTHESIS: Final = "H-VAL-01"
"""Un jour de trading est une date UTC portant au moins une barre du jeu de données (``docs/lab/validation.md``)."""
MAX_EMBARGO_TRADING_DAYS: Final = 60
"""Même plafond que ``ChronologicalSplit.embargo_trading_days``."""
_ONE_DAY: Final = timedelta(days=1)

WalkForwardMode = Literal["ANCHORED", "ROLLING"]


def _as_utc(instant: datetime) -> datetime:
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValidationRuleError("instant sans fuseau horaire : UTC explicite exigé")
    return instant.astimezone(UTC)


def day_start(day: date) -> datetime:
    return datetime.combine(day, time(), UTC)


def day_end(day: date) -> datetime:
    """Fin exclue du jour : minuit UTC suivant."""
    return day_start(day) + _ONE_DAY


@dataclass(frozen=True, slots=True)
class TradingCalendar:
    """Jours de trading observés, triés et sans doublon (``H-VAL-01``)."""

    days: tuple[date, ...]

    def __post_init__(self) -> None:
        if not self.days:
            raise ValidationRuleError("calendrier de trading vide")
        if any(earlier >= later for earlier, later in pairwise(self.days)):
            raise ValidationRuleError("calendrier de trading : jours triés et sans doublon")

    @classmethod
    def from_timestamps(cls, stamps: Iterable[datetime]) -> TradingCalendar:
        return cls(tuple(sorted({_as_utc(stamp).date() for stamp in stamps})))

    def within(self, start: datetime, end: datetime) -> tuple[date, ...]:
        """Jours de trading entièrement compris dans ``[start, end)``."""
        start, end = _as_utc(start), _as_utc(end)
        if end <= start:
            raise ValidationRuleError("région vide : start < end exigé")
        return tuple(day for day in self.days if start <= day_start(day) and day_end(day) <= end)


@dataclass(frozen=True, slots=True)
class Segment:
    """Segment ``[start, end)`` couvrant ``trading_days`` jours de trading entiers."""

    start: datetime
    end: datetime
    trading_days: int

    def holds(self, opened_at: datetime, closed_at: datetime) -> bool:
        """Vrai si toute la détention tient dans le segment : rien n'est lu au-delà de ``end``."""
        return self.start <= _as_utc(opened_at) and _as_utc(closed_at) < self.end

    def touches(self, opened_at: datetime, closed_at: datetime) -> bool:
        return _as_utc(opened_at) < self.end and _as_utc(closed_at) >= self.start


def _segment(days: Sequence[date]) -> Segment:
    if not days:
        raise ValidationRuleError("segment sans jour de trading")
    return Segment(start=day_start(days[0]), end=day_end(days[-1]), trading_days=len(days))


def _check_embargo(embargo_trading_days: int) -> None:
    if not 0 <= embargo_trading_days <= MAX_EMBARGO_TRADING_DAYS:
        raise ValidationRuleError(f"embargo entre 0 et {MAX_EMBARGO_TRADING_DAYS} jours de trading")


def _drop_tail(days: tuple[date, ...], count: int, what: str) -> tuple[date, ...]:
    if len(days) <= count:
        raise ValidationRuleError(f"{what} : moins de jours de trading que l'embargo")
    return days[: len(days) - count]


@dataclass(frozen=True, slots=True)
class SplitSegments:
    """Segments effectifs d'une séparation préenregistrée, embargo appliqué."""

    train: Segment
    validation: Segment | None
    sealed: Segment
    embargo_trading_days: int


def split_segments(split: ChronologicalSplit, calendar: TradingCalendar) -> SplitSegments:
    """Applique l'embargo de la séparation : chaque segment suivi d'un autre perd ses derniers jours de trading."""
    embargo = split.embargo_trading_days
    _check_embargo(embargo)
    train_days = calendar.within(split.start, split.train_end)
    sealed_days = calendar.within(split.validation_end, split.end)
    if not sealed_days:
        raise ValidationRuleError("segment scellé sans jour de trading entier")
    validation: Segment | None = None
    if split.train_end < split.validation_end:
        validation_days = calendar.within(split.train_end, split.validation_end)
        if not validation_days:
            raise ValidationRuleError("segment de validation déclaré sans jour de trading entier")
        validation = _segment(_drop_tail(validation_days, embargo, "validation"))
    train = _segment(_drop_tail(train_days, embargo, "entraînement"))
    return SplitSegments(train=train, validation=validation, sealed=_segment(sealed_days), embargo_trading_days=embargo)


@dataclass(frozen=True, slots=True)
class WalkForwardScheme:
    """Schéma préenregistré. ``ANCHORED`` : ``train_trading_days`` est la longueur initiale, l'entraînement croît
    ensuite depuis le début ; ``ROLLING`` : longueur fixe. ``step_trading_days`` (par défaut, la longueur du test) est
    au moins égal à ``test_trading_days`` : les fenêtres de test sont disjointes, aucun trade hors échantillon n'est
    compté deux fois."""

    mode: WalkForwardMode
    train_trading_days: int
    test_trading_days: int
    step_trading_days: int | None = None
    embargo_trading_days: int = 0

    def __post_init__(self) -> None:
        if self.mode not in ("ANCHORED", "ROLLING"):
            raise ValidationRuleError(f"mode de walk-forward inconnu : {self.mode}")
        if self.train_trading_days < 1 or self.test_trading_days < 1:
            raise ValidationRuleError("entraînement et test d'au moins un jour de trading")
        if self.step < self.test_trading_days:
            raise ValidationRuleError("pas inférieur au test : fenêtres de test chevauchantes refusées")
        _check_embargo(self.embargo_trading_days)

    @property
    def step(self) -> int:
        return self.test_trading_days if self.step_trading_days is None else self.step_trading_days


@dataclass(frozen=True, slots=True)
class WalkForwardWindow:
    index: int
    train: Segment
    test: Segment
    embargo_trading_days: int


def _check_sealed(start: datetime, end: datetime, sealed: SealedSegment | None) -> None:
    """Refus prudent : la seule période compte, quels que soient les jeux et les instruments du segment scellé."""
    if sealed is not None and start < sealed.end and sealed.start < end:
        raise SealedSegmentOverlapError("la région de développement chevauche la période du segment scellé")


def walk_forward(
    calendar: TradingCalendar,
    start: datetime,
    end: datetime,
    scheme: WalkForwardScheme,
    *,
    sealed: SealedSegment | None = None,
    tail_embargo_trading_days: int = 0,
) -> tuple[WalkForwardWindow, ...]:
    """Fenêtres du walk-forward dans ``[start, end)``, moins ``tail_embargo_trading_days`` jours de trading en fin de
    région (séparation avec le segment scellé qui suit). Refuse une région qui touche la période de ``sealed``."""
    _check_sealed(_as_utc(start), _as_utc(end), sealed)
    _check_embargo(tail_embargo_trading_days)
    days = _drop_tail(calendar.within(start, end), tail_embargo_trading_days, "région de développement")
    embargo = scheme.embargo_trading_days
    windows: list[WalkForwardWindow] = []
    test_first = scheme.train_trading_days + embargo
    while test_first + scheme.test_trading_days <= len(days):
        train_stop = test_first - embargo
        train_first = 0 if scheme.mode == "ANCHORED" else train_stop - scheme.train_trading_days
        windows.append(
            WalkForwardWindow(
                index=len(windows),
                train=_segment(days[train_first:train_stop]),
                test=_segment(days[test_first : test_first + scheme.test_trading_days]),
                embargo_trading_days=embargo,
            )
        )
        test_first += scheme.step
    if not windows:
        raise ValidationRuleError("trop peu de jours de trading pour une seule fenêtre de walk-forward")
    return tuple(windows)


def walk_forward_for_split(
    split: ChronologicalSplit, calendar: TradingCalendar, scheme: WalkForwardScheme, sealed: SealedSegment
) -> tuple[WalkForwardWindow, ...]:
    """Walk-forward sur la région de développement ``[start, validation_end)`` de la séparation, son embargo retiré
    en fin de région ; ``sealed`` est le segment scellé de l'expérience (``ExperimentSpec.sealed_segment``)."""
    if (sealed.start, sealed.end) != (split.validation_end, split.end):
        raise ValidationRuleError("segment scellé différent de celui de la séparation")
    return walk_forward(
        calendar,
        split.start,
        split.validation_end,
        scheme,
        sealed=sealed,
        tail_embargo_trading_days=split.embargo_trading_days,
    )


class HoldingPeriod(Protocol):
    """Ce que la purge lit d'une observation : ``TradeRecord`` du moteur le fournit."""

    @property
    def opened_at(self) -> datetime: ...

    @property
    def closed_at(self) -> datetime: ...


@dataclass(frozen=True, slots=True)
class Purged[T: HoldingPeriod]:
    """``kept`` : observations entièrement dans le segment ; ``purged`` : celles qui chevauchent une de ses bornes,
    retirées et comptées."""

    kept: tuple[T, ...]
    purged: tuple[T, ...]


def purge[T: HoldingPeriod](observations: Iterable[T], segment: Segment) -> Purged[T]:
    kept: list[T] = []
    purged: list[T] = []
    for item in observations:
        if _as_utc(item.closed_at) < _as_utc(item.opened_at):
            raise ValidationRuleError("observation fermée avant son ouverture")
        if segment.holds(item.opened_at, item.closed_at):
            kept.append(item)
        elif segment.touches(item.opened_at, item.closed_at):
            purged.append(item)
    return Purged(kept=tuple(kept), purged=tuple(purged))


@dataclass(frozen=True, slots=True)
class Subperiod:
    label: str
    segment: Segment


def yearly_subperiods(calendar: TradingCalendar, start: datetime, end: datetime) -> tuple[Subperiod, ...]:
    """Années civiles UTC de la région, chacune réduite à ses jours de trading entiers."""
    by_year: dict[int, list[date]] = {}
    for day in calendar.within(start, end):
        by_year.setdefault(day.year, []).append(day)
    if not by_year:
        raise ValidationRuleError("région sans jour de trading entier")
    return tuple(Subperiod(label=str(year), segment=_segment(days)) for year, days in sorted(by_year.items()))


def declared_subperiods(
    calendar: TradingCalendar,
    periods: Sequence[tuple[str, datetime, datetime]],
    start: datetime,
    end: datetime,
) -> tuple[Subperiod, ...]:
    """Périodes nommées (régimes déclarés avant lecture) : libellés uniques, disjointes, dans ``[start, end)``,
    chacune avec au moins un jour de trading entier."""
    region_start, region_end = _as_utc(start), _as_utc(end)
    ordered = sorted(((label, _as_utc(first), _as_utc(last)) for label, first, last in periods), key=lambda p: p[1])
    labels = [label for label, _, _ in ordered]
    if not ordered or any(not label for label in labels) or len(set(labels)) != len(labels):
        raise ValidationRuleError("sous-périodes déclarées : au moins une, libellés non vides et uniques")
    result: list[Subperiod] = []
    previous_end = region_start
    for label, first, last in ordered:
        if first < previous_end or last > region_end:
            raise ValidationRuleError(f"sous-période {label} : chevauchante ou hors de la région")
        result.append(Subperiod(label=label, segment=_segment(calendar.within(first, last))))
        previous_end = last
    return tuple(result)
