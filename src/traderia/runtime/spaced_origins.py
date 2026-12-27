"""L'origine d'une position, sans retenir aucune sortie (premier des deux points avant XM).

``BrokerOrigins`` lit le courtier au moment où le carnet doute, avant que les fermetures partent. Sur XM, chaque lecture
prend le quota du compte et du temps. Ici, les deux temps se séparent :

- **quand le carnet demande** (``others``), la base se relit, jamais le courtier. La réponse est la dernière preuve, si
  la question est exactement la même ; sinon rien, et le doute reste ;
- **une fois parties les fermetures sans doute** (``prove``), l'historique se lit, si ``ProofSchedule`` le permet, hors
  de ``exit_reads``. Le quota de l'historique n'a pas de réserve pour les sorties : ces lectures se comptent, une à deux
  par minute tant que le doute dure. Quota occupé, la lecture rend la main (``brief``) et reste due : aucune sortie ne
  l'attend. Sans l'historique, une position dont le numéro d'ordre est déjà en base se reconnaît quand même.

L'historique peut arriver en retard : un ordre ou des transactions qui manquent se relisent au rythme d'un échec. Un
ordre lu en entier, qui n'est pas le nôtre, ne se relit que chaque minute.

Après un ``prove`` qui rend ``True``, l'appelant demande ``ExitRecovery.recognise_again``, puis réessaie les sorties qui
attendaient, dans le même passage.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from functools import partial

from traderia.control.position_identity import PositionNumbers, numbers_of
from traderia.control.position_origin import SeenPosition, SignedEntry, Sought, seen_position
from traderia.control.proof_schedule import ProofSchedule
from traderia.core.ports import BrokerDeal, BrokerOrder, BrokerPosition
from traderia.mt5.position_origin import OrderHistory, seen_positions
from traderia.mt5.quota_patience import QuotaBusyError, ReadsMade
from traderia.observability.logging import get_logger

from .position_origins import UNREAD

_log = get_logger(__name__)

type _Answer = tuple[frozenset[PositionNumbers], ...]


@dataclass(frozen=True, slots=True)
class _Question:
    """Tout ce dont dépend la réponse : la même question a la même réponse."""

    account_ref: str
    sought: tuple[frozenset[int], ...]
    read: frozenset[PositionNumbers]
    entries: tuple[SignedEntry, ...]


class SpacedOrigins:
    """Port ``PositionOrigins`` d'un compte. ``positions`` : la lecture complète du passage, déjà faite. ``brief`` :
    ``QuotaPatience.brief``. Un seul fil."""

    def __init__(
        self,
        history: OrderHistory,
        positions: Callable[[], Sequence[BrokerPosition]],
        entries: Callable[[str], Sequence[SignedEntry]],
        *,
        schedule: ProofSchedule,
        brief: Callable[[], AbstractContextManager[None]],
    ) -> None:
        self._history = history
        self._positions = positions
        self._entries = entries
        self._schedule = schedule
        self._brief = brief
        self._asked: _Question | None = None
        self._answered: _Question | None = None
        self._answer: _Answer = ()

    def others(self, account_ref: str, sought: Sequence[frozenset[int]], read: frozenset[PositionNumbers]) -> _Answer:
        try:
            entries = tuple(self._entries(account_ref))
        except UNREAD as error:
            self._asked = None
            self._tell(account_ref, error)
            return tuple(frozenset() for _ in sought)
        self._asked = _Question(account_ref, tuple(sought), read, entries)
        return self._answer if self._asked == self._answered else tuple(frozenset() for _ in sought)

    def prove(self) -> bool:
        """``True`` : au moins une position est maintenant reconnue comme une autre."""
        question, self._asked = self._asked, None
        if question is None or not self._schedule.due(question):
            return False
        seen = self._seen(question)
        self._answered = question
        self._answer = tuple(
            frozenset(
                one.numbers for one in seen if Sought(positions=(known,), entries=question.entries).absent_from([one])
            )
            for known in question.sought
        )
        return any(self._answer)

    def _seen(self, question: _Question) -> tuple[SeenPosition, ...]:
        known: tuple[SeenPosition, ...] = ()
        reads = ReadsMade()
        try:
            held = [position for position in self._positions() if numbers_of(position) in question.read]
            known = tuple(seen_position(position) for position in held)
            with self._brief():
                seen = seen_positions(_Counted(self._history, reads), held, question.entries)
        except QuotaBusyError:
            if reads.some:
                self._schedule.failed(question)
            return known
        except UNREAD as error:
            self._schedule.failed(question)
            self._tell(question.account_ref, error)
            return known
        (self._schedule.read if _is_whole(question, seen) else self._schedule.failed)(question)
        return seen

    @staticmethod
    def _tell(account_ref: str, error: Exception) -> None:
        _log.warning("runtime.position_origin_unread", account_ref=account_ref, error_type=type(error).__name__)


class _Counted:
    def __init__(self, history: OrderHistory, reads: ReadsMade) -> None:
        self._history = history
        self._reads = reads

    def history_orders(self, start: int, end: int) -> tuple[BrokerOrder, ...]:
        return self._reads(partial(self._history.history_orders, start, end))

    def history_deals(self, start: int, end: int) -> tuple[BrokerDeal, ...]:
        return self._reads(partial(self._history.history_deals, start, end))


def _is_whole(question: _Question, seen: Sequence[SeenPosition]) -> bool:
    """Toutes les positions de la question ont été relues, chacune nommée par un numéro d'ordre connu, ou lue avec son
    ordre d'ouverture et ses transactions."""
    named = frozenset(number for entry in question.entries for number in entry.order_tickets)
    return question.read == {one.numbers for one in seen} and all(
        one.numbers.identifier in named or (one.opening is not None and bool(one.deals)) for one in seen
    )


__all__ = ["SpacedOrigins"]
