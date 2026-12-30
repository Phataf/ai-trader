"""Silence du programme vu par le gardien, sous forme exécutable, sans contrat, ni fichier, ni horloge.

C'est la règle pure de ``mql5/Include/TraderIA/LockRule.mqh`` (``SilencePass``, ``SilenceActs``, ``AbleState``,
``SignOfLife`` et ``ScheduleClosed``). Ce n'est **pas** l'Expert Advisor : rien ici ne prouve le code MQL5 ni le
comportement du terminal.

Avec ``on_heartbeat_stale: CLOSE_ALL``, le gardien pose son verrou quand le programme se tait trop longtemps.
Il compte :

- le temps où **lui-même tourne** : chaque passage ajoute le temps écoulé depuis le précédent, 5 s au plus. L'heure
  écrite dans le battement ne sert pas : ni une veille, ni un recul de l'horloge, ni un vieux fichier ne ferment rien ;
- sans compter quand le marché est **sûrement** fermé pour tout ce qui est à fermer : le compte garde alors sa valeur ;
- depuis le dernier battement nouveau d'un programme **en état d'agir** (``CONNECTED`` ou ``DEGRADED``).

Il n'agit que s'il y a quelque chose à fermer. L'alerte ``HEARTBEAT_STALE`` et l'âge publié ne suivent pas cette règle.

``run_silence`` joue un cas de ``GuardianSelfTest.mq5`` : les mêmes textes sont joués dans MetaTrader et ici.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

SILENCE_STEP_MAX_MS = 5000  # H-GUARD-08
DAY_SECONDS = 86400
ABLE_STATES = frozenset({"CONNECTED", "DEGRADED"})
NO_BEAT = "-"


def able_state(state: str) -> bool:
    """Un programme dans cet état peut-il encore fermer, ou compter lui-même une coupure de la base ?"""
    return state in ABLE_STATES


@dataclass(frozen=True)
class Beat:
    """Ce que la règle regarde d'un battement lu. ``written`` le distingue du précédent, sans jamais le dater."""

    seq: int
    written: int  # secondes UTC
    state: str


def sign_of_life(last: Beat | None, beat: Beat) -> bool:
    """Un battement autre que le dernier lu, d'un programme en état d'agir. ``last`` : le dernier lu, quels que soient
    son état et sa date ; ``None`` avant la première lecture."""
    return able_state(beat.state) and (last is None or (beat.seq, beat.written) != (last.seq, last.written))


@dataclass
class Silence:
    last_ms: int  # horloge monotone du dernier passage
    counted_ms: int = 0

    def run(self, now_ms: int, *, life: bool, closed: bool) -> None:
        """Un passage. ``life`` : un battement nouveau d'un programme en état d'agir ; ``closed`` : marché sûrement
        fermé pour toutes les positions et tous les ordres."""
        step = now_ms - self.last_ms
        self.last_ms = now_ms
        if life:
            self.counted_ms = 0
            return
        if closed or step <= 0:
            return
        self.counted_ms += min(step, SILENCE_STEP_MAX_MS)

    def acts(self, stale_seconds: int, to_close: int) -> bool:
        return to_close > 0 and self.counted_ms >= stale_seconds * 1000


def schedule_closed(second: int, opened: Sequence[int], ended: Sequence[int], week_sessions: int) -> bool:
    """Vrai seulement si les horaires du courtier disent fermé à cette seconde de la journée du serveur.

    ``week_sessions`` : séances lues sur la semaine entière. Aucune : les horaires ne se lisent pas, donc rien n'est
    sûr. Un jour vide dans une semaine qui a des séances est un jour fermé. Une fin égale ou antérieure au début vaut
    minuit."""
    if week_sessions <= 0 or len(opened) != len(ended):
        return False
    for start, end in zip(opened, ended, strict=True):
        begin = start % DAY_SECONDS
        finish = end % DAY_SECONDS
        if finish <= begin:
            finish = DAY_SECONDS
        if begin <= second < finish:
            return False
    return True


# --- cas joués à l'identique dans l'auto-test MQL5 --------------------------------------------------------------------


def run_silence(stale_seconds: int, script: str) -> str:
    """Étapes séparées par « ; » : ``passages,pas en ms,état,fermé,à fermer``.

    ``état`` : celui d'un battement nouveau à chacun de ces passages, « - » sans battement nouveau ; ``fermé`` : 1 si le
    marché est sûrement fermé ; ``à fermer`` : positions et ordres en attente. Le gardien démarre à l'instant 0.

    Rend ``ACT`` ou ``WAIT`` au dernier passage de chaque étape, puis le compte en millisecondes. Une étape où le
    gardien agit avant son dernier passage rend ``EARLY``."""
    now = 0
    silence = Silence(last_ms=0)
    outcomes = []
    for part in script.split(";"):
        passes, step, state, closed, to_close = part.split(",")
        outcome = "WAIT"
        for index in range(int(passes)):
            now += int(step)
            silence.run(now, life=able_state(state), closed=closed == "1")
            if silence.acts(stale_seconds, int(to_close)):
                outcome = "ACT" if index + 1 == int(passes) and outcome == "WAIT" else "EARLY"
        outcomes.append(outcome)
    return f"{','.join(outcomes)}:{silence.counted_ms}"
