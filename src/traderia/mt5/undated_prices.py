"""Le dernier prix d'un symbole : daté si son heure se convertit, sinon **prouvé vivant** ou non.

L'heure d'un prix est celle du serveur. Quand l'écart avec UTC est en doute, elle est refusée, et c'est voulu : aucune
entrée ne part. Mais une fermeture due ne doit pas attendre la fin du doute. Elle n'a pas besoin de l'heure du prix,
seulement de savoir que ce prix vit encore. Cela se constate sans rien convertir :

- le repère brut du prix **a changé** entre deux lectures. « Changé », pas « avancé » : à l'automne, il recule ;
- **par symbole** : un prix qui bouge ne prouve rien pour un autre ;
- le changement est daté de la lecture **précédente**, à l'horloge monotone du poste : il a pu avoir lieu juste après
  elle. Un changement trouvé après un long silence ne prouve donc rien encore ;
- la première lecture après un démarrage ne prouve rien : il en faut une seconde, un moment plus tard.

``PriceReader.ready`` se demande **avant** de signer une fermeture ; la préparation revérifie. L'attente se dit tout de
suite, puis en critique dès que l'âge maximal du prix est passé, puis à intervalle régulier, et sa fin se dit aussi.

Une lecture en échec ou un prix impossible remonte tel quel. Rien n'est envoyé ici.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Protocol

from traderia.core.contracts import DataOrigin, Tick, TradingMode
from traderia.core.ports import BrokerTick
from traderia.mt5 import translate
from traderia.mt5.prepare import UndatedPrice
from traderia.mt5.timestamps import ClockError, TimestampNormalizer
from traderia.observability.logging import get_logger

REPEAT_SECONDS: Final = 60  # entre deux rappels critiques d'une même attente

_log = get_logger(__name__)


class PriceSource(Protocol):
    @property
    def data_origin(self) -> DataOrigin: ...

    def last_tick(self, symbol: str) -> BrokerTick: ...


@dataclass(frozen=True, slots=True)
class ReadPrice:
    """L'un ou l'autre ; ni l'un ni l'autre si le prix n'a pas été demandé."""

    tick: Tick | None = None
    undated: UndatedPrice | None = None


@dataclass(slots=True)
class _Seen:
    marker: int
    read_at: float
    changed_at: float | None = None


@dataclass(slots=True)
class _Wait:
    since: float
    asked_at: float
    told_at: float | None = None  # dernier rappel critique


class PriceReader:
    def __init__(
        self,
        broker: PriceSource,
        *,
        account_ref: str,
        mode: TradingMode,
        normalizer: TimestampNormalizer,
        monotonic: Callable[[], float],
        max_age_seconds: int,
    ) -> None:
        if max_age_seconds <= 0:
            raise ValueError("âge maximal d'un prix : strictement positif")
        self._broker = broker
        self._ref = account_ref
        self._mode = mode
        self._normalizer = normalizer
        self._monotonic = monotonic
        self._max_age = max_age_seconds
        self._seen: dict[str, _Seen] = {}
        self._waits: dict[str, _Wait] = {}

    def read(self, symbol: str) -> ReadPrice:
        raw = self._broker.last_tick(symbol)
        unchanged = self._observe(symbol, raw.time_msc)
        try:
            tick = translate.tick(
                raw,
                symbol=symbol,
                normalizer=self._normalizer,
                source=self._broker,
                mode=self._mode,
                account_ref=self._ref,
            )
        except (ClockError, OverflowError):  # écart en doute, ou repère brut hors de tout calendrier
            return ReadPrice(
                undated=UndatedPrice(
                    account_ref=self._ref,
                    symbol=symbol,
                    bid=raw.bid,
                    ask=raw.ask,
                    data_origin=translate.contract_origin(self._broker, self._mode),
                    unchanged_seconds=unchanged,
                )
            )
        return ReadPrice(tick=tick)

    def ready(self, symbol: str) -> bool:
        """Une fermeture peut-elle partir au prix de ce symbole, maintenant ?"""
        undated = self.read(symbol).undated
        if undated is None or undated.lives(self._max_age):
            self._tell_end(symbol)
            return True
        self._tell_wait(symbol)
        return False

    def _observe(self, symbol: str, marker: int) -> float | None:
        """Secondes écoulées depuis le dernier changement constaté ; ``None`` : aucun depuis le démarrage."""
        now, seen = self._monotonic(), self._seen.get(symbol)
        if seen is None:
            self._seen[symbol] = _Seen(marker, now)
            return None
        if marker != seen.marker:
            seen.marker, seen.changed_at = marker, seen.read_at
        seen.read_at = now
        return None if seen.changed_at is None else now - seen.changed_at

    # --- ce qui se dit

    def _tell_wait(self, symbol: str) -> None:
        now, wait = self._monotonic(), self._waits.get(symbol)
        if wait is None or now - wait.asked_at > REPEAT_SECONDS:  # la précédente s'est finie sans qu'on le demande
            self._waits[symbol] = _Wait(since=now, asked_at=now)
            _log.warning("undated_price.waiting", account_ref=self._ref, symbol=symbol)
            return
        wait.asked_at = now
        last = wait.told_at
        if now - wait.since > self._max_age and (last is None or now - last >= REPEAT_SECONDS):
            wait.told_at = now
            _log.critical(
                "undated_price.still", account_ref=self._ref, symbol=symbol, waited_seconds=int(now - wait.since)
            )

    def _tell_end(self, symbol: str) -> None:
        wait = self._waits.pop(symbol, None)
        if wait is not None:
            waited = int(self._monotonic() - wait.since)
            _log.info("undated_price.alive", account_ref=self._ref, symbol=symbol, waited_seconds=waited)


__all__ = ["REPEAT_SECONDS", "PriceReader", "PriceSource", "ReadPrice"]
