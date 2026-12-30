"""Règle du verrou du gardien au protocole 2 (ADR 0051), sous forme exécutable et sans contrat ni fichier.

``LockMemory`` est la règle pure de ``mql5/Include/TraderIA/LockRule.mqh``. Ce n'est **pas** l'Expert Advisor : rien ici
ne prouve le code MQL5 ni le comportement du terminal.

Le gardien ne baisse jamais son verrou seul. Un verrou n'est **reconnu** que par un battement qui, à la fois :

- est écrit strictement après la prise du verrou, à la seconde ;
- publie un niveau au moins égal ;
- **désigne ce verrou** par ``lock_seen`` : même origine et même instant, texte pour texte (``names_lock``). Un
  battement qui désigne un autre verrou de même niveau, ou aucun, ne reconnaît rien : le verrou tenu est réécrit.

Le couple (origine, instant) ne désigne qu'un verrou : l'origine d'un verrou posé par le gardien porte la marque de
l'événement (``own_lock_origin``), que ni un redémarrage ni un recul de l'horloge ne font revenir.

``run_script`` joue un cas de ``GuardianSelfTest.mq5`` : les mêmes textes sont joués dans MetaTrader et ici.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

LEVEL_NONE = 0
LEVEL_PAUSE = 1
LEVEL_CLOSE = 2
CONFIRMING_BEATS = 2
REWRITE_AFTER_SECONDS = 15  # H-GUARD-03
OWN_ORIGIN_PREFIX = "GUARDIAN-"
ORIGIN_MAX = 40  # LockFile.origin
STALE_SECONDS_MAX = 600  # GuardianRules.heartbeat_stale_seconds, borne haute


class LockStep(Enum):
    KEPT = "LOCK_KEPT"
    TAKEN = "LOCK_TAKEN"
    DROPPED = "LOCK_DROPPED"
    REWRITE = "LOCK_REWRITE"


@dataclass(frozen=True)
class LockRecord:
    level: int = LEVEL_NONE
    since: str = ""  # gardé tel qu'écrit : jamais relu en date, jamais réécrit autrement
    origin: str = ""
    reason: str = ""


NO_LOCK = LockRecord()


@dataclass(frozen=True)
class BeatRecord:
    seq: int
    written: int  # secondes UTC, arrondies vers le bas
    level: int
    seen: tuple[str, str] | None = None  # lock_seen : (origin, since_utc), ou nul


def names_lock(beat: BeatRecord, held: LockRecord) -> bool:
    """Le battement désigne-t-il ce verrou, et lui seul ? Seul endroit qui compare un couple."""
    return beat.seen is not None and held.level != LEVEL_NONE and beat.seen == (held.origin, held.since)


def own_lock_origin(token: int, now_ms: int) -> str:
    """Origine d'un verrou posé par le gardien : jeton de l'instance et horloge monotone. Ni login ni serveur."""
    return f"{OWN_ORIGIN_PREFIX}{token}-{now_ms}"


def published_beat_age(*, seen: bool, age: int) -> int:
    """Âge du battement écrit dans l'état. Aucun battement lu depuis le démarrage : plus que tout seuil permis, pour que
    le connecteur refuse les entrées. Le gardien, lui, décide de son verrou sur l'attente réelle."""
    if not seen and age <= STALE_SECONDS_MAX:
        return STALE_SECONDS_MAX + 1
    return age


class LockMemory:
    def __init__(self) -> None:
        self.held = NO_LOCK
        self._held_since = 0
        self.acknowledged = False
        self._weaker_since: int | None = None
        self._beats = 0
        self._last_beat = -1

    def _forget_drop(self) -> None:
        self._weaker_since = None
        self._beats = 0
        self._last_beat = -1

    def hold(self, lock: LockRecord, now: int) -> None:
        self._forget_drop()
        if lock == self.held:
            return
        self.held = lock
        self._held_since = now
        self.acknowledged = False

    def rewritten(self) -> None:
        self._forget_drop()

    def step(self, readable: bool, found: LockRecord, beat: BeatRecord | None, now: int) -> LockStep:
        if (
            beat is not None
            and beat.written > self._held_since
            and beat.level >= self.held.level
            and names_lock(beat, self.held)
        ):
            self.acknowledged = True
        if not readable:
            return LockStep.KEPT
        if self.held.level == LEVEL_NONE or found.level >= self.held.level:
            changed = found != self.held
            self.hold(found, now)
            return LockStep.TAKEN if changed else LockStep.KEPT
        if not self.acknowledged:
            return LockStep.REWRITE
        if self._weaker_since is None:
            self._weaker_since = now
        if beat is not None and beat.written > self._weaker_since:
            if beat.level > found.level:
                self._beats = 0
                self._last_beat = -1
            elif beat.seq != self._last_beat:
                self._beats += 1
                self._last_beat = beat.seq
        if self._beats >= CONFIRMING_BEATS:
            self.hold(found, now)
            return LockStep.DROPPED
        if now - self._weaker_since >= REWRITE_AFTER_SECONDS:
            return LockStep.REWRITE
        return LockStep.KEPT


# --- cas joués à l'identique dans l'auto-test MQL5 --------------------------------------------------------------------


def _lock(level: str, name: str) -> LockRecord:
    """``name`` = « origine/instant » ; « - » pour aucun verrou."""
    if int(level) == LEVEL_NONE:
        return NO_LOCK
    origin, since = name.split("/")
    return LockRecord(level=int(level), since=since, origin=origin)


def run_script(script: str) -> str:
    """Étapes séparées par « ; », champs par « , » :

    - ``H,niveau,nom,instant`` : le gardien tient ce verrou depuis cet instant ;
    - ``S,lisible,niveau,nom,seq,écrit,niveau du battement,nom désigné,instant`` : un passage ; ``seq`` = -1 sans
      battement, « - » sans verrou désigné ;
    - ``R`` : le verrou tenu vient d'être réécrit.

    Rend l'issue de chaque passage, puis le niveau et le nom du verrou tenu à la fin."""
    memory = LockMemory()
    steps = []
    for part in script.split(";"):
        fields = part.split(",")
        if fields[0] == "H":
            memory.hold(_lock(fields[1], fields[2]), int(fields[3]))
        elif fields[0] == "R":
            memory.rewritten()
        else:
            assert fields[0] == "S" and len(fields) == 9, part
            seq = int(fields[4])
            seen = None if fields[7] == "-" else (fields[7].split("/")[0], fields[7].split("/")[1])
            beat = BeatRecord(seq, int(fields[5]), int(fields[6]), seen) if seq >= 0 else None
            outcome = memory.step(fields[1] == "1", _lock(fields[2], fields[3]), beat, int(fields[8]))
            steps.append(outcome.value.removeprefix("LOCK_"))
    held = memory.held
    name = "-" if held.level == LEVEL_NONE else f"{held.origin}/{held.since}"
    return f"{','.join(steps)}:{held.level}:{name}"
