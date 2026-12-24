"""Le numéro d'ordre du courtier, écrit avec l'issue de chaque entrée (ADR 0048, amendement 2, partie A).

L'identifiant d'une position est le numéro de l'ordre qui l'a ouverte. Sans ce numéro, le programme ne sait pas dire de
quelle entrée signée elle vient. Le journal des commandes ne le garde pas : un compte rendu (``ExecutionReport``)
l'écrit à côté, juste après l'issue.

- **Seulement pour une entrée** : une sortie n'attend jamais cette écriture.
- **Jamais une condition** : un échec se journalise et ne change ni l'issue ni la suite. Le numéro manque alors, et la
  position se reconnaît par son ordre d'ouverture, ou reste inconnue : le bon côté.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Protocol

from traderia.core.contracts import ExecutionReport, OrderCommand
from traderia.core.contracts.enums import CommandStatus, DataOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerTradeResult, Clock
from traderia.observability.logging import get_logger

from .reconcile import Candidate, ReconcileResult

_log = get_logger(__name__)


class ReportStore(Protocol):
    def put(self, model: ExecutionReport) -> object: ...


class OutcomeReports:
    def __init__(self, store: ReportStore, *, clock: Clock, data_origin: DataOrigin) -> None:
        self._store = store
        self._clock = clock
        self._origin = data_origin

    def sent(self, command: OrderCommand, status: CommandStatus, result: BrokerTradeResult) -> None:
        """Après la réponse du courtier. Sans numéro d'ordre, il n'y a rien à retenir."""
        if result.order_ticket is None:
            return
        self._put(
            command,
            status,
            order_ticket=result.order_ticket,
            deal_ticket=result.deal_ticket,
            broker_retcode=result.retcode,
            fill_price=result.price,
            filled_volume_lots=result.volume,
            latency_ms=result.latency_ms,
        )

    def found(self, command: OrderCommand, status: CommandStatus, result: ReconcileResult) -> None:
        """Après une réconciliation : le numéro de l'ordre que la relecture attribue à cette commande, s'il est seul."""
        if len({candidate.order_ticket for candidate in result.matched}) != 1:
            return
        found = result.matched[0]
        self._put(
            command,
            status,
            order_ticket=found.order_ticket,
            fill_price=_mean_price(found),
            filled_volume_lots=result.filled_volume,
        )

    def _put(self, command: OrderCommand, status: CommandStatus, **known: object) -> None:
        try:
            report = ExecutionReport.model_validate(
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
            self._store.put(report)
        except Exception as error:  # l'issue est déjà écrite : rien n'en dépend, et rien ne se tait
            _log.critical(
                "outcome_report.not_written", command_id=str(command.command_id), error_type=type(error).__name__
            )


def _mean_price(found: Candidate) -> Decimal | None:
    volume = found.filled_volume
    if volume:
        return sum((deal.price * deal.volume for deal in found.deals), Decimal(0)) / volume
    return None if found.position is None else found.position.open_price


__all__ = ["OutcomeReports", "ReportStore"]
