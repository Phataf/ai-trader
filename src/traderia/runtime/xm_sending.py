"""L'envoi d'une commande signée sur un compte XM, et ce qu'il en dit à la boucle (ADR 0058, § 8 et 10).

Aucun envoi n'est fait ici : ``XmSend`` entoure ``Dispatcher.dispatch``. Dans cette phase, l'assemblage ne lui donne que
le courtier factice.

**Une fermeture refusée chez nous n'est pas une fermeture essayée.** Le répartiteur rend le même état ``REJECTED`` quand
le courtier refuse, et quand rien ne lui a été demandé : signature, vérification ou préparation en échec, commande échue
pendant l'écriture de « j'envoie », liaison perdue juste avant l'appel. ``BrokerAnswers`` les distingue : **le courtier
a répondu, ou non**. « J'envoie » écrit au journal ne le prouve pas, et le texte du motif ne sert jamais.

**Un seul refus du courtier est nommé** : marché fermé (``MARKET_CLOSED``), sur son code. Cette sortie attend alors
l'ouverture (``opening_wait``).

Sans réponse du courtier, la fermeture attend pour l'une de ces causes :

- **pas de prix** (``NO_PRICE``) : aucun prix du symbole, ou heure refusée et prix immobile. L'ordre ne peut pas
  s'écrire ;
- **quota occupé** (``QUOTA_BUSY``), qui ne se voit que dans un bloc ``QuotaPatience.brief`` : pendant la préparation,
  ou pendant la vérification du compte (``verifying``) ;
- **base** (``BASE_SLOW``, ``BASE_DOWN``) : le quota partagé n'a pas pu s'y écrire ;
- **courtier** (``BROKER_DOWN``) : une lecture a échoué, ou la liaison est tombée ;
- **tout le reste** (``OTHER``).

Les trois dernières sont une panne de notre côté : le gardien doit pouvoir prendre le relais.

**Le courtier donné au répartiteur est nu**, jamais entouré par ``XmFailures.watched`` : il attend
``BrokerDisconnectedError`` pour dire « rien n'est parti ». Une autre erreur y vaudrait « issue inconnue ».
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Final
from uuid import UUID

from traderia.control_service.exit_alerts import WaitCause
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerDisconnectedError, BrokerError, BrokerTradeResult, TradeRetcode
from traderia.mt5.dispatch import Call, Command
from traderia.mt5.prepare import PreparationRefusedError
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.observability.logging import get_logger

from .exit_sending import broker_cause
from .xm_failures import KNOWN, XmFailures

_log = get_logger(__name__)
_NOT_LEFT: Final = frozenset({CommandStatus.REJECTED, CommandStatus.CANCELLED, CommandStatus.EXPIRED})
_NO_PRICE: Final = frozenset({"PRICE_MISSING", "PRICE_UNPROVEN"})  # codes de ``mt5.prepare``


class BrokerAnswers:
    """La préparation donnée au répartiteur, et l'appel qu'elle rend. Retient ce qui est arrivé à la dernière commande.
    Un seul fil, un envoi à la fois."""

    def __init__(self, prepare: Callable[[Command], Call]) -> None:
        self._prepare = prepare
        self._last: tuple[UUID, WaitCause | None] | None = None  # sans cause : le courtier a répondu autre chose

    def verifying(self, verify: Callable[[Command], tuple[str, ...]]) -> Callable[[Command], tuple[str, ...]]:
        """La vérification donnée au répartiteur. Un quota occupé n'y est pas une panne de notre côté ; toute autre
        erreur garde sa cause d'avant."""

        def verified(command: Command) -> tuple[str, ...]:
            try:
                return verify(command)
            except QuotaBusyError:
                self._last = command.command_id, WaitCause.QUOTA_BUSY
                raise

        return verified

    def prepare(self, command: Command) -> Call:
        try:
            call = self._prepare(command)
        except PreparationRefusedError as refused:
            if refused.code in _NO_PRICE:
                self._last = command.command_id, WaitCause.NO_PRICE
            raise
        except BrokerError as error:
            self._last = command.command_id, broker_cause(error)
            raise
        return partial(self._called, command.command_id, call)

    def _called(self, command_id: UUID, call: Call) -> BrokerTradeResult:
        try:
            result = call()
        except BrokerDisconnectedError as error:  # garantie du port : rien n'est parti
            self._last = command_id, broker_cause(error)
            raise
        closed = result.retcode == TradeRetcode.MARKET_CLOSED
        self._last = command_id, WaitCause.MARKET_CLOSED if closed else None
        return result

    def held_here(self, command_id: UUID) -> WaitCause | None:
        """Pourquoi cette commande n'est pas partie : le courtier n'a rien répondu, ou le marché est fermé ;
        ``None`` : il l'a refusée pour une autre raison."""
        if self._last is None or self._last[0] != command_id:
            return WaitCause.OTHER
        return self._last[1]


class XmSend:
    def __init__(
        self,
        dispatch: Callable[[Command], CommandStatus],
        *,
        account_ref: str,
        held_here: Callable[[UUID], WaitCause | None],
        sending: Callable[[], None],
        failures: XmFailures,
    ) -> None:
        """``held_here`` : ``BrokerAnswers.held_here``. ``sending`` : ``XmExits.sending``, appelée **avant** : dès cet
        instant, le compte ne peut plus être cru vide."""
        self._dispatch = dispatch
        self._ref = account_ref
        self._held_here = held_here
        self._sending = sending
        self._failures = failures

    def close(self, command: ManagementCommand) -> CommandStatus | WaitCause | None:
        """Pour ``SignedExitSender``. Une cause d'attente si la commande n'est pas partie, sans réponse du courtier ou
        parce que le marché est fermé."""
        status = self(command)
        cause = self._held_here(command.command_id) if status in _NOT_LEFT else None
        named = {"account_ref": self._ref, "command_id": str(command.command_id)}
        if cause is None:
            return status
        if cause is WaitCause.MARKET_CLOSED:  # le courtier a répondu : rien n'est en panne chez nous
            _log.warning("xm_sending.market_closed", **named)
        else:
            _log.error("xm_sending.held_here", cause=cause.value, **named)
        return cause

    def __call__(self, command: Command) -> CommandStatus | None:
        """L'état de la commande ; ``None`` si le journal ou la passerelle a manqué. Rien ne se renvoie : le journal
        dira ce qui est parti."""
        self._sending()
        try:
            return self._dispatch(command)
        except KNOWN as error:  # dite d'abord : c'est la commande dont l'issue sera à relire
            _log.critical(
                "xm_sending.interrupted",
                account_ref=self._ref,
                command_id=str(command.command_id),
                error_type=type(error).__name__,
            )
            self._failures.raise_if_interrupted(error)
            return None


__all__ = ["BrokerAnswers", "XmSend"]
