"""Exclusivité du gardien par identité de compte (décision E4, préalable P2), sous forme exécutable.

``lease_action`` est la règle pure de ``mql5/Include/TraderIA/LeaseRule.mqh`` ; ``GuardianLease`` transcrit le passage
``ClaimLease`` de ``mql5/Experts/TraderIA/Guardian.mq5`` sur des variables globales du terminal simulées
(``TerminalVariables``). Ce n'est **pas** l'Expert Advisor : rien ici ne prouve le code MQL5 ni le comportement du
terminal (hypothèse H-GUARD-07, à éprouver à l'étape 5 du protocole de qualification).

Le bail tient dans **une** variable globale temporaire du terminal, nommée par une empreinte du login et du serveur :
sa valeur est ``jeton * 2**32 + échéance`` (secondes depuis le démarrage du poste), 0 quand il est libre. Elle ne change
que par comparaison-échange (``GlobalVariableSetOnCondition``) : une reprise et un renouvellement ne peuvent pas réussir
tous les deux. Le jeton est tiré une fois par instance d'un compteur du même compte, lui aussi par comparaison-échange.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from enum import Enum

LEASE_SECONDS = 10  # un titulaire muet aussi longtemps peut être remplacé
LEASE_TOKEN_LIMIT = 2**20
LEASE_EXPIRY_SPAN = 2**32  # jeton * 2**32 + échéance < 2**52 : exact dans un double
LEASE_DRAW_ATTEMPTS = 10
LEASE_NAME_PREFIX = "tia_guardian_"
LEASE_NAME_HEX = 24
LEASE_EVENTS = (
    "LEASE_ACQUIRED",
    "GUARDIAN_NOT_EXCLUSIVE",
    "GUARDIAN_EXCLUSIVITY_LOST",
    "LEASE_UNREADABLE",
    "LEASE_WRITE_FAILED",
    "LEASE_TOKEN_UNAVAILABLE",
)


class LeaseState(Enum):
    WAITING = "LEASE_WAITING"  # ne tient rien : peut prendre un bail libre ou échu
    OWNER = "LEASE_OWNER"  # tient le bail : seul gardien de ce compte qui agit
    LOST = "LEASE_LOST"  # l'a tenu et l'a perdu : pour de bon, il ne se bat jamais


class LeaseAction(Enum):
    ACQUIRE = "LEASE_ACQUIRE"
    RENEW = "LEASE_RENEW"
    REFUSE = "LEASE_REFUSE"
    LOSE = "LEASE_LOSE"
    STAY_LOST = "LEASE_STAY_LOST"


def lease_word(token: int, expiry: int) -> int:
    return token * LEASE_EXPIRY_SPAN + expiry


def lease_token(word: int) -> int:
    return word // LEASE_EXPIRY_SPAN


def lease_expiry(word: int) -> int:
    return word % LEASE_EXPIRY_SPAN


def lease_valid(word: int) -> bool:
    """0 est un bail libre ; toute autre valeur que la règle n'écrit pas est tenue par un inconnu."""
    return word > 0 and 1 <= lease_token(word) < LEASE_TOKEN_LIMIT


def lease_action(state: LeaseState, token: int, held: int, found: int, now: int) -> LeaseAction:
    """token : jeton propre ; held : dernier mot écrit par ce gardien ; found : mot lu ; now : secondes du poste."""
    if state is LeaseState.LOST:
        return LeaseAction.STAY_LOST
    if state is LeaseState.OWNER:
        return LeaseAction.RENEW if found == held else LeaseAction.LOSE  # en retard mais intact : toujours le sien
    if found == 0:
        return LeaseAction.ACQUIRE
    if not lease_valid(found):
        return LeaseAction.REFUSE
    if lease_expiry(found) <= now or lease_token(found) == token:
        return LeaseAction.ACQUIRE
    return LeaseAction.REFUSE


def account_key(login: int, server: str) -> str:
    """Identité effective du compte. Le MQL5 hache sa propre chaîne : seule compte l'égalité dans un même terminal."""
    return hashlib.sha256(f"traderia-guardian|{login}|{server}".encode()).hexdigest()


def lease_name(key: str) -> str:
    return LEASE_NAME_PREFIX + key[:LEASE_NAME_HEX]


class TerminalVariables:
    """Variables globales temporaires d'un terminal : doubles, seule ``set_on_condition`` est atomique."""

    def __init__(self) -> None:
        self.values: dict[str, float] = {}
        self.unreadable: set[str] = set()
        self.failing_writes: set[str] = set()

    def check(self, name: str) -> bool:
        return name in self.values

    def temp(self, name: str) -> bool:
        self.values.setdefault(name, 0.0)
        return True

    def get(self, name: str) -> float | None:
        if name in self.unreadable or name not in self.values:
            return None
        return self.values[name]

    def set_on_condition(self, name: str, value: float, check: float) -> bool:
        if name in self.failing_writes or self.values.get(name) != check:
            return False
        self.values[name] = value
        return True


@dataclass
class GuardianLease:
    variables: TerminalVariables
    key: str
    token: int = 0
    word: int = 0
    state: LeaseState = LeaseState.WAITING
    refused: bool = False
    events: list[str] = field(default_factory=list)
    alerts: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return lease_name(self.key)

    def _read(self, name: str) -> int | None:
        """None : rien de sûr n'a été lu. -1 : une valeur que la règle n'écrit jamais."""
        if not self.variables.check(name) and not self.variables.temp(name) and not self.variables.check(name):
            return None
        value = self.variables.get(name)
        if value is None:
            return None
        if 0.0 <= value < float(LEASE_TOKEN_LIMIT) * float(LEASE_EXPIRY_SPAN) and value == math.floor(value):
            return int(value)
        return -1

    def _draw_token(self) -> bool:
        if self.token != 0:
            return True
        name = self.name + "_n"
        for _ in range(LEASE_DRAW_ATTEMPTS):
            last = self._read(name)
            if last is None or last < 0 or last + 1 >= LEASE_TOKEN_LIMIT:
                return False
            if self.variables.set_on_condition(name, float(last + 1), float(last)):
                self.token = last + 1
                return True
        return False

    def _lose(self) -> None:
        if self.state is not LeaseState.LOST:
            self.alerts.append("exclusivity lost")
        self.state = LeaseState.LOST
        self.events.append("GUARDIAN_EXCLUSIVITY_LOST")

    def _refuse(self) -> None:
        if not self.refused:
            self.alerts.append("another guardian holds this account")
        self.refused = True
        self.events.append("GUARDIAN_NOT_EXCLUSIVE")

    def claim(self, now: int) -> bool:
        """Avant chaque passage, chaque requête et chaque écriture : vrai seulement pour le titulaire."""
        if self.state is LeaseState.LOST:
            return False
        if not self._draw_token():
            self.events.append("LEASE_TOKEN_UNAVAILABLE")
            return False
        found = self._read(self.name)
        if found is None:
            self.events.append("LEASE_UNREADABLE")
            return False
        action = lease_action(self.state, self.token, self.word, found, now)
        if action in (LeaseAction.LOSE, LeaseAction.STAY_LOST):
            self._lose()
            return False
        if action is LeaseAction.REFUSE:
            self._refuse()
            return False
        return self._write(action, found, now)

    def _write(self, action: LeaseAction, found: int, now: int) -> bool:
        word = lease_word(self.token, now + LEASE_SECONDS)
        if self.variables.set_on_condition(self.name, float(word), float(found)):
            if self.state is not LeaseState.OWNER:
                self.events.append("LEASE_ACQUIRED")
            self.state = LeaseState.OWNER
            self.word = word
            self.refused = False
            return True
        again = self._read(self.name)
        if again is None or again == found:
            self.events.append("LEASE_WRITE_FAILED")
            return False
        if action is LeaseAction.RENEW:
            self._lose()  # remplacé entre la lecture et l'écriture
        else:
            self._refuse()
        return False

    def may_send(self, now: int) -> bool:
        return self.claim(now)

    def release(self, *, keeps_instance: bool = False) -> None:
        """``OnDeinit`` : un changement de graphique ou de paramètres garde l'instance et son bail."""
        if keeps_instance:
            return
        if self.state is LeaseState.OWNER:
            self.variables.set_on_condition(self.name, 0.0, float(self.word))  # libéré seulement s'il est encore à lui
        if self.state is not LeaseState.LOST:
            self.state = LeaseState.WAITING
            self.word = 0

    def account_changed(self) -> None:
        """Autre identité de compte sous un gardien en marche : il perd l'exclusivité, sans toucher à la variable."""
        self._lose()
