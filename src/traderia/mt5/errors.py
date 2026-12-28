"""Erreurs du connecteur MT5 : codes de ``last_error()`` du paquet MetaTrader5, classés en temporaires (reconnexion
avec attente croissante) ou permanents (aucune nouvelle tentative automatique : alerte et intervention).

Classement prudent (hypothèse H-MT5-04, ``docs/runbook/xm-facts.md``) : un code inconnu est PERMANENT, pour ne jamais
boucler sur une erreur mal comprise (identifiants refusés, par exemple, qui pourraient verrouiller le compte).
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import IntEnum, StrEnum
from types import MappingProxyType
from typing import Final

from traderia.core.ports import BrokerConnectionError, BrokerDisconnectedError, BrokerError, BrokerOrder
from traderia.core.provenance import ProvenanceError


class Mt5LastError(IntEnum):
    """Codes de ``MetaTrader5.last_error()``."""

    RES_S_OK = 1
    RES_E_FAIL = -1
    RES_E_INVALID_PARAMS = -2
    RES_E_NO_MEMORY = -3
    RES_E_NOT_FOUND = -4
    RES_E_INVALID_VERSION = -5
    RES_E_AUTH_FAILED = -6
    RES_E_UNSUPPORTED = -7
    RES_E_AUTO_TRADING_DISABLED = -8
    RES_E_INTERNAL_FAIL = -10000
    RES_E_INTERNAL_FAIL_SEND = -10001
    RES_E_INTERNAL_FAIL_RECEIVE = -10002
    RES_E_INTERNAL_FAIL_INIT = -10003
    RES_E_INTERNAL_FAIL_CONNECT = -10004
    RES_E_INTERNAL_FAIL_TIMEOUT = -10005


class ErrorKind(StrEnum):
    TRANSIENT = "TRANSIENT"  # nouvelle tentative permise, avec attente croissante et plafond
    PERMANENT = "PERMANENT"  # aucune tentative automatique : alerte, intervention


TRANSIENT_ERRORS: Final = frozenset(
    {
        Mt5LastError.RES_E_FAIL,
        Mt5LastError.RES_E_NO_MEMORY,
        Mt5LastError.RES_E_INTERNAL_FAIL,
        Mt5LastError.RES_E_INTERNAL_FAIL_SEND,
        Mt5LastError.RES_E_INTERNAL_FAIL_RECEIVE,
        Mt5LastError.RES_E_INTERNAL_FAIL_INIT,
        Mt5LastError.RES_E_INTERNAL_FAIL_CONNECT,
        Mt5LastError.RES_E_INTERNAL_FAIL_TIMEOUT,
    }
)
"""Défaillances de la liaison avec le terminal ou du terminal lui-même."""


def classify_error(code: int) -> ErrorKind:
    """Temporaire seulement pour les codes listés ; tout autre code (identifiants, paramètres, version, code inconnu)
    est permanent."""
    return ErrorKind.TRANSIENT if code in TRANSIENT_ERRORS else ErrorKind.PERMANENT


class Mt5Error(BrokerError):
    """Échec d'un appel au paquet MetaTrader5 ; conserve le code brut et son classement. Le message du terminal n'est
    pas repris (il pourrait citer la demande)."""

    def __init__(self, operation: str, code: int) -> None:
        super().__init__(f"{operation} : échec MT5 (code {code})")
        self.operation = operation
        self.code = code
        self.kind = classify_error(code)


class Mt5ConnectionError(BrokerConnectionError):
    """``initialize`` refusé : terminal absent, identifiants refusés, serveur injoignable."""

    def __init__(self, code: int) -> None:
        super().__init__(f"connexion au terminal refusée (code {code})")
        self.code = code
        self.kind = classify_error(code)


class AccountVerificationError(BrokerConnectionError):
    """Le compte connecté n'est pas celui de la configuration de démo, ou n'est pas un compte de démo : la session est
    fermée aussitôt, avant toute autre requête. Jamais de nouvelle tentative automatique."""

    def __init__(self, reasons: tuple[str, ...]) -> None:
        super().__init__("compte refusé : " + ", ".join(reasons))
        self.reasons = reasons
        self.kind = ErrorKind.PERMANENT


class NotVerifiedError(BrokerError):
    """Requête refusée : le compte connecté n'a pas encore été vérifié."""


class UnofficialModuleError(BrokerError):
    """Le module fourni n'est pas le paquet officiel MetaTrader5 alors que la provenance XM était exigée."""


class AttestationError(BrokerError, ProvenanceError):
    """Une lecture ne peut pas être attestée : session perdue ou renouvelée pendant la lecture, compte non vérifié, ou
    identité du compte différente au moment de l'attestation. Les données lues ne doivent pas être enregistrées comme
    une observation XM."""


TERMINAL_ERRORS: Final = (BrokerDisconnectedError, BrokerConnectionError, AttestationError, NotVerifiedError)
"""Le terminal, sa liaison, ou une session qui n'est plus celle qu'on a vérifiée : plus que l'appel manqué."""


class UnsupportedBrokerValueError(BrokerError):
    """Valeur rapportée par le terminal hors du périmètre du port (type d'ordre stop-limit posé à la main, par
    exemple) : anomalie à remonter, jamais ignorée."""


class UnknownOrder(StrEnum):
    STOP_LIMIT = "STOP_LIMIT"  # se retire à la main ; exécuté, il donnera son numéro à sa position
    CLOSE_BY = "CLOSE_BY"  # fermeture par une position opposée : ne deviendra pas une position
    CHANGING = "CHANGING"  # en cours d'ajout, de modification ou de retrait : passager
    OTHER = "OTHER"  # valeur que personne n'attend


class UnknownOrdersError(UnsupportedBrokerValueError):
    """La liste des ordres en attente en montre un que le programme ne connaît pas. Elle porte les autres."""

    def __init__(self, *, readable: tuple[BrokerOrder, ...], unknown: Mapping[int, UnknownOrder]) -> None:
        super().__init__(f"ordres en attente inconnus : {', '.join(map(str, sorted(unknown)))}")
        self.readable = readable
        self.unknown = MappingProxyType(dict(unknown))


class WrongThreadError(RuntimeError):
    """Appel au terminal hors du fil unique du connecteur (ADR 0003)."""
