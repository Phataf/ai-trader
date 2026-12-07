"""Séparation des provenances (règle absolue 8), dans le noyau pour servir au connecteur comme à la collecte (qui
n'importe pas ``traderia.mt5``). Proposée par l'ADR 0034 ; adaptée au type d'environnement à son acceptation.

Le connecteur et la collecte ne choisissent jamais la provenance d'une donnée : ils la lisent sur le port
(``MarketDataPort.data_origin``), qui la déclare sans paramètre de configuration possible :

- ``FakeBroker`` déclare ``SIMULATED`` (propriété en lecture seule, sans option de construction) ;
- l'adaptateur MetaTrader5 (jalon 1.4) déclare ``XM_DEMO`` seulement après la vérification du compte connecté.

``operational_origin`` est le seul passage vers une provenance XM sur les contrats opérationnels (``SymbolSpec``,
``AccountSnapshot``, ``DealRecord``, ``TradeRecord``…) : il refuse une source simulée ou externe, et une source XM d'un
autre mode que celui configuré. Depuis les contrats v2 (ADR 0034), une donnée simulée porte ``SIMULATED`` jusque dans
ces contrats, en démo seulement ; la base ``OPERATIONAL`` la refusera (migration ``0003``), et les tests ne
construisent ``XM_DEMO`` que dans une liste fermée de fichiers (``tests/unit/test_xm_label_guard.py``). Les magasins
rangent le simulé à part (``origin=SIMULATED``) et les lectures exigent des provenances nommées.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from .contracts.enums import XM_ORIGINS, DataOrigin, TradingMode


class OriginSource(Protocol):
    """Toute source qui déclare sa provenance : ``MarketDataPort``, ``BrokerPort``."""

    @property
    def data_origin(self) -> DataOrigin: ...


class ProvenanceError(RuntimeError):
    """Une donnée d'une source non XM, ou d'un autre mode, allait devenir une donnée opérationnelle XM."""


def expected_xm_origin(mode: TradingMode) -> DataOrigin:
    return DataOrigin.XM_REAL if mode is TradingMode.REAL else DataOrigin.XM_DEMO


def operational_origin(port: OriginSource, mode: TradingMode) -> DataOrigin:
    """Provenance XM à porter sur les contrats construits depuis ``port`` pour un compte du mode ``mode``.

    Lève ``ProvenanceError`` si le port n'est pas une source XM (``SIMULATED``, ``EXTERNAL_HISTORICAL``) ou si sa
    provenance ne correspond pas au mode configuré."""
    declared = port.data_origin
    if declared not in XM_ORIGINS:
        raise ProvenanceError(f"source {declared.value} : aucune donnée opérationnelle XM ne peut en être tirée")
    if declared is not expected_xm_origin(mode):
        raise ProvenanceError("provenance de la source incohérente avec le mode configuré")
    return declared


class EnvironmentKind(StrEnum):
    """Type d'environnement d'une base (ADR 0034 §3), inscrit par la migration ``0003`` et jamais modifiable."""

    OPERATIONAL = "OPERATIONAL"  # base des services : données XM seulement dans la chaîne d'exécution
    SIMULATION = "SIMULATION"  # tests, rejeux, essais de l'agent et du contrôle : données SIMULATED seulement


def environment_refusal(port_origin: DataOrigin, kind: EnvironmentKind) -> str | None:
    """Raison de refuser de démarrer un service dont le port déclare ``port_origin`` sur une base de type ``kind``
    (``None`` : compatible). Port XM sur base ``OPERATIONAL`` ; port ``SIMULATED`` sur base ``SIMULATION`` ; tout
    autre couple est refusé, y compris un historique externe, qui n'alimente jamais la chaîne d'exécution."""
    if kind is EnvironmentKind.OPERATIONAL and port_origin in XM_ORIGINS:
        return None
    if kind is EnvironmentKind.SIMULATION and port_origin is DataOrigin.SIMULATED:
        return None
    return f"source {port_origin.value} incompatible avec une base {kind.value}"
