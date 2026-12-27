"""Port de lecture du marché pour la collecte. La collecte n'importe pas ``traderia.mt5`` : le connecteur fournit une
implémentation (``traderia.mt5.feed.ConnectorFeed``, qui passe par le service, ses budgets et ses reçus), branchée par
l'amorçage ; les tests en fournissent une sur le FakeBroker.

Intervalles [début, fin) en UTC. Une lecture de ticks commence au début d'une milliseconde et rend, dans l'ordre de la
source, TOUS les ticks de chaque milliseconde de l'intervalle (le rang dans la milliseconde en dépend). Une lecture de
barres ne rend que des barres CLOSES. Une source XM joint le reçu de provenance des lignes rendues ; une source simulée
n'en joint aucun. Toute indisponibilité (session perdue, reconnexion en cours, budget épuisé ou indisponible) lève une
``BrokerError`` du noyau : rien n'est alors rendu ni écrit. Une source dont l'heure n'est pas connue à tout instant
refuse de même un intervalle qu'elle ne sait pas dater (``BrokerClockError``) ; ``TimedFeed`` dit ce qui reste lisible.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.market import Bar, Tick, Timeframe
from traderia.core.provenance import ProvenanceReceipt


class AttestedTicks(Protocol):
    @property
    def rows(self) -> tuple[Tick, ...]: ...

    @property
    def receipt(self) -> ProvenanceReceipt | None: ...


class AttestedBars(Protocol):
    @property
    def rows(self) -> tuple[Bar, ...]: ...

    @property
    def receipt(self) -> ProvenanceReceipt | None: ...


class MarketFeed(Protocol):
    @property
    def data_origin(self) -> DataOrigin: ...

    @property
    def account_ref(self) -> str: ...

    def ticks(self, symbol: str, start: datetime, end: datetime) -> AttestedTicks: ...

    def bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> AttestedBars: ...


@runtime_checkable
class TimedFeed(Protocol):
    """Ce qu'ajoute une source dont l'heure n'est pas connue à tout instant. Facultatif : sans lui, un lot en partie
    lisible est refusé en entier, jamais lu à tort. La relève de ce flux s'arrête alors devant lui, à chaque passage, et
    le nomme dans ``StepReport.time_refused``."""

    def readable(self, start: datetime, end: datetime) -> tuple[tuple[datetime, datetime], ...]: ...
