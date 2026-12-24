"""Issues inconnues d'une session **simulée** : les retrouver au journal, les relire chez le courtier, les régler.

Aucune règle n'est écrite ici. ``reconcile`` dit ce que le courtier prouve, ``OutstandingBook`` tient ce qui bloque et
``Dispatcher.settle`` écrit l'issue au journal. Ce module les enchaîne, pour chaque commande que le journal garde
``UNKNOWN``, et **ne renvoie jamais rien**.

- Une commande connue du journal et absente du registre y entre d'abord : elle bloque les entrées dès cet instant.
- La fenêtre de lecture commence à la signature de la commande, moins l'écart d'horloge admis : rien n'a pu partir
  avant.
- Une issue prouvée s'écrit au journal **avant** que le registre cesse de bloquer. Une écriture en échec remonte : la
  passerelle s'est fermée et sa reconstruction reprendra.
- Une écriture peut avoir tenu sans confirmation : la commande n'est plus sans issue au journal, mais elle est restée au
  registre. Elle n'en sort que sur **deux preuves concordantes** : le journal, relu, donne un état définitif, et le
  courtier prouve le même. Sinon elle bloque encore, avec un journal critique.
- Le registre consigne une issue non prouvée quand elle change, pas à chaque passage.
- **Les sorties d'abord, et toutes les commandes** : une entrée dont l'issue ne s'écrit pas peut refermer la passerelle,
  et elle ne doit pas empêcher de régler une fermeture. Une erreur remonte à la fin : un défaut du programme d'abord,
  sinon la première des erreurs que l'appelant attend (``expected``).
- Une commande qui n'exécute rien elle-même (stop déplacé, annulation) n'est jamais réglée ici : le service simulé n'en
  émet aucune. S'il en trouvait une, elle resterait bloquante et l'étape le dirait.
- ``judged`` peut être plus strict que ``reconcile`` (``outcome_reports.traced_for``) : une entrée attend alors que son
  ordre soit lu. Une issue déjà écrite au journal n'est pas rejugée ainsi.

Ce module exige une portée de simulation. Sur XM, la réconciliation appartient au connecteur (``service``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from uuid import UUID

from traderia.control.simulation import SimulationScope, require_scope
from traderia.core.contracts import OrderCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, OrderType, Side
from traderia.core.ports import BrokerOrderType, Clock
from traderia.observability.logging import get_logger

from .dispatch import TRANSITIONS, Command, settled_status
from .reconcile import (
    Outstanding,
    OutstandingBook,
    ReconcileQuery,
    ReconcileResult,
    ReconcileStatus,
    TradeHistoryReader,
    reconcile,
    settles,
)

_log = get_logger(__name__)
_MARKET = {Side.BUY: BrokerOrderType.BUY, Side.SELL: BrokerOrderType.SELL}
_CLOSES = frozenset({ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE})


@dataclass(frozen=True, slots=True, kw_only=True)
class UnknownOutcomes:
    """``unsettled`` : commandes du compte sans issue certaine, telles que le journal les rend ; ``status`` relit au
    journal l'état d'une seule ; ``command`` relit une commande signée ; ``settle`` écrit l'issue
    (``Dispatcher.settle``)."""

    scope: SimulationScope
    unsettled: Callable[[str], Mapping[UUID, CommandStatus | None]]
    status: Callable[[UUID], CommandStatus | None]
    command: Callable[[UUID], Command | None]
    settle: Callable[[Command, ReconcileResult], CommandStatus]
    broker: TradeHistoryReader
    outstanding: OutstandingBook
    clock: Clock
    clock_skew: timedelta
    judged: Callable[[Command, ReconcileResult], ReconcileResult] = lambda _command, result: result
    expected: tuple[type[Exception], ...] = ()

    def __post_init__(self) -> None:
        require_scope(self.scope)

    def run(self) -> bool:
        """``False`` : au moins une commande n'a pas pu être lue ou reste sans issue prouvée."""
        found = self.unsettled(self.scope.account_ref)
        unknown = [command_id for command_id, status in found.items() if status is CommandStatus.UNKNOWN]
        errors: list[Exception] = []
        read = [self._apart(errors, partial(self._read, command_id)) for command_id in unknown]
        exits_first = sorted((one for one in read if one is not None), key=lambda one: isinstance(one[1], OrderCommand))
        settled = [self._apart(errors, partial(self._one, *one)) for one in exits_first]
        left = [entry for entry in self.outstanding.entries() if entry.command_id not in found]
        freed = [self._apart(errors, partial(self._already_written, entry)) for entry in left]
        if errors:
            raise next((error for error in errors if not isinstance(error, self.expected)), errors[0])
        # ``SENDING`` attend une reconstruction ; une suite abîmée n'a pas d'état : ni l'un ni l'autre n'est réglé ici.
        return all(settled) and all(freed) and len(unknown) == len(found)

    def _apart[T](self, errors: list[Exception], run: Callable[[], T]) -> T | None:
        """Met une erreur de côté : les autres commandes sont réglées, puis ``run`` en lève une."""
        try:
            return run()
        except Exception as error:  # levée à la fin de ``run``, jamais perdue
            errors.append(error)
            _log.error(
                "simulation_settling.one_failed", account_ref=self.scope.account_ref, error_type=type(error).__name__
            )
            return None

    def _read(self, command_id: UUID) -> tuple[UUID, Command | None]:
        return command_id, self.command(command_id)

    def _one(self, command_id: UUID, command: Command | None) -> bool:
        query = None if command is None else self._query(command)
        if command is None or query is None:
            _log.critical(
                "simulation_settling.command_not_reconcilable",
                account_ref=self.scope.account_ref,
                command_id=str(command_id),
                known=command is not None,
            )
            return False
        known = next((entry for entry in self.outstanding.entries() if entry.command_id == command_id), None)
        if known is None:
            self.outstanding.open(command_id, query, opened_at=self.clock.now(), stop_move_of=None)
        else:
            query = known.query
        result = self.judged(command, reconcile(self.broker, query))
        if settled_status(result) is not CommandStatus.UNKNOWN:
            self.settle(command, result)
        elif known is not None and _same(known, result):
            return False
        return self.outstanding.record(command_id, result)

    def _already_written(self, entry: Outstanding) -> bool:
        """Le journal ne garde plus cette commande sans issue. Rien ne s'écrit ici, sauf la sortie du registre."""
        written, result = self.status(entry.command_id), reconcile(self.broker, entry.query)
        if written is None or written in TRANSITIONS or not settles(result) or settled_status(result) is not written:
            _log.critical(
                "simulation_settling.proofs_disagree",
                account_ref=self.scope.account_ref,
                command_id=str(entry.command_id),
                journal=None if written is None else written.value,
                broker=result.status.value,
            )
            return False
        return self.outstanding.record(entry.command_id, result)

    def _query(self, command: Command) -> ReconcileQuery | None:
        """``None`` : cette commande n'exécute rien elle-même."""
        if isinstance(command, OrderCommand):
            if command.order_type is not OrderType.MARKET:
                return None
            volume, kind, stop = command.volume_lots, _MARKET[command.side], command.stop_loss
        else:
            closed = command.position_volume_lots if command.action is ManagementAction.CLOSE else None
            closed = command.close_volume_lots if command.action is ManagementAction.PARTIAL_CLOSE else closed
            if command.action not in _CLOSES or closed is None:
                return None
            volume, kind, stop = closed, None, None
        begin = command.created_at - self.clock_skew
        end = max(self.clock.now(), command.expires_at) + self.clock_skew
        return ReconcileQuery(
            comment=command.comment,
            magic=command.magic,
            symbol=command.symbol,
            volume=volume,
            window_start=int(begin.timestamp()),
            window_end=int(end.timestamp()) + 1,
            order_type=kind,
            stop_loss=stop,
        )


def _same(known: Outstanding, result: ReconcileResult) -> bool:
    """Même état, mêmes motifs et mêmes numéros d'ordre qu'à la dernière lecture. Le reste d'un candidat change avec le
    prix ; son numéro, lui, est ce qu'une décision du propriétaire peut retenir."""
    return isinstance(known.last, ReconcileResult) and _facts(known.last) == _facts(result)


def _facts(result: ReconcileResult) -> tuple[ReconcileStatus, tuple[str, ...], frozenset[int]]:
    return result.status, result.reasons, frozenset(candidate.order_ticket for candidate in result.candidates)


__all__ = ["UnknownOutcomes"]
