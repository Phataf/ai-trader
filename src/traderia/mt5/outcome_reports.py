"""L'issue d'une entrée et le numéro d'ordre du courtier, écrits ensemble (ADR 0048, amendement 2, partie A).

L'identifiant d'une position est le numéro de l'ordre qui l'a ouverte. Sans ce numéro, le programme ne sait pas dire de
quelle entrée signée elle vient. Un compte rendu (``ExecutionReport``) le porte, écrit dans la **même transaction** que
l'issue : les deux, ou aucun.

- **Seulement pour une entrée** : une sortie ne passe jamais par ici.
- **Une exécution annoncée sans numéro n'est pas une issue connue** : elle devient ``UNKNOWN``, et la réconciliation
  cherche le numéro.
- **Un compte rendu mal formé ne retient pas l'issue pour toujours**, avec un journal critique. À l'envoi, l'issue
  devient ``UNKNOWN`` et la réconciliation refait le compte rendu ; s'il est encore mal formé, l'issue s'écrit seule.
- **Une entrée a un seul numéro, et un numéro une seule entrée** : ce qui contredit la base ne s'écrit pas, l'issue
  s'écrit seule, avec un journal critique. La position reste alors inconnue : le bon côté.
- **Un ordre exécuté sans stop reste une exécution** : son issue et son numéro s'écrivent, avec un journal critique. Le
  nier laisserait l'issue inconnue sans protéger personne ; la fermeture « sans stop » ne dépend pas d'ici.
- Le compte rendu se construit **une seule fois**, avant l'écriture : un nouvel essai porte le même identifiant.

``traced`` dit ce qu'une relecture du courtier prouve d'une entrée. Elle est plus stricte que ``reconcile``, dont les
réponses ne changent pas.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final, Protocol
from uuid import UUID

from traderia.core.contracts import ExecutionReport, OrderCommand
from traderia.core.contracts.enums import CommandStatus, DataOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerTradeResult, Clock
from traderia.observability.logging import get_logger

from .dispatch import Command, EntryOutcome, settled_status
from .reconcile import SETTLING_STATUSES, Candidate, ReconcileResult, ReconcileStatus

_log = get_logger(__name__)

_NEEDS_A_NUMBER: Final = frozenset({CommandStatus.SENT, CommandStatus.FILLED, CommandStatus.PARTIALLY_FILLED})
_NO_NUMBER: Final = "sans numéro d'ordre"
_MALFORMED: Final = "compte rendu mal formé"
_REPEAT: Final = timedelta(minutes=5)  # une alerte dite une seule fois se perd
ORDER_NOT_READ: Final = "HISTORY_ORDER_MISSING"
DEAL_WITHOUT_POSITION: Final = "DEAL_POSITION_MISSING"
DEAL_OF_ANOTHER_POSITION: Final = "DEAL_POSITION_MISMATCH"


class EntryJournal(Protocol):
    """Journal qui écrit l'issue d'une entrée et son compte rendu dans une même transaction."""

    def move_entry(
        self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str, report: ExecutionReport
    ) -> bool:
        """Comme ``CommandJournal.move``. ``False`` : l'issue est écrite sans le compte rendu, car ce numéro est à une
        autre entrée du compte, ou celle-ci en a déjà un autre."""
        ...


def traced(result: ReconcileResult) -> ReconcileResult:
    """La même relecture, jugée pour une entrée. Une preuve entière revient telle quelle ; juger deux fois ne change
    rien.

    - Une transaction de son ordre qui appartient à une autre position est une contradiction : décision humaine.
    - Tant que l'ordre manque à l'historique, son stop n'a pas été comparé ; tant qu'une transaction ne nomme aucune
      position, le lien n'est pas prouvé : rien n'est réglé, on relit plus tard."""
    if result.status not in SETTLING_STATUSES:
        return result
    deals = [(candidate.order_ticket, deal.position_ticket) for candidate in result.matched for deal in candidate.deals]
    if any(position is not None and position != order for order, position in deals):
        return replace(result, status=ReconcileStatus.AMBIGUOUS, reasons=(DEAL_OF_ANOTHER_POSITION,), final=False)
    missing = [ORDER_NOT_READ] if any(candidate.order is None for candidate in result.matched) else []
    missing += [DEAL_WITHOUT_POSITION] if any(position is None for _, position in deals) else []
    if missing:
        return replace(result, status=ReconcileStatus.INCOMPLETE, reasons=tuple(missing), final=False)
    return result


def traced_for(command: Command, result: ReconcileResult) -> ReconcileResult:
    """``traced`` pour une entrée ; le résultat tel quel pour une sortie."""
    return traced(result) if isinstance(command, OrderCommand) else result


class OutcomeReports:
    """Port ``dispatch.EntryOutcomes``. ``journal`` : la passerelle du compte (``gateway.AccountGateway``)."""

    def __init__(self, journal: EntryJournal, *, clock: Clock, data_origin: DataOrigin) -> None:
        self._journal = journal
        self._clock = clock
        self._origin = data_origin
        self._unwritten: dict[UUID, datetime] = {}  # entrées dont l'écriture a échoué, et quand cela s'est dit

    def sent(
        self, command: OrderCommand, status: CommandStatus, reason: str, result: BrokerTradeResult
    ) -> EntryOutcome:
        """Ce qu'il faut écrire après la réponse du courtier."""
        if not result.order_ticket:
            if status not in _NEEDS_A_NUMBER:
                return EntryOutcome(status=status, reason=reason)
            _log.critical("outcome_report.number_missing", command_id=str(command.command_id), status=status.value)
            return EntryOutcome(status=CommandStatus.UNKNOWN, reason=f"{reason} ; {_NO_NUMBER}")
        report = self._report(
            command,
            status,
            order_ticket=result.order_ticket,
            deal_ticket=result.deal_ticket,
            broker_retcode=result.retcode,
            fill_price=result.price,
            filled_volume_lots=result.volume,
            latency_ms=result.latency_ms,
        )
        if report is None and status in _NEEDS_A_NUMBER:  # une issue réglée ne se relit plus : son numéro serait perdu
            return EntryOutcome(status=CommandStatus.UNKNOWN, reason=f"{reason} ; {_MALFORMED}")
        return EntryOutcome(status=status, reason=reason, report=report)

    def found(self, command: OrderCommand, seen: ReconcileStatus | ReconcileResult) -> EntryOutcome:
        """Ce qu'il faut écrire après une réconciliation ; ``UNKNOWN`` : rien. Un statut seul ne nomme aucun ordre : il
        ne prouve donc aucune exécution."""
        judged = traced(seen) if isinstance(seen, ReconcileResult) else seen
        status = settled_status(judged)
        name = judged.status if isinstance(judged, ReconcileResult) else judged
        reason = f"réconciliation : {name.value}"
        match = _only_match(judged)
        if match is None:
            return EntryOutcome(status=CommandStatus.UNKNOWN if status in _NEEDS_A_NUMBER else status, reason=reason)
        if status is CommandStatus.UNKNOWN:
            return EntryOutcome(status=status, reason=reason)
        if match.order is not None and match.order.stop_loss is None:
            _log.critical(
                "outcome_report.stop_missing", command_id=str(command.command_id), order_ticket=match.order_ticket
            )
        report = self._report(
            command,
            status,
            order_ticket=match.order_ticket,
            fill_price=_mean_price(match),
            filled_volume_lots=match.filled_volume,
        )
        return EntryOutcome(status=status, reason=reason, report=report)

    def write(
        self, command: OrderCommand, before: CommandStatus, outcome: EntryOutcome, report: ExecutionReport
    ) -> None:
        """Écrit l'issue et le numéro ensemble. Une écriture en échec se dit, puis remonte : la passerelle retient déjà
        ce qu'il faut."""
        command_id = command.command_id
        try:
            attached = self._journal.move_entry(command_id, before, outcome.status, outcome.reason, report)
        except Exception as error:  # le texte de l'erreur peut nommer un serveur : seul son type est gardé
            self._tell_unwritten(report, type(error).__name__)
            raise
        if self._unwritten.pop(command_id, None) is not None:
            _log.warning("outcome_report.written_at_last", command_id=str(command_id))
        if not attached:
            _log.critical(
                "outcome_report.number_refused", command_id=str(command.command_id), order_ticket=report.order_ticket
            )

    def _tell_unwritten(self, report: ExecutionReport, error_type: str) -> None:
        """Tout de suite, puis toutes les cinq minutes : la réconciliation réessaie à chaque passage. Le numéro et
        l'état annoncés par le courtier ne sont plus nulle part ailleurs."""
        now, last = self._clock.now(), self._unwritten.get(report.command_id)
        if last is None or not timedelta(0) <= now - last < _REPEAT:
            self._unwritten[report.command_id] = now
            _log.critical(
                "outcome_report.not_written",
                command_id=str(report.command_id),
                order_ticket=report.order_ticket,
                status=report.status.value,
                error_type=error_type,
            )

    def _report(self, command: OrderCommand, status: CommandStatus, **known: object) -> ExecutionReport | None:
        """``None`` : compte rendu impossible à former, déjà signalé."""
        try:
            return ExecutionReport.model_validate(
                {
                    "report_id": uuid7(),
                    "command_id": command.command_id,
                    "reported_at": self._clock.now(),
                    "account_ref": command.account_ref,
                    "mode": command.mode,
                    "status": status,
                    "data_origin": self._origin,
                    **{name: value for name, value in known.items() if value},
                }
            )
        except ValueError as error:  # ``ValidationError`` en est une ; l'issue s'écrit quand même
            _log.critical(
                "outcome_report.malformed", command_id=str(command.command_id), error_type=type(error).__name__
            )
            return None


def _only_match(seen: ReconcileStatus | ReconcileResult) -> Candidate | None:
    if not isinstance(seen, ReconcileResult) or len({one.order_ticket for one in seen.matched}) != 1:
        return None
    return seen.matched[0]


def _mean_price(found: Candidate) -> Decimal | None:
    volume = found.filled_volume
    if volume:
        return sum((deal.price * deal.volume for deal in found.deals), Decimal(0)) / volume
    return None


__all__ = [
    "DEAL_OF_ANOTHER_POSITION",
    "DEAL_WITHOUT_POSITION",
    "ORDER_NOT_READ",
    "EntryJournal",
    "OutcomeReports",
    "traced",
    "traced_for",
]
