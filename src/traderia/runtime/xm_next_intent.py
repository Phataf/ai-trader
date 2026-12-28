"""L'intention en tête de la file d'un compte XM : regardée, puis choisie ou laissée (ADR 0058, § 8).

Une intention réclamée a toujours une issue écrite : la réclamer avant d'avoir ses faits la perdrait. Elle reste donc
dans la file pendant que ses faits se lisent, un symbole par passage. ``SignedEntrySender`` ne réclame ensuite que celle
choisie ici, par son numéro (``ChosenQueue``), jamais « la première ».

Elle se choisit dans quatre cas :

- **rien à lire pour elle** : message illisible, intention échue, déjà servie, d'un autre compte, qui n'est pas au
  marché, dont le prix est en pause, ou retenue par une intention d'avant le démarrage. Sinon, une intention refusée
  d'avance retiendrait les suivantes et dépenserait le quota ;
- **ses faits sont prêts** ;
- **trop de symboles** : attendre ne servirait à rien ;
- **elle a assez attendu** (``control_service.xm_entry_wait``).

Dans les deux derniers cas, le juge ne reçoit aucun fait, même pas une partie : il s'arrête à sa première lecture.

**Une coupure notée pendant la lecture ne laisse rien choisir** : l'étape finit en la levant, et l'intention attend dans
la file. Une file ou une issue illisible non plus : l'étape échoue, et rien n'est perdu.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Final, Protocol

from sqlalchemy.exc import SQLAlchemyError

from traderia.control_service.loop import Intake
from traderia.control_service.ports import BrokerFactsPort
from traderia.control_service.xm_entry_wait import WAITS, EntryWait, Prepared
from traderia.core.contracts import TradeIntent
from traderia.observability.logging import get_logger
from traderia.storage.db.entry_outcomes import EntryOutcomeError
from traderia.storage.db.queues import Message, QueueError, Waiting

from .broker import SymbolReading
from .entry_sending import read_intent
from .xm_interruptions import Interruptions

_log = get_logger(__name__)

_UNREAD: Final[tuple[type[Exception], ...]] = (QueueError, SQLAlchemyError, EntryOutcomeError)


class EntryFacts(BrokerFactsPort, Protocol):
    """``XmFacts`` : ce que le juge reçoit, et ce qui se lit avant de réclamer."""

    def prepare(self, symbol: str) -> Prepared: ...

    def drop(self) -> None: ...

    def kept(self, symbol: str) -> SymbolReading | None: ...


class WaitingQueue(Protocol):
    """``PgQueue`` : son premier message se regarde, puis se réclame par son numéro."""

    def first(self) -> Waiting | None: ...

    def claim_this(self, worker: str, message_id: int) -> Message | None: ...

    def ack(self, message: Message) -> None: ...

    def fail(self, message: Message, error: str, *, retry_after: timedelta | None = None) -> bool: ...


class ChosenQueue:
    """La file que reçoit ``SignedEntrySender`` : ``claim`` ne réclame que le message choisi, et une seule fois. Chaque
    accès passe par ``watch``, qui note une coupure."""

    def __init__(self, queue: WaitingQueue, watch: Interruptions) -> None:
        self.first = watch.noted(queue.first)
        self.ack = watch.noted(queue.ack)
        self.fail = watch.noted(queue.fail)
        self._claim_this = watch.noted(queue.claim_this)
        self._chosen: int | None = None

    def choose(self, message_id: int) -> None:
        self._chosen = message_id

    def claim(self, worker: str, *, limit: int = 1) -> list[Message]:
        """Vide si rien n'est choisi, ou si ce message n'est plus à prendre : aucun autre ne le remplace."""
        del limit  # jamais plus d'un
        chosen, self._chosen = self._chosen, None
        message = None if chosen is None else self._claim_this(worker, chosen)
        return [] if message is None else [message]


class NextIntent:
    def __init__(
        self,
        *,
        account_ref: str,
        first: Callable[[], Waiting | None],
        choose: Callable[[int], None],
        nothing_to_read: Callable[[TradeIntent], bool],
        prepare: Callable[[str], Prepared],
        cut: Callable[[], bool],
        wait: EntryWait,
    ) -> None:
        """``nothing_to_read`` : elle sera refusée, ou acquittée, quels que soient les faits. ``cut`` : une coupure a
        été notée depuis le début de l'étape."""
        self._ref = account_ref
        self._first, self._choose, self._cut = first, choose, cut
        self._nothing_to_read, self._prepare = nothing_to_read, prepare
        self._wait = wait

    def look(self) -> Intake | None:
        """``None`` : l'intention en tête est choisie. Sinon, la réponse de l'étape : rien n'est réclamé."""
        try:
            head = self._first()
            if head is None:
                return Intake.EMPTY
            wanted = read_intent(head.dedup_key, head.body)
            if wanted is not None and self._nothing_to_read(wanted):
                wanted = None
        except _UNREAD as error:
            _log.error("xm_next_intent.unread", account_ref=self._ref, error_type=type(error).__name__)
            return Intake.FAILED
        self._wait.look(head.message_id)
        if self._cut() or (wanted is not None and self._waits(wanted)) or self._cut():
            return Intake.EMPTY  # une coupure : l'appelant la lève
        self._choose(head.message_id)
        return None

    def _waits(self, wanted: TradeIntent) -> bool:
        answer = self._prepare(wanted.symbol)
        if answer is Prepared.READY:
            self._wait.ready()
        if answer not in WAITS or self._cut():  # une coupure n'est pas une attente trop longue
            return False
        return not self._wait.over(wanted, answer)


__all__ = ["ChosenQueue", "EntryFacts", "NextIntent", "WaitingQueue"]
