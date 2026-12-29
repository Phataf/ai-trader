"""L'issue d'une fermeture envoyée dont le texte signé est perdu (ADR 0045, amendement 1).

Le texte abîmé ne dit plus la position, le côté ni le volume. Le numéro de la commande suffit pourtant à retrouver son
ordre chez le courtier : le commentaire se recalcule depuis lui. L'issue se prouve alors si **toutes** ces conditions
sont réunies ; au moindre doute, rien ne change, et on relira :

1. l'audit connaît cette fermeture, pour ce compte et une position (``storage.db.lost_closes``), et le carnet des
   sorties ne le contredit pas. L'appelant sait déjà qu'elle est envoyée et sans issue ;
2. un seul ordre du courtier porte notre commentaire, et il le porte **entier** ;
3. son numéro magique est le nôtre, et celui de toutes ses transactions ; son symbole est celui de la ligne, et celui
   de la position visée ;
4. la recherche va de la date de l'audit à maintenant : aucune date de la ligne abîmée ne la réduit ;
5. toutes ses transactions sortent de cette position-là, et aucune position ouverte ne porte son numéro : il en aurait
   ouvert une ;
6. il est terminé, et ses transactions font exactement le volume qu'il dit exécuté.

**Le volume signé manque à la preuve.** « Entière » ou « en partie » se juge sur le volume demandé que montre l'ordre du
courtier, et l'issue écrite dit que le volume signé n'a pas été comparé.

**« Refusée » demande un ordre vu**, terminé sans exécution. L'absence de trace ne conclut jamais rien : une seconde
fermeture en dépend.

**La recherche s'espace** (``ProofSchedule``) : une fermeture sans trace le restera peut-être toujours, et ses lectures
prennent le quota des autres. L'audit, que la base parcourt en entier, ne se relit que toutes les cinq minutes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final, Protocol
from uuid import UUID

from traderia.control.proof_schedule import ProofSchedule
from traderia.core.ids import order_comment
from traderia.core.order_comments import NAMES_THE_COMMAND, CommentMatch, classify_comment
from traderia.core.ports import BrokerDeal, BrokerOrder, BrokerPosition, Clock, DealEntryRaw

from .position_numbers import RecordedNumbers
from .reconcile import ReconcileQuery, ReconcileResult, TradeHistoryReader, reconcile, settles
from .xm_settling import server_window

AUDIT_AGAIN: Final = timedelta(minutes=5)


class LostText(Protocol):
    """``storage.db.lost_closes.LostClose``."""

    @property
    def account_ref(self) -> str: ...

    @property
    def symbol(self) -> str: ...

    @property
    def position_ticket(self) -> int: ...

    @property
    def issued_at(self) -> datetime: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class _Seen:
    """Chaque liste, lue une seule fois et sans filtre : un ordre d'un autre numéro magique qui porte notre commentaire
    est un doute, pas une absence. ``reconcile`` relit ces mêmes listes."""

    held: tuple[BrokerPosition, ...]
    orders: tuple[BrokerOrder, ...]  # en attente, puis de l'historique
    deals: tuple[BrokerDeal, ...]

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        return tuple(one for one in self.held if one.magic == magic)

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        return ()  # déjà parmi ``orders``

    def history_orders(
        self, start: int, end: int, *, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        return tuple(one for one in self.orders if one.magic == magic)

    def history_deals(
        self,
        start: int,
        end: int,
        *,
        magic: int | None = None,
        comment: str | None = None,
        position_ticket: int | None = None,
    ) -> tuple[BrokerDeal, ...]:
        return tuple(one for one in self.deals if one.magic == magic)


class LostCloses:
    """Un compte, un seul fil. ``told`` : ce que la base dit encore, ou ``None``. ``noted`` : les numéros de la position
    pour laquelle le carnet a noté la commande (``ExitBook.aimed_at``). ``monotonic`` : une horloge sans recul."""

    def __init__(
        self,
        account_ref: str,
        *,
        magic: int,
        told: Callable[[UUID], LostText | None],
        noted: Callable[[str, UUID], frozenset[int]],
        recorded: RecordedNumbers,
        server_offset: Callable[[], int | None],
        clock: Clock,
        clock_skew: timedelta,
        monotonic: Callable[[], float],
    ) -> None:
        self._ref, self._magic, self._told, self._noted = account_ref, magic, told, noted
        self._recorded, self._offset, self._clock, self._skew = recorded, server_offset, clock, clock_skew
        self._monotonic = monotonic
        self._plans: dict[UUID, ProofSchedule] = {}
        self._known: dict[UUID, LostText] = {}  # une réponse de l'audit ne change plus
        self._silent: dict[UUID, float] = {}  # la base ne dit pas ce que visait celle-ci : pas avant cet instant

    def due(self, command_id: UUID) -> bool:
        plan = self._plans.get(command_id)
        return self._monotonic() >= self._silent.get(command_id, 0) and (plan is None or plan.due(command_id))

    def search(self, broker: TradeHistoryReader, command_id: UUID) -> ReconcileResult | None:
        """Une issue prouvée, ou ``None`` : un doute, quel qu'il soit. Une lecture en échec lève, et reste due."""
        lost = self._known.get(command_id) or self._told(command_id)
        if lost is None or lost.account_ref != self._ref:
            self._silent[command_id] = self._monotonic() + AUDIT_AGAIN.total_seconds()
            return None
        self._known[command_id] = lost
        found = self._found(broker, command_id, lost)
        if found is not None and settles(found):
            return found
        self._plans.setdefault(command_id, ProofSchedule(self._monotonic)).failed(command_id)
        return None

    def _found(self, broker: TradeHistoryReader, command_id: UUID, lost: LostText) -> ReconcileResult | None:
        ticket = lost.position_ticket
        pairs = self._recorded(self._ref, frozenset({ticket}))
        identifiers = frozenset({ticket} | {identifier for one, identifier in pairs if one == ticket})
        noted = self._noted(self._ref, command_id)
        if noted and noted.isdisjoint(identifiers):  # le carnet et l'audit nomment deux positions
            return None
        now = self._clock.now()
        if now + self._skew <= lost.issued_at:  # une heure en doute : rien ne se cherche dans une période vide
            return None
        start, end = server_window(lost.issued_at - self._skew, now + self._skew, self._offset())
        seen = _Seen(
            held=broker.positions(),
            orders=(*broker.open_orders(), *broker.history_orders(start, end)),
            deals=broker.history_deals(start, end),
        )
        order = _ours(seen, order_comment(command_id))
        if order is None or not self._all_ours(order, seen) or not self._fits(order, lost.symbol, identifiers, seen):
            return None
        query = ReconcileQuery(
            comment=order.comment,
            magic=self._magic,
            symbol=lost.symbol,
            volume=order.volume_initial,
            window_start=start,
            window_end=end,
            tickets_before=None,
            position_identifiers=identifiers,
        )
        return reconcile(seen, query)

    def _all_ours(self, order: BrokerOrder, seen: _Seen) -> bool:
        """``reconcile`` ne lit que notre numéro magique : il tairait cet ordre, ou une de ses transactions, et
        conclurait sur le reste."""
        numbers = {order.magic}
        numbers |= {one.magic for one in seen.deals if one.order_ticket == order.ticket}
        return numbers == {self._magic}

    @staticmethod
    def _fits(order: BrokerOrder, symbol: str, identifiers: frozenset[int], seen: _Seen) -> bool:
        """Ce que ``reconcile`` ne demande pas, ou pas aussi strictement. Le symbole de l'ordre, lui, y est vérifié."""
        named = {one.symbol for one in seen.held if one.identifier in identifiers}
        named |= {one.symbol for one in seen.deals if one.position_ticket in identifiers}
        its_deals = [one for one in seen.deals if one.order_ticket == order.ticket]
        return (
            named == {symbol}
            and (not order.position_ticket or order.position_ticket in identifiers)  # nul tant que rien n'est exécuté
            and all(one.entry_raw == DealEntryRaw.OUT and one.position_ticket in identifiers for one in its_deals)
            and all(one.identifier != order.ticket for one in seen.held)
            and order.done_time_msc is not None
            and order.volume_initial > 0
        )


def _ours(seen: _Seen, comment: str) -> BrokerOrder | None:
    """Le seul ordre qui nomme cette commande, si son commentaire est entier. Un second ordre, ou une transaction d'un
    autre ordre, qui la nomme aussi est un doute."""

    def names(observed: str) -> bool:
        return classify_comment(observed, comment) in NAMES_THE_COMMAND

    orders = {one.ticket: one for one in seen.orders if names(one.comment)}
    tickets: set[int | None] = {*orders, *(one.order_ticket for one in seen.deals if names(one.comment))}
    if len(tickets) != 1 or len(orders) != 1:
        return None
    [order] = orders.values()
    return order if classify_comment(order.comment, comment) is CommentMatch.EXACT else None


__all__ = ["LostCloses", "LostText"]
