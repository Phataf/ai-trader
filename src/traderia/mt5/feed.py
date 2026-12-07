"""Source de marché de la collecte, côté connecteur (jalon 1.5).

Implémente le port ``traderia.collect.feed.MarketFeed`` (sans l'importer : typage structurel), en passant par le service
du connecteur : fil d'appel unique, ordonnanceur à priorités (``COLLECTION``), budgets de requêtes (catégorie
``HISTORY``), attestation de la session et reçu de provenance des lignes rendues pour une source XM. Les bornes UTC
deviennent des valeurs brutes du serveur par la normalisation configurée (jamais un ``datetime`` naïf).

Indisponibilité : l'erreur du service (``BrokerError`` : session perdue, reconnexion en cours, budget épuisé ou
indisponible) remonte telle quelle ; un délai d'attente dépassé lève ``FeedTimeoutError``. Rien n'est alors rendu.
"""

from __future__ import annotations

from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from datetime import datetime

from traderia.core.contracts.enums import DataOrigin, RequestCategory, TradingMode
from traderia.core.contracts.market import Bar, Tick, Timeframe
from traderia.core.ports import BrokerError
from traderia.core.provenance import OriginSource

from . import translate
from .adapter import Mt5Broker
from .scheduler import CallPriority
from .service import AttestedRows, ConnectorService
from .timestamps import TimestampNormalizer


class FeedTimeoutError(BrokerError):
    """La lecture n'a pas abouti dans le délai : rien n'est rendu (elle peut encore s'exécuter, sans effet)."""


@dataclass(frozen=True, slots=True)
class ConnectorFeed:
    service: ConnectorService
    source: OriginSource  # l'adaptateur : provenance déclarée, jamais choisie ici
    normalizer: TimestampNormalizer
    mode: TradingMode
    account_ref: str
    timeout_seconds: float = 60.0

    @property
    def data_origin(self) -> DataOrigin:
        return self.source.data_origin

    def _raw_msc(self, moment: datetime) -> int:
        return self.normalizer.to_raw(moment) * 1000 + moment.microsecond // 1000

    def ticks(self, symbol: str, start: datetime, end: datetime) -> AttestedRows[Tick]:
        start_msc, end_msc = self._raw_msc(start), self._raw_msc(end)

        def read(broker: Mt5Broker) -> tuple[Tick, ...]:
            columns = broker.ticks_range(symbol, start_msc, end_msc)
            return translate.ticks(
                columns,
                symbol=symbol,
                source=broker,
                mode=self.mode,
                account_ref=self.account_ref,
                normalizer=self.normalizer,
            )

        future = self.service.read_rows(
            CallPriority.COLLECTION, RequestCategory.HISTORY, "copy_ticks_range", read, symbol=symbol
        )
        return self._wait(future)

    def bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> AttestedRows[Bar]:
        start_raw, end_raw = self.normalizer.to_raw(start), self.normalizer.to_raw(end)

        def read(broker: Mt5Broker) -> tuple[Bar, ...]:
            columns = broker.bars_range(symbol, timeframe, start_raw, end_raw)
            return translate.bars(
                columns,
                symbol=symbol,
                timeframe=timeframe,
                source=broker,
                mode=self.mode,
                account_ref=self.account_ref,
                normalizer=self.normalizer,
            )

        future = self.service.read_rows(
            CallPriority.COLLECTION, RequestCategory.HISTORY, "copy_rates_range", read, symbol=symbol
        )
        return self._wait(future)

    def _wait[R: (Tick, Bar)](self, future: Future[AttestedRows[R]]) -> AttestedRows[R]:
        try:
            return future.result(timeout=self.timeout_seconds)
        except FutureTimeoutError as exc:
            raise FeedTimeoutError("lecture de collecte sans réponse dans le délai") from exc
