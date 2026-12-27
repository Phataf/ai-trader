"""Positions sans stop, ou au stop élargi : lesquelles fermer, lesquelles signaler (ADR 0058, § 8).

**Un stop doit être confirmé, pas seulement demandé.**

- **Position du programme sans stop** : fermée aussitôt après deux lectures complètes et distinctes sans stop, dont la
  dernière faite après l'issue connue de son entrée. Une seule lecture fausse ne coûte donc pas une fermeture.
- **L'ordre des lectures, jamais deux heures.** Les entrées se lisent en base **avant** les positions
  (``StopReading.take``) : une issue déjà connue dans ces fiches précède donc la lecture. Une horloge qui recule ne
  retient rien.
- **Du programme** : elle porte son numéro magique, jamais 0, le numéro des ordres passés à la main ; **et** une entrée
  en base a pu l'ouvrir. C'est celle que son identifiant désigne ou, si ce numéro s'est perdu, une entrée sans numéro du
  même symbole et du même sens.
- **Une entrée sans numéro n'explique qu'une position.** Pour un symbole et un sens, plus de positions que nul numéro ne
  désigne, avec ou sans stop, que d'entrées sans numéro : l'une n'est pas à nous, et rien ne dit laquelle. Toutes se
  signalent, aucune ne se ferme.
- **Entrée sans issue du même symbole et du même sens** : c'est peut-être la sienne, et la position attend. Une autre ne
  retient rien. Le volume et l'heure n'écartent personne : une exécution partielle et une horloge les rendent douteux.
- **Aucune entrée ne l'explique**, ou position étrangère : signalée, jamais fermée ici. Le programme ne touche pas à une
  position qu'il n'a pas ouverte ; une base restaurée a pu perdre jusqu'à la fermeture déjà partie.
- **Stop plus large que le dernier confirmé** : signalé. Un stop existe encore.
- **Stop illisible** : la lecture entière échoue chez le connecteur. Elle ne compte pas, et n'efface pas la précédente.

Chacun de ces cas ferme les entrées. Une position se suit par son identifiant, qui ne change pas.

- **Issue toujours inconnue après 60 secondes** : la position se ferme aussi, si une nouvelle lecture complète la montre
  encore sans stop et si tout prouve qu'elle est la nôtre (``overdue_outcomes``). Sinon elle attend, avec son alerte.

Pur : aucune lecture, aucun envoi. Le suivi vit en mémoire ; après un redémarrage, deux lectures le refont.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Final, Self
from uuid import UUID

from traderia.control.overdue_outcomes import PATIENCE, surely_ours
from traderia.control.position_identity import PositionNumbers, numbers_of
from traderia.core.contracts.enums import CommandStatus, Side
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerPosition

type Market = tuple[str, Side]
"""Un symbole et un sens."""

_UNSETTLED: Final = frozenset({CommandStatus.SENDING, CommandStatus.UNKNOWN})
_EXECUTED: Final = frozenset({CommandStatus.SENT, CommandStatus.FILLED, CommandStatus.PARTIALLY_FILLED})


class StopFault(StrEnum):
    MISSING = "MISSING"  # la nôtre, sans stop
    UNEXPLAINED = "UNEXPLAINED"  # notre numéro magique, sans stop, et aucune entrée ne l'explique
    FOREIGN_MISSING = "FOREIGN_MISSING"  # celle d'un autre, sans stop
    WIDER = "WIDER"


@dataclass(frozen=True, slots=True, kw_only=True)
class EntryRecord:
    """Une entrée du compte, telle que la base la porte."""

    symbol: str
    side: Side
    status: CommandStatus
    numbers: frozenset[int] = frozenset()
    """Le numéro de son ordre, et l'identifiant de la position que le programme lui a reconnue."""

    confirmed_stop: Decimal | None = None  # le dernier que le courtier a confirmé
    volume: Decimal | None = None
    numbers_before: frozenset[int] | None = None
    """Les numéros que le compte portait juste avant l'envoi. ``None`` : inconnus, ce qui n'est pas une liste vide."""

    signed_at: datetime | None = field(default=None, compare=False)
    """Quand l'ordre a été signé, quelques secondes au plus avant son envoi. Ne sert qu'à dire l'âge d'un incident :
    aucune règle n'en dépend."""

    @property
    def unsettled(self) -> bool:
        return self.status in _UNSETTLED

    @property
    def executed(self) -> bool:
        return self.status in _EXECUTED


@dataclass(frozen=True, slots=True, kw_only=True)
class KnownEntries:
    """Ce que la base sait des entrées du compte."""

    settled: frozenset[int] = frozenset()  # numéros des entrées à l'issue connue
    waiting: frozenset[int] = frozenset()  # numéros des entrées sans issue
    executed: Mapping[Market, int] = field(default_factory=dict)  # exécutées sans numéro : combien
    unsettled: Mapping[Market, int] = field(default_factory=dict)  # sans issue ni numéro : combien
    confirmed_stop: Mapping[int, Decimal] = field(default_factory=dict)  # par numéro
    records: tuple[EntryRecord, ...] = ()

    @classmethod
    def of(cls, records: Iterable[EntryRecord]) -> Self:
        read = tuple(records)
        settled: set[int] = set()
        waiting: set[int] = set()
        executed: Counter[Market] = Counter()
        unsettled: Counter[Market] = Counter()
        confirmed_stop: dict[int, Decimal] = {}
        for one in read:
            if one.confirmed_stop is not None:
                confirmed_stop |= dict.fromkeys(one.numbers, one.confirmed_stop)
            if one.numbers:
                (waiting if one.unsettled else settled).update(one.numbers)
            elif one.unsettled:
                unsettled[one.symbol, one.side] += 1
            elif one.executed:
                executed[one.symbol, one.side] += 1
        return cls(
            settled=frozenset(settled),
            waiting=frozenset(waiting),
            executed=executed,
            unsettled=unsettled,
            confirmed_stop=confirmed_stop,
            records=read,
        )

    def explain(self, ours: Iterable[BrokerPosition]) -> Mapping[int, bool]:
        """Par identifiant, les positions qu'une entrée a pu ouvrir. ``True`` : son issue est connue. ``ours`` : toutes
        les positions à notre numéro magique, avec ou sans stop."""
        explained: dict[int, bool] = {}
        unnamed: defaultdict[Market, list[int]] = defaultdict(list)
        for position in ours:
            if position.identifier in self.waiting or position.identifier in self.settled:
                explained[position.identifier] = position.identifier not in self.waiting
            else:
                unnamed[position.symbol, position.side].append(position.identifier)
        for market, identifiers in unnamed.items():
            unsettled = self.unsettled.get(market, 0)
            if len(identifiers) <= unsettled + self.executed.get(market, 0):
                explained |= dict.fromkeys(identifiers, unsettled == 0)
        return explained


@dataclass(frozen=True, slots=True, kw_only=True)
class StopReading:
    """Une lecture complète des positions du compte, et ce que la base savait des entrées juste avant."""

    entries: KnownEntries
    positions: Sequence[BrokerPosition]
    read_at: float  # horloge sans recul du poste, une fois les positions rendues
    reading_id: UUID = field(default_factory=uuid7)

    @classmethod
    def take(
        cls,
        entries: Callable[[], Iterable[EntryRecord]],
        positions: Callable[[], Sequence[BrokerPosition]],
        monotonic: Callable[[], float],
    ) -> Self:
        """Les entrées d'abord, les positions ensuite. Un échec de l'une se propage : il n'y a pas de lecture."""
        known = KnownEntries.of(entries())
        held = positions()
        return cls(entries=known, positions=held, read_at=monotonic())


@dataclass(frozen=True, slots=True, kw_only=True)
class StopFindings:
    due: tuple[PositionNumbers, ...]  # à fermer, dans l'ordre des tickets
    overdue: tuple[PositionNumbers, ...] = ()  # celles dont l'entrée est restée trop longtemps sans issue
    faults: Mapping[PositionNumbers, StopFault]
    """Vide : chaque position a son stop. Sinon, aucune entrée."""


class StopWatch:
    """Le suivi d'un compte, d'une lecture à l'autre. Un seul fil."""

    def __init__(self, *, magic: int) -> None:
        if magic < 1:
            raise ValueError("numéro magique 0 : il désignerait les positions ouvertes à la main")
        self._magic = magic
        self._bare: Mapping[int, StopReading] = {}  # identifiant, et la première lecture qui l'a vue sans stop

    def look(self, reading: StopReading) -> StopFindings:
        ours = [one for one in reading.positions if one.magic == self._magic]
        explained, sure = reading.entries.explain(ours), surely_ours(reading.entries.records, ours)
        faults: dict[PositionNumbers, StopFault] = {}
        due: list[PositionNumbers] = []
        overdue: list[PositionNumbers] = []
        bare: dict[int, StopReading] = {}
        for position in sorted(reading.positions, key=lambda one: one.ticket):
            numbers = numbers_of(position)
            fault = self._fault(position, reading.entries, explained)
            if fault is None:
                continue
            faults[numbers] = fault
            if fault not in (StopFault.MISSING, StopFault.UNEXPLAINED):
                continue  # une position inexpliquée se suit aussi : son entrée peut se retrouver
            first = bare[numbers.identifier] = self._bare.get(numbers.identifier, reading)
            if first.reading_id == reading.reading_id:
                continue
            if explained.get(numbers.identifier, False):
                due.append(numbers)
            elif numbers.identifier in sure and reading.read_at - first.read_at >= PATIENCE.total_seconds():
                overdue.append(numbers)
        self._bare = bare
        return StopFindings(due=tuple(due), faults=faults, overdue=tuple(overdue))

    def _fault(
        self, position: BrokerPosition, entries: KnownEntries, explained: Mapping[int, bool]
    ) -> StopFault | None:
        if position.stop_loss is None:
            if position.magic != self._magic:
                return StopFault.FOREIGN_MISSING
            return StopFault.MISSING if position.identifier in explained else StopFault.UNEXPLAINED
        confirmed = entries.confirmed_stop.get(position.identifier)
        if confirmed is None:
            return None
        lower = position.stop_loss < confirmed
        wider = lower if position.side is Side.BUY else position.stop_loss > confirmed
        return StopFault.WIDER if wider else None


__all__ = ["EntryRecord", "KnownEntries", "Market", "StopFault", "StopFindings", "StopReading", "StopWatch"]
