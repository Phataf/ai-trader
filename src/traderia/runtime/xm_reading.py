"""Le compte lu une fois par passage, et la même lecture pour toutes les étapes (ADR 0058, § 5).

- **Attestée** (``mt5.attested_positions``) : liaison avant et après, même session, même compte, même bail. Une liste
  vide avec une marge utilisée ne prouve rien.
- **Les entrées de la base d'abord, le courtier ensuite.** Dans l'autre ordre, une position ouverte entre les deux
  n'aurait aucune entrée pour l'expliquer.
- **Entrées illisibles, les positions se lisent quand même.** Requête trop lente, ou une seule suite abîmée au journal :
  l'arrêt d'urgence, le mandat et les sorties déjà dues n'ont pas besoin d'elles. Une base perdue interrompt le passage.
- **Une seule** : arrêt d'urgence, stops, règles du mandat, positions en doute et compte vide se jugent sur elle. Deux
  lectures d'un même passage pourraient se contredire.
- **Une fermeture relit** le courtier avant sa signature, puis avant son départ : elle ne se fie pas à cette lecture.
- **Une position ou un ordre vu n'est jamais oublié**, même si la suite de la lecture échoue : ``UnprovenListError`` le
  dit, comme pour une liste vide que rien ne prouve. Le compte ne peut alors plus être cru vide.

Coût : six lectures ordinaires par passage (liaison deux fois, positions, ordres, marge, compte).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import partial
from typing import Final, Protocol

from traderia.control.absence import PositionsSnapshot, read_snapshot
from traderia.control.position_identity import PositionNumbers
from traderia.control.unprotected import EntryRecord, KnownEntries, StopReading
from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.core.ports import BrokerOrder, BrokerPosition, Clock
from traderia.mt5.attested_positions import AttestedAccount, UnprovenReadingError, prove_read
from traderia.mt5.errors import AttestationError
from traderia.observability.logging import get_logger

from .xm_failures import KNOWN, XmFailures

_log = get_logger(__name__)
_UNREAD: Final = "xm_reading.entries_unread"
_FAILURES: Final[tuple[type[Exception], ...]] = (*KNOWN, ValueError)
"""``ValueError`` : ticket rendu deux fois, ou valeur du courtier hors de tout format."""


class UnprovenListError(UnprovenReadingError):
    """La liste montre une position ou un ordre, puis la lecture échoue ; ou elle est vide, et rien ne le prouve. La
    cause est l'erreur d'origine : la boucle y reconnaît un terminal, un bail ou une base perdus."""


class _ListThenSessionError(UnprovenListError, AttestationError):
    """La session a changé après la liste : l'erreur garde aussi son propre nom."""


class AccountPort(AttestedAccount, Protocol):
    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]: ...

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountReading:
    """Une lecture valable. Ne se construit, hors des tests, que par ``AccountReader.read``."""

    entries: KnownEntries | None  # ce que la base savait des entrées, juste avant ; ``None`` : illisibles
    positions: tuple[BrokerPosition, ...]
    orders: tuple[BrokerOrder, ...]
    snapshot: PositionsSnapshot

    @property
    def stops(self) -> StopReading:
        """Entrées illisibles : aucune n'est connue, donc aucune position n'est expliquée (``StopExits.unjudged``)."""
        entries = KnownEntries.of(()) if self.entries is None else self.entries
        return StopReading(
            entries=entries,
            positions=self.positions,
            read_at=self.snapshot.monotonic,
            reading_id=self.snapshot.reading_id,
        )

    @property
    def numbers(self) -> frozenset[PositionNumbers]:
        return self.snapshot.numbers

    def foreign(self, magic: int) -> tuple[int, ...]:
        """Tickets des positions d'un autre programme, ou ouvertes à la main."""
        return tuple(one.ticket for one in self.positions if one.magic != magic)

    def unexplained(self, magic: int) -> tuple[int, ...]:
        """Tickets à notre numéro magique qu'aucune entrée de la base n'explique. Entrées illisibles : vide, car rien
        ne se juge ; ``entries`` le dit."""
        if self.entries is None:
            return ()
        ours = [one for one in self.positions if one.magic == magic]
        explained = self.entries.explain(ours)
        return tuple(one.ticket for one in ours if one.identifier not in explained)


class AccountReader:
    def __init__(
        self,
        broker: AccountPort,
        *,
        account_ref: str,
        lease: Callable[[], int],
        entries: Callable[[], Iterable[EntryRecord]],
        clock: Clock,
        monotonic: Callable[[], float],
        failures: XmFailures,
    ) -> None:
        """``lease`` : la génération du bail tenu ; il lève s'il ne l'est pas. ``entries`` : toutes les entrées du
        compte, relues en base."""
        self._broker = broker
        self._ref = account_ref
        self._lease = lease
        self._entries = entries
        self._clock = clock
        self._monotonic = monotonic
        self._failures = failures
        self._alerts = RepeatedAlerts(monotonic)

    def read(self) -> AccountReading:
        """Au moindre doute sur le courtier, ``UnprovenReadingError`` ou son erreur. Une panne imprévue garde la
        sienne."""
        entries, kept = self._known(), _Kept(self._broker)
        try:
            found = self._proven(kept)
        except _FAILURES as error:
            refused, kind = isinstance(error, (UnprovenReadingError, ValueError)), type(error).__name__
            if kept.seen or (kept.listed and refused):
                _log.warning("xm_reading.list_not_proven", account_ref=self._ref, error_type=kind)
                unproven = _ListThenSessionError if isinstance(error, AttestationError) else UnprovenListError
                raise unproven(f"liste rendue, puis {kind}") from error
            if isinstance(error, ValueError):
                raise UnprovenReadingError(f"lecture refusée : {kind}") from error
            raise
        return AccountReading(entries=entries, positions=found.positions, orders=found.orders, snapshot=found.snapshot)

    def _proven(self, kept: _Kept) -> _Found:
        found, proof = prove_read(
            self._broker, lease=self._lease, read=partial(self._found, kept), positions=lambda one: one.positions
        )
        if proof.account_ref != self._ref:
            raise UnprovenReadingError("lecture d'un autre compte que celui de cette boucle")
        return found

    def _known(self) -> KnownEntries | None:
        try:
            known = KnownEntries.of(self._entries())
        except KNOWN as error:
            self._failures.raise_if_interrupted(error)
            kind = type(error).__name__
            if self._alerts.due(_UNREAD, kind):
                _log.critical(_UNREAD, account_ref=self._ref, error_type=kind)
            return None
        if self._alerts.over(_UNREAD):
            _log.info("xm_reading.entries_read_again", account_ref=self._ref)
        return known

    def _found(self, kept: _Kept) -> _Found:
        snapshot = read_snapshot(kept, account_ref=self._ref, clock=self._clock, monotonic=self._monotonic)
        return _Found(positions=kept.last, orders=kept.open_orders(), snapshot=snapshot)


@dataclass(frozen=True, slots=True, kw_only=True)
class _Found:
    positions: tuple[BrokerPosition, ...]
    orders: tuple[BrokerOrder, ...]
    snapshot: PositionsSnapshot


class _Kept:
    """Garde les positions que ``read_snapshot`` réduit à leurs numéros : l'heure prise est celle de cette lecture. Dit
    aussi ce que le courtier a montré, même si la suite échoue."""

    def __init__(self, broker: AccountPort) -> None:
        self._broker = broker
        self.last: tuple[BrokerPosition, ...] = ()
        self.listed = False  # la liste des positions a été rendue, vide ou non
        self._resting = False

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        self.last = self._broker.positions(symbol=symbol, magic=magic, comment=comment)
        self.listed = True
        return self.last

    def open_orders(self) -> tuple[BrokerOrder, ...]:
        orders = self._broker.open_orders()
        self._resting = bool(orders)
        return orders

    @property
    def seen(self) -> bool:
        """Une position ou un ordre en attente."""
        return bool(self.last) or self._resting


__all__ = ["AccountPort", "AccountReader", "AccountReading", "UnprovenListError"]
