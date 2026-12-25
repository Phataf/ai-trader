"""Suivi d'une sortie décidée, jusqu'à la disparition constatée de la position (jalon 1.7.2).

La passerelle n'envoie une commande qu'une fois. Une fermeture peut donc finir refusée, expirée ou jamais prise en
charge sans que la position soit fermée. La sortie reste alors due, et ``next_step`` dit quoi faire :

- la position se reconnaît à son identifiant, s'il a été lu, sinon à l'un de ses deux numéros
  (``traderia.control.position_identity``) : un ticket changé ne termine rien ;
- une lecture où la position n'est plus là donne ``DONE`` : c'est un **avis**, pas une preuve d'absence. Rien ne part,
  et rien ne termine la sortie sur ce seul avis : seul ``ExitBook.done(gone=…)`` la termine, sur une preuve en deux
  lectures distinctes à 10 s au moins (``traderia.control.absence``, 1.7.3). Une liste vide trompeuse ne fait donc que
  retarder la sortie d'une passe ;
- rien n'est parti (refus, échéance, passerelle arrêtée) : nouvelle commande, sous un nouvel identifiant, construite
  sur la position relue (``ISSUE``). Les essais s'espacent jusqu'à ``RETRY_CEILING``, sans jamais s'arrêter ;
- l'issue est inconnue : réconcilier d'abord (``RECONCILE``), jamais une seconde fermeture à l'aveugle.

Fonction pure : le service de contrôle fournit les lectures, applique l'avis et transmet les alertes.

**Limites.** Le suivi vit en mémoire : sa reconstruction depuis la base après un redémarrage relève du jalon 1.7.3, et
rien ne se branche sur un adaptateur réel avant. Une sortie décidée par une stratégie (``INTENT``) est refusée ici :
chaque essai demanderait une nouvelle intention et ses décisions (ADR 0039, à approuver). Un marché connu comme fermé
devrait attendre l'ouverture sans envoyer (1.7.3, après confirmation des séances, H-SYM-01).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final
from uuid import UUID

from traderia.control.position_identity import PositionNumbers, is_present, known_numbers
from traderia.control.risk.assemble import ExitsDue
from traderia.core.contracts.enums import CommandStatus, ManagementReason

RETRY_CEILING: Final = timedelta(seconds=60)
_FIRST_RETRY: Final = timedelta(seconds=1)
_DOUBLINGS: Final = 6  # 64 s : au-delà, le plafond s'applique
_NOT_DONE: Final = frozenset(
    {CommandStatus.REJECTED, CommandStatus.EXPIRED, CommandStatus.CANCELLED, CommandStatus.FAILED}
)
"""Rien n'a été exécuté, de façon certaine."""


class ExitStep(StrEnum):
    DONE = "DONE"  # la position n'est plus là
    WAIT = "WAIT"  # relire plus tard
    RECONCILE = "RECONCILE"  # établir l'issue de la dernière commande
    ISSUE = "ISSUE"  # nouvelle décision, nouvelle commande


@dataclass(frozen=True, slots=True, kw_only=True)
class IssuedExit:
    command_id: UUID
    expires_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class ExitDuty:
    """Une sortie décidée et les commandes déjà émises pour elle, dans l'ordre."""

    account_ref: str
    position_ticket: int  # à l'ouverture de la sortie ; le courtier a pu le changer depuis
    reason: ManagementReason
    commands: tuple[IssuedExit, ...]
    position_identifier: int | None = None  # ``None`` : jamais lu

    def __post_init__(self) -> None:
        if self.reason is ManagementReason.INTENT:
            raise ValueError("sortie décidée par une intention : suivi impossible avant l'ADR 0039")

    @property
    def numbers(self) -> frozenset[int]:
        return known_numbers(self.position_ticket, self.position_identifier)


@dataclass(frozen=True, slots=True, kw_only=True)
class HeldExit:
    """Une sortie suivie et l'instant où sa position a été constatée absente, à l'horloge du connecteur ; ``None`` :
    pas encore finie."""

    duty: ExitDuty
    done_at: datetime | None


def exits_due(held: Iterable[HeldExit], account_ref: str, *, as_of: datetime, read_at: datetime) -> ExitsDue:
    """Positions du compte dont la sortie n'était pas finie à ``as_of``, le début de la lecture du courtier (173-Q3,
    « aucune nouvelle entrée sur un compte lorsqu'une sortie reste due »). Une sortie finie exactement à ``as_of``
    compte encore : rien ne dit laquelle des deux a précédé l'autre, et sa position peut être dans les positions lues.
    Chaque position n'est nommée qu'une fois, dans l'ordre des tickets."""
    tickets = {
        h.duty.position_ticket
        for h in held
        if h.duty.account_ref == account_ref and (h.done_at is None or h.done_at >= as_of)
    }
    return ExitsDue(position_tickets=tuple(sorted(tickets)), as_of=as_of, read_at=read_at)


@dataclass(frozen=True, slots=True, kw_only=True)
class CommandReading:
    """État d'une commande dans le journal durable de la passerelle."""

    status: CommandStatus
    at: datetime  # instant du dernier changement d'état
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class PositionsReading:
    """Lecture réussie et complète des positions du compte."""

    at: datetime
    tickets: frozenset[int]
    numbers: frozenset[PositionNumbers] = frozenset()  # les deux numéros de chaque position lue


@dataclass(frozen=True, slots=True, kw_only=True)
class ExitAdvice:
    step: ExitStep
    alert: bool
    why: str
    not_before: datetime | None = None


type ReadCommand = Callable[[UUID], CommandReading | None]


def next_step(duty: ExitDuty, *, positions: PositionsReading | None, read: ReadCommand, now: datetime) -> ExitAdvice:
    """``positions`` vaut ``None`` si la lecture a échoué ; ``read`` rend ``None`` si la passerelle n'a jamais vu la
    commande."""
    if positions is not None and not is_present(
        duty.numbers, positions.tickets, positions.numbers, duty.position_identifier
    ):
        return _advice(ExitStep.DONE, "position absente de la lecture")
    if not duty.commands:
        advice = _advice(ExitStep.ISSUE, "première commande")
    else:
        last = duty.commands[-1]
        seen = read(last.command_id)
        advice = _unfinished(seen, late=now >= last.expires_at) or _finished(duty, seen, positions, read, now)
    if advice.step is ExitStep.ISSUE and positions is None:  # sans côté ni volume lus, aucune commande ne se construit
        return _advice(ExitStep.WAIT, f"positions illisibles ; {advice.why}", alert=True)
    return advice


def _finished(
    duty: ExitDuty,
    seen: CommandReading | None,
    positions: PositionsReading | None,
    read: ReadCommand,
    now: datetime,
) -> ExitAdvice:
    """La dernière commande n'agira plus et la position n'est pas constatée fermée."""
    if seen is None or seen.status is CommandStatus.PENDING:
        return _advice(ExitStep.ISSUE, "commande échue sans avoir été prise en charge", alert=True)
    if seen.status in _NOT_DONE:
        return _retry(duty, seen, read, now)
    if positions is not None and positions.at < seen.at:
        return _advice(ExitStep.WAIT, "positions lues avant l'exécution : relire")
    return _advice(ExitStep.ISSUE, f"position encore ouverte après {seen.status.value}", alert=True)


def _advice(step: ExitStep, why: str, *, alert: bool = False, not_before: datetime | None = None) -> ExitAdvice:
    return ExitAdvice(step=step, alert=alert, why=why, not_before=not_before)


def _unfinished(seen: CommandReading | None, *, late: bool) -> ExitAdvice | None:
    """Avis tant que la dernière commande peut encore agir ; ``None`` si elle est terminée."""
    if seen is None or seen.status is CommandStatus.PENDING:
        # échue, elle ne partira plus : l'échéance se relit juste avant l'appel
        return None if late else _advice(ExitStep.WAIT, "commande remise à la passerelle")
    if seen.status is CommandStatus.SENDING:
        return _advice(
            ExitStep.WAIT, "envoi en cours" if not late else "envoi bloqué : passerelle arrêtée ?", alert=late
        )
    if seen.status is CommandStatus.UNKNOWN:
        return _advice(ExitStep.RECONCILE, f"issue inconnue : {seen.reason}", alert=True)
    if seen.status is CommandStatus.SENT:
        return _advice(ExitStep.RECONCILE, "acceptée, aucune exécution constatée", alert=late)
    return None


def _retry(duty: ExitDuty, seen: CommandReading, read: ReadCommand, now: datetime) -> ExitAdvice:
    why = f"rien n'est parti ou n'a été exécuté ({seen.status.value}) : {seen.reason}"
    not_before = seen.at + _delay(_failures(duty, read))
    if seen.at <= now < not_before:  # un instant futur est une horloge douteuse : il ne retient pas une sortie
        return _advice(ExitStep.WAIT, why, alert=True, not_before=not_before)
    return _advice(ExitStep.ISSUE, why, alert=True)


def _failures(duty: ExitDuty, read: ReadCommand) -> int:
    """Échecs consécutifs, en partant du dernier ; une commande jamais prise en charge en est un."""
    count = 0
    for issued in reversed(duty.commands):
        seen = read(issued.command_id)
        if seen is not None and seen.status is not CommandStatus.PENDING and seen.status not in _NOT_DONE:
            break
        count += 1
        if count > _DOUBLINGS:
            break
    return count


def _delay(failures: int) -> timedelta:
    return min(RETRY_CEILING, _FIRST_RETRY * (1 << (failures - 1)))
