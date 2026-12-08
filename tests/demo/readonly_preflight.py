"""Contrôles préalables de la première lecture bornée d'un compte de démo, séparés du test sur terminal réel pour être
rejoués sur le terminal simulé (``tests/unit/test_mt5_readonly_preflight.py``).

Ordre imposé par le propriétaire :

1. terminal en premier : liaison au serveur, bouton « Algo Trading » relevé et jamais modifié, arrêt s'il est actif ;
2. ``account_info`` puis, AVANT tout autre contrôle et toute lecture de symbole, les droits de négociation :
   ``trade_allowed`` vrai signale un mot de passe maître probable et arrête la lecture. Faux, deux faits distincts sont
   rapportés : (a) la capacité constatée, des droits de négociation inactifs ; (b) le mode d'authentification, que
   l'API MT5 ne prouve pas et que seul le propriétaire déclare. Des droits inactifs ne prouvent jamais un mot de passe
   investisseur (décision du 2026-12-08 : « Le mot de passe investisseur est préférable ; présence d'une entrée ne
   prouve ni sa nature ni sa validité. ») ;
3. compte de démo, levier et serveur conformes à la configuration : tout écart arrête, rien n'est corrigé.

Les messages d'arrêt ne portent aucun identifiant (ni numéro de compte, ni serveur).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final, Protocol

from traderia.core.ports import BrokerAccountInfo, BrokerTerminalInfo
from traderia.mt5.accounts import DemoAccountConfig
from traderia.mt5.adapter import Mt5Broker

TRADING_RIGHTS_STOP: Final = "droits de négociation actifs (mot de passe maître probable) : arrêt"
TRADING_RIGHTS_INACTIVE: Final = "droits de négociation inactifs constatés"  # capacité constatée, rien de plus
AUTHENTICATION_NOT_PROVEN: Final = "non prouvé par l'API, déclaré par le propriétaire"


class Journal(Protocol):
    def __call__[R](self, operation: str, fn: Callable[[], R]) -> R: ...


@dataclass(frozen=True, slots=True)
class Preflight:
    terminal: BrokerTerminalInfo
    account: BrokerAccountInfo
    trading_capacity: str
    authentication_mode: str


def preflight(broker: Mt5Broker, expected: DemoAccountConfig, journal: Journal) -> Preflight:
    terminal = journal("terminal_info", broker.terminal_info)  # en premier : précondition du propriétaire
    assert terminal.connected, "terminal non relié : arrêt"
    assert not terminal.trade_allowed, "Algo Trading actif : arrêt"
    account = journal("account_info", broker.account_info)
    assert not account.trade_allowed, TRADING_RIGHTS_STOP  # avant toute autre lecture
    assert account.trade_mode_raw == 0, "compte non démo : arrêt"
    assert account.leverage == expected.expected_leverage, "levier différent de la valeur attendue : arrêt"
    assert account.server == expected.server, "serveur différent de la configuration : arrêt"
    return Preflight(
        terminal=terminal,
        account=account,
        trading_capacity=TRADING_RIGHTS_INACTIVE,
        authentication_mode=AUTHENTICATION_NOT_PROVEN,
    )
