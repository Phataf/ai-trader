"""Positions lues, réduites à ce que les sorties demandent : ticket, numéro de programme, heure d'ouverture.

Chaque position se convertit à part. Une heure refusée vaut ``None`` pour celle-là seulement : elle ne retient ni les
autres positions, ni les règles qui ne lisent aucune heure. Le refus se dit quand il commence, puis quand l'heure
de la même position est lue.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from traderia.core.ports import BrokerPosition
from traderia.mt5.timestamps import ClockError, TimestampNormalizer
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class ReadPosition:
    position_ticket: int
    magic: int
    opened_at: datetime | None  # ``None`` : heure du serveur refusée


class HeldPositions:
    def __init__(self, normalizer: TimestampNormalizer, *, account_ref: str) -> None:
        self._normalizer = normalizer
        self._ref = account_ref
        self._refused: frozenset[int] = frozenset()

    def of(self, positions: Iterable[BrokerPosition]) -> tuple[ReadPosition, ...]:
        read = tuple(
            ReadPosition(position_ticket=position.ticket, magic=position.magic, opened_at=self._opened(position))
            for position in positions
        )
        self._tell(read)
        return read

    def _opened(self, position: BrokerPosition) -> datetime | None:
        try:
            return self._normalizer.to_utc_msc(position.open_time_msc)
        except (ClockError, OverflowError):  # écart en doute, ou valeur brute hors de tout calendrier
            return None

    def _tell(self, read: tuple[ReadPosition, ...]) -> None:
        refused = frozenset(position.position_ticket for position in read if position.opened_at is None)
        # Une position fermée pendant le doute n'a retrouvé aucune heure : seule une heure lue le dit.
        dated = frozenset(position.position_ticket for position in read if position.opened_at is not None)
        if new := refused - self._refused:
            _log.warning("held_positions.opening_hour_refused", account_ref=self._ref, position_tickets=sorted(new))
        if back := dated & self._refused:
            _log.info("held_positions.opening_hour_back", account_ref=self._ref, position_tickets=sorted(back))
        self._refused = refused


__all__ = ["HeldPositions", "ReadPosition"]
