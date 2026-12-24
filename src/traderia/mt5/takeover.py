"""Reprise contrôlée du bail d'un terminal par un successeur (risque A, plan v2.3) : machine à états pure.

Aucune entrée-sortie, aucune horloge lue ici : l'appelant passe l'instant de SA propre horloge monotone. Ni horloge
murale, ni heure de la base : une avance de l'horloge de la base peut faire prendre le bail trop tôt (le battement
suivant de l'ancien détenteur est alors refusé par la génération, et il est exclu), jamais raccourcir le silence.

Le successeur qui prend la génération n'envoie rien, ni entrée ni sortie, avant deux conditions, dans cet ordre :

1. **Silence** : ``SILENCE_SECONDS`` de silence monotone depuis la prise, soit la fenêtre d'envoi
   (``LEASE_SEND_WINDOW_SECONDS``, 20 s) plus le délai de retour d'``order_send`` (H-MT5-SEND-TIMEOUT, non mesuré :
   borne retenue, égale au délai de connexion de l'adaptateur, 60 s). **Aucun mécanisme n'impose cette borne** : ni le
   paquet ``MetaTrader5`` ni l'adaptateur ne bornent ``order_send``, et l'envoi au serveur est fait par le terminal, un
   processus distinct. Si elle tient, un envoi que l'ancien détenteur aurait commencé sous une preuve encore valide a,
   à ce terme, atteint le courtier ou échoué. **Ce silence est une attente, pas une preuve de l'exclusion effective de
   l'ancien processus** : un processus figé entre le contrôle de la fenêtre et ``order_send`` peut envoyer plus tard,
   sans limite connue, et son exclusion locale n'a lieu qu'à son prochain appel à la base. Le filet contre un envoi
   tardif est la réconciliation (point 2) : il y apparaît comme une commande rapprochée ou comme une position inconnue,
   alerte et entrées bloquées.
2. **Réconciliation complète** (positions, ordres en attente, historique ; commandes ``UNKNOWN`` de l'ancienne
   génération rapprochées par leur commentaire), commencée après le silence et finie dans son budget
   (``RECONCILIATION_BUDGET_SECONDS``). Tout ou rien : une réconciliation incomplète, hors budget ou commencée trop tôt
   ne laisse rien. Une commande non rapprochée garde les entrées bloquées (l'issue ne se devine jamais) :
   ``LEASE_TAKEOVER_ENTRIES_BLOCKED``, critique, en plus de ``LEASE_TAKEOVER_DONE``. Ce blocage est préservé à tout
   instant ultérieur ; aucun pas, aucune durée et aucune réconciliation proposée à la reprise terminée ne le lève. Le
   lever appartient au rapprochement de la commande (0048-FIN), hors de ce module.

Pendant la reprise, les sorties dues attendent dans leur carnet ; seul le stop serveur protège les positions, sans
garantir la perte. ``STALLED_ALERT_SECONDS`` (140 s) est un seuil d'alerte, pas une durée maximale garantie : au-delà,
sans fin de reprise, ``LEASE_TAKEOVER_STALLED``, critique, répétée toutes les ``STALLED_REPEAT_SECONDS`` ; la reprise
peut rester bloquée sans limite et rien ne part à l'aveugle. Après la reprise, les entrées restent jugées par les
règles de contrôle (sortie due, constats signés) : ``entries_allowed`` dit seulement que la reprise ne les bloque plus.

Les codes d'alerte restent locaux (``TakeoverCode``) : aucun contrat figé n'est touché. Non branché au runtime : le
branchement vient après le journal 1.7.3 et la passerelle.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from typing import Final

from traderia.mt5.lease_window import LEASE_SEND_WINDOW_SECONDS

SEND_TIMEOUT_SECONDS: Final = 60.0  # H-MT5-SEND-TIMEOUT : borne retenue, égale au délai de connexion de l'adaptateur
# (``DEFAULT_TIMEOUT_MS``, passé à ``initialize``), qu'aucun mécanisme n'impose à ``order_send``.
SILENCE_SECONDS: Final = LEASE_SEND_WINDOW_SECONDS + SEND_TIMEOUT_SECONDS  # attente, pas preuve d'exclusion
RECONCILIATION_BUDGET_SECONDS: Final = 60.0
STALLED_ALERT_SECONDS: Final = SILENCE_SECONDS + RECONCILIATION_BUDGET_SECONDS  # seuil d'alerte, pas durée maximale
STALLED_REPEAT_SECONDS: Final = 300.0


class TakeoverCode(StrEnum):
    STARTED = "LEASE_TAKEOVER_STARTED"  # avertissement, à la prise
    STALLED = "LEASE_TAKEOVER_STALLED"  # critique, au seuil d'alerte de 140 s puis toutes les 5 minutes
    DONE = "LEASE_TAKEOVER_DONE"  # information : durée réelle, sorties libérées, commandes non rapprochées
    ENTRIES_BLOCKED = "LEASE_TAKEOVER_ENTRIES_BLOCKED"  # critique : fin avec une commande non rapprochée


class TakeoverPhase(StrEnum):
    SILENCE = "silence"
    RECONCILING = "reconciling"
    DONE = "done"


@dataclass(frozen=True, slots=True)
class TakeoverAlert:
    code: TakeoverCode
    generation: int
    elapsed_seconds: float  # depuis la prise, horloge monotone du successeur
    exits_released: int | None = None
    unmatched_commands: int | None = None


@dataclass(frozen=True, slots=True)
class Takeover:
    generation: int
    taken_at: float  # instant monotone de la prise
    phase: TakeoverPhase = TakeoverPhase.SILENCE
    last_stalled_at: float | None = None
    done_at: float | None = None
    unmatched_commands: int | None = None


@dataclass(frozen=True, slots=True)
class Reconciliation:
    started_at: float
    finished_at: float
    complete: bool
    unmatched_commands: int

    def __post_init__(self) -> None:
        if self.unmatched_commands < 0:
            raise ValueError("unmatched_commands < 0")


@dataclass(frozen=True, slots=True)
class TakeoverStep:
    takeover: Takeover
    alerts: tuple[TakeoverAlert, ...]
    exits_allowed: bool
    entries_allowed: bool
    reconciliation_allowed: bool


def start_takeover(generation: int, *, taken_at: float) -> TakeoverStep:
    takeover = Takeover(generation=generation, taken_at=taken_at)
    alert = TakeoverAlert(TakeoverCode.STARTED, generation, 0.0)
    return TakeoverStep(takeover, (alert,), exits_allowed=False, entries_allowed=False, reconciliation_allowed=False)


def _done_step(takeover: Takeover, alerts: tuple[TakeoverAlert, ...] = ()) -> TakeoverStep:
    return TakeoverStep(
        takeover,
        alerts,
        exits_allowed=True,
        entries_allowed=takeover.unmatched_commands == 0,
        reconciliation_allowed=False,
    )


def takeover_step(takeover: Takeover, *, now: float) -> TakeoverStep:
    """État à l'instant monotone ``now`` : silence écoulé ou non, alerte de reprise bloquée due ou non."""
    if takeover.phase is TakeoverPhase.DONE:
        return _done_step(takeover)
    elapsed = now - takeover.taken_at
    silent = elapsed >= SILENCE_SECONDS
    phase = TakeoverPhase.RECONCILING if silent else takeover.phase
    alerts: tuple[TakeoverAlert, ...] = ()
    last = takeover.last_stalled_at
    if elapsed >= STALLED_ALERT_SECONDS and (last is None or now - last >= STALLED_REPEAT_SECONDS):
        alerts = (TakeoverAlert(TakeoverCode.STALLED, takeover.generation, elapsed),)
        last = now
    advanced = replace(takeover, phase=phase, last_stalled_at=last)
    return TakeoverStep(advanced, alerts, exits_allowed=False, entries_allowed=False, reconciliation_allowed=silent)


def record_reconciliation(takeover: Takeover, reconciliation: Reconciliation, *, exits_due: int) -> TakeoverStep:
    """Tout ou rien. Valable seulement si complète, commencée après le silence et finie dans son budget : la reprise
    se termine, les sorties dues partent (dans l'ordre de leur carnet), les entrées restent bloquées tant qu'une
    commande de l'ancienne génération n'est pas rapprochée, avec l'alerte critique ``ENTRIES_BLOCKED``. Sinon rien
    n'en reste : état inchangé, rien d'autorisé, et l'appelant poursuit par ``takeover_step`` et une nouvelle
    réconciliation. Une reprise terminée ignore toute réconciliation ultérieure : le blocage est préservé."""
    if takeover.phase is TakeoverPhase.DONE:
        return _done_step(takeover)
    duration = reconciliation.finished_at - reconciliation.started_at
    valid = (
        reconciliation.complete
        and reconciliation.started_at >= takeover.taken_at + SILENCE_SECONDS
        and 0.0 <= duration <= RECONCILIATION_BUDGET_SECONDS
    )
    if not valid:
        return TakeoverStep(takeover, (), exits_allowed=False, entries_allowed=False, reconciliation_allowed=False)
    done = replace(
        takeover,
        phase=TakeoverPhase.DONE,
        done_at=reconciliation.finished_at,
        unmatched_commands=reconciliation.unmatched_commands,
    )
    elapsed = reconciliation.finished_at - takeover.taken_at
    unmatched = reconciliation.unmatched_commands
    alerts: tuple[TakeoverAlert, ...] = (
        TakeoverAlert(
            TakeoverCode.DONE, takeover.generation, elapsed, exits_released=exits_due, unmatched_commands=unmatched
        ),
    )
    if unmatched > 0:
        alerts += (
            TakeoverAlert(TakeoverCode.ENTRIES_BLOCKED, takeover.generation, elapsed, unmatched_commands=unmatched),
        )
    return _done_step(done, alerts)
