"""Réconciliation d'un envoi à l'issue inconnue : retrouver chez le courtier ce qu'a produit la commande, avant toute
décision. Une issue inconnue ne déclenche JAMAIS de renvoi automatique ; une nouvelle tentative éventuelle est une
nouvelle décision, sous un nouvel identifiant de commande, après réconciliation.

Le commentaire ``order_comment(command_id)`` est UNE preuve parmi d'autres, jamais la seule quand d'autres sont
disponibles. Pour chaque ordre candidat (ordres en attente, historique des ordres, transactions, positions, regroupés
par numéro d'ordre), on confronte :

- le numéro d'ordre ou de transaction connu (réponse partielle reçue), preuve la plus forte ;
- le commentaire : exact, tronqué par le serveur (préfixe d'au moins ``MIN_COMMENT_PREFIX`` caractères), prolongé, ou
  modifié/effacé (sans valeur de preuve) ; un commentaire d'une AUTRE commande du système exclut le candidat ;
- le symbole, le type d'ordre, le volume demandé, le stop, le numéro magique (filtre de lecture) ;
- la nouveauté du ticket (absent de l'instantané pris avant l'envoi) et son heure (fenêtre consultée).

Un candidat est CONFIRMÉ par le ticket connu, ou par le commentaire corroboré par les attributs ; il est PROBABLE sur
les seuls attributs (commentaire perdu) : la conclusion revient alors à un humain. Toute contradiction (ticket connu
mais symbole différent, plusieurs candidats) donne ``AMBIGUOUS``.

L'historique de MT5 peut arriver en retard : des transactions sans ordre, un ordre exécuté sans transactions, une
position sans transaction donnent ``INCOMPLETE`` (relire plus tard). ``NO_TRACE`` n'est jamais la preuve d'une
absence de transmission : seulement l'absence de trace dans ce qui a été consulté.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Final, Protocol

from traderia.core.contracts.enums import Side
from traderia.core.ids import COMMENT_PREFIX
from traderia.core.ports import (
    BrokerDeal,
    BrokerOrder,
    BrokerOrderType,
    BrokerPosition,
    DealEntryRaw,
    DealTypeRaw,
    OrderState,
)

MIN_COMMENT_PREFIX: Final = len(COMMENT_PREFIX) + 6  # 30 bits du suffixe : collision fortuite négligeable
_FINAL_WITHOUT_FILL: Final = frozenset({OrderState.CANCELED, OrderState.REJECTED, OrderState.EXPIRED})


class TradeHistoryReader(Protocol):
    """Les quatre lectures du port courtier dont la réconciliation a besoin (``BrokerPort`` les fournit)."""

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]: ...

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]: ...

    def history_orders(
        self, start: int, end: int, *, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]: ...

    def history_deals(
        self,
        start: int,
        end: int,
        *,
        magic: int | None = None,
        comment: str | None = None,
        position_ticket: int | None = None,
    ) -> tuple[BrokerDeal, ...]: ...


class ReconcileStatus(StrEnum):
    FILLED = "FILLED"  # transmis et entièrement exécuté
    PARTIALLY_FILLED = "PARTIALLY_FILLED"  # transmis, exécuté en partie (reste en attente ou annulé)
    PENDING = "PENDING"  # transmis, ordre en attente, rien d'exécuté
    NOT_EXECUTED = "NOT_EXECUTED"  # transmis, refusé, annulé ou expiré sans exécution
    INCOMPLETE = "INCOMPLETE"  # trace trouvée mais historique incomplet : relire plus tard
    PROBABLE = "PROBABLE"  # correspondance sur les seuls attributs : confirmation humaine
    NO_TRACE = "NO_TRACE"  # aucune trace dans la fenêtre consultée (jamais une preuve de non-transmission)
    AMBIGUOUS = "AMBIGUOUS"  # plusieurs candidats ou preuves contradictoires : intervention humaine


class CommentMatch(StrEnum):
    EXACT = "EXACT"
    TRUNCATED = "TRUNCATED"
    EXTENDED = "EXTENDED"
    OTHER_COMMAND = "OTHER_COMMAND"  # commentaire d'une autre commande du système
    NONE = "NONE"  # vide, modifié ou étranger : sans valeur de preuve


class Confidence(StrEnum):
    CONFIRMED = "CONFIRMED"
    PROBABLE = "PROBABLE"


@dataclass(frozen=True, slots=True)
class ReconcileQuery:
    comment: str  # order_comment(command_id)
    magic: int
    symbol: str
    volume: Decimal
    window_start: int  # valeur brute MT5, secondes : [début, fin)
    window_end: int
    order_type: BrokerOrderType | None = None  # None : fermeture ou modification d'une position
    stop_loss: Decimal | None = None
    known_order_ticket: int | None = None  # tiré d'une réponse partielle, s'il y en a une
    known_deal_ticket: int | None = None
    tickets_before: frozenset[int] = frozenset()  # tickets d'ordres et de positions vus avant l'envoi

    def __post_init__(self) -> None:
        if not self.comment.startswith(COMMENT_PREFIX) or self.window_end <= self.window_start or self.volume <= 0:
            raise ValueError("commentaire du système, fenêtre [début, fin) non vide et volume positif")


@dataclass(frozen=True, slots=True)
class Candidate:
    order_ticket: int
    order: BrokerOrder | None
    deals: tuple[BrokerDeal, ...]
    position: BrokerPosition | None
    comment_match: CommentMatch
    evidence: tuple[str, ...]
    conflicts: tuple[str, ...]
    confidence: Confidence | None  # None : ne correspond pas

    @property
    def filled_volume(self) -> Decimal:
        return sum((d.volume for d in self.deals), Decimal(0))


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    status: ReconcileStatus
    query: ReconcileQuery
    matched: tuple[Candidate, ...] = ()
    reasons: tuple[str, ...] = ()
    filled_volume: Decimal = Decimal(0)
    final: bool = False  # vrai si l'état ne peut plus évoluer (relecture inutile)
    candidates: tuple[Candidate, ...] = field(default=(), repr=False)


def classify_comment(observed: str, expected: str) -> CommentMatch:
    if observed == expected:
        return CommentMatch.EXACT
    if observed.startswith(expected):
        return CommentMatch.EXTENDED
    if expected.startswith(observed):  # tronqué : preuve seulement au-delà de MIN_COMMENT_PREFIX caractères
        return CommentMatch.TRUNCATED if len(observed) >= MIN_COMMENT_PREFIX else CommentMatch.NONE
    if observed.startswith(COMMENT_PREFIX):
        return CommentMatch.OTHER_COMMAND
    return CommentMatch.NONE


def _group(
    positions: Iterable[BrokerPosition],
    orders: Iterable[BrokerOrder],
    deals: Iterable[BrokerDeal],
) -> dict[int, tuple[BrokerOrder | None, list[BrokerDeal], BrokerPosition | None]]:
    groups: dict[int, tuple[BrokerOrder | None, list[BrokerDeal], BrokerPosition | None]] = {}
    for order in orders:
        _, d, p = groups.get(order.ticket, (None, [], None))
        groups[order.ticket] = (order, d, p)
    for deal in deals:
        if deal.order_ticket is None:
            continue
        o, d, p = groups.get(deal.order_ticket, (None, [], None))
        d.append(deal)
        groups[deal.order_ticket] = (o, d, p)
    for position in positions:
        # L'identifiant d'une position est le ticket de l'ordre qui l'a ouverte.
        o, d, _ = groups.get(position.identifier, (None, [], None))
        groups[position.identifier] = (o, d, position)
    return groups


def _comment_match(query: ReconcileQuery, comments: list[str]) -> CommentMatch:
    matches = [classify_comment(c, query.comment) for c in comments]
    for strong in (CommentMatch.EXACT, CommentMatch.TRUNCATED, CommentMatch.EXTENDED):
        if strong in matches:
            return strong
    return CommentMatch.OTHER_COMMAND if CommentMatch.OTHER_COMMAND in matches else CommentMatch.NONE


def _check(evidence: list[str], conflicts: list[str], ok: bool, name: str) -> None:
    (evidence if ok else conflicts).append(name if ok else f"{name}_MISMATCH")


def _attributes(
    query: ReconcileQuery,
    order: BrokerOrder | None,
    deals: list[BrokerDeal],
    position: BrokerPosition | None,
) -> tuple[list[str], list[str]]:
    evidence: list[str] = []
    conflicts: list[str] = []
    symbols = {d.symbol for d in deals}
    symbols |= {order.symbol} if order is not None else set()
    symbols |= {position.symbol} if position is not None else set()
    _check(evidence, conflicts, symbols == {query.symbol}, "SYMBOL")
    if order is not None:
        _check(evidence, conflicts, order.volume_initial == query.volume, "VOLUME")
        if query.order_type is not None:
            _check(evidence, conflicts, order.order_type is query.order_type, "ORDER_TYPE")
        if query.stop_loss is not None and order.stop_loss is not None:
            _check(evidence, conflicts, order.stop_loss == query.stop_loss, "STOP_LOSS")
    if query.order_type is not None and deals:
        side_raw = int(DealTypeRaw.BUY if query.order_type.side is Side.BUY else DealTypeRaw.SELL)
        same = all(d.entry_raw == int(DealEntryRaw.IN) and d.type_raw == side_raw for d in deals)
        _check(evidence, conflicts, same, "DEAL_DIRECTION")
    if sum((d.volume for d in deals), Decimal(0)) > query.volume:
        conflicts.append("FILLED_ABOVE_REQUEST")
    times = [d.time_msc for d in deals]
    times += [order.setup_time_msc] if order is not None else []
    times += [position.open_time_msc] if position is not None else []
    if times and min(times) >= query.window_start * 1000:
        evidence.append("IN_WINDOW")
    return evidence, conflicts


def _assess(
    query: ReconcileQuery,
    ticket: int,
    order: BrokerOrder | None,
    deals: list[BrokerDeal],
    position: BrokerPosition | None,
) -> Candidate:
    comments = [d.comment for d in deals]
    comments += [order.comment] if order is not None else []
    comments += [position.comment] if position is not None else []
    comment_match = _comment_match(query, comments)
    strong = comment_match in (CommentMatch.EXACT, CommentMatch.TRUNCATED, CommentMatch.EXTENDED)
    ticket_known = ticket == query.known_order_ticket or (
        query.known_deal_ticket is not None and any(d.ticket == query.known_deal_ticket for d in deals)
    )
    evidence, conflicts = _attributes(query, order, deals, position)
    evidence += ["KNOWN_TICKET"] if ticket_known else []
    evidence += [f"COMMENT_{comment_match}"] if strong else []
    evidence += ["NEW_TICKET"] if ticket not in query.tickets_before else []
    confidence: Confidence | None = None
    if ticket_known or strong:
        confidence = Confidence.CONFIRMED  # une contradiction éventuelle rendra le résultat AMBIGUOUS
    elif comment_match is CommentMatch.NONE and not conflicts and {"NEW_TICKET", "IN_WINDOW"} <= set(evidence):
        confidence = Confidence.PROBABLE if (order is not None or deals) else None
    return Candidate(
        order_ticket=ticket,
        order=order,
        deals=tuple(sorted(deals, key=lambda d: d.time_msc)),
        position=position,
        comment_match=comment_match,
        evidence=tuple(evidence),
        conflicts=tuple(conflicts),
        confidence=confidence,
    )


def _without_fill(order: BrokerOrder | None) -> tuple[ReconcileStatus, bool, tuple[str, ...]]:
    if order is None:
        return ReconcileStatus.INCOMPLETE, False, ("POSITION_WITHOUT_ORDER_OR_DEALS",)
    if order.state in _FINAL_WITHOUT_FILL:
        return ReconcileStatus.NOT_EXECUTED, True, ()
    if order.done_time_msc is None:
        return ReconcileStatus.PENDING, False, ()
    return ReconcileStatus.INCOMPLETE, False, ("ORDER_DONE_WITHOUT_DEALS",)


def _outcome(query: ReconcileQuery, match: Candidate) -> tuple[ReconcileStatus, bool, tuple[str, ...]]:
    filled, order = match.filled_volume, match.order
    if filled == 0:
        return _without_fill(order)
    if filled >= query.volume:
        missing = () if order is not None else ("HISTORY_ORDER_MISSING",)
        return ReconcileStatus.FILLED, not missing, missing
    if order is None:
        return ReconcileStatus.INCOMPLETE, False, ("DEALS_WITHOUT_ORDER",)
    still_open = order.done_time_msc is None and order.state not in _FINAL_WITHOUT_FILL
    return ReconcileStatus.PARTIALLY_FILLED, not still_open, ()


def reconcile(port: TradeHistoryReader, query: ReconcileQuery) -> ReconcileResult:
    """Lecture seule : positions, ordres en attente, historique des ordres et des transactions de la fenêtre."""
    positions = port.positions(magic=query.magic)
    open_orders = port.open_orders(magic=query.magic)
    history_orders = port.history_orders(query.window_start, query.window_end, magic=query.magic)
    deals = port.history_deals(query.window_start, query.window_end, magic=query.magic)
    groups = _group(positions, (*open_orders, *history_orders), deals)
    candidates = tuple(_assess(query, ticket, *parts) for ticket, parts in sorted(groups.items()))
    matched = tuple(c for c in candidates if c.confidence is not None)
    if not matched:
        return ReconcileResult(ReconcileStatus.NO_TRACE, query, candidates=candidates)
    if len(matched) > 1:
        several = ("SEVERAL_CANDIDATES",)
        return ReconcileResult(ReconcileStatus.AMBIGUOUS, query, matched, several, candidates=candidates)
    match = matched[0]
    if match.conflicts:
        return ReconcileResult(ReconcileStatus.AMBIGUOUS, query, matched, match.conflicts, candidates=candidates)
    if match.confidence is Confidence.PROBABLE:
        only = ("ATTRIBUTES_ONLY",)
        return ReconcileResult(
            ReconcileStatus.PROBABLE, query, matched, only, match.filled_volume, candidates=candidates
        )
    status, final, reasons = _outcome(query, match)
    return ReconcileResult(status, query, matched, reasons, match.filled_volume, final, candidates)
