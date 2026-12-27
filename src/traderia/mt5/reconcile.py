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
- pour une fermeture dont la position est connue, l'identifiant de position de ses transactions : une transaction d'une
  autre position, ou qui ouvre, n'est pas la sienne. Si rien d'autre n'écartait ce candidat, le motif le dit
  (``ONLY_ANOTHER_POSITION``) : « aucune trace » tairait ce qui a été vu ;
- la nouveauté du ticket (absent de l'instantané pris avant l'envoi) et son heure (fenêtre consultée).

Un candidat est CONFIRMÉ par le ticket connu, ou par le commentaire corroboré par les attributs ; il est PROBABLE sur
les seuls attributs (commentaire perdu) : la conclusion revient alors à un humain. Toute contradiction (ticket connu
mais symbole différent, plusieurs candidats) donne ``AMBIGUOUS``.

L'historique de MT5 peut arriver en retard : des transactions sans ordre, un ordre exécuté sans transactions, une
position sans transaction donnent ``INCOMPLETE`` (relire plus tard). De même quand le volume que l'ordre dit exécuté
(demandé moins restant) n'est pas celui des transactions lues : ni « rien exécuté », ni « partiel définitif » ne se
conclut sur une transaction en retard (H-XM-ORDER-REMAINDER). ``NO_TRACE`` n'est jamais la preuve d'une
absence de transmission : seulement l'absence de trace dans ce qui a été consulté.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final, Literal, Protocol
from uuid import UUID

from traderia.core.contracts.enums import CommandStatus, Side
from traderia.core.ids import COMMENT_PREFIX
from traderia.core.order_comments import MIN_COMMENT_PREFIX, CommentMatch, classify_comment
from traderia.core.ports import (
    BrokerDeal,
    BrokerOrder,
    BrokerOrderType,
    BrokerPosition,
    DealEntryRaw,
    DealTypeRaw,
    OrderState,
)

from .settlement import Settlement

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
    tickets_before: frozenset[int] | None = frozenset()
    """Numéros des ordres et des positions du compte juste avant l'envoi. ``None`` : liste absente (sortie, commande
    ancienne) ; ce n'est pas une liste vide, qui prouve que rien n'était ouvert."""
    position_identifiers: frozenset[int] | None = None
    """Pour une fermeture : tout identifiant que la position visée peut porter. ``None`` : inconnu, rien ne s'écarte."""

    def __post_init__(self) -> None:
        if not self.comment.startswith(COMMENT_PREFIX) or self.window_end <= self.window_start or self.volume <= 0:
            raise ValueError("commentaire du système, fenêtre [début, fin) non vide et volume positif")
        if self.position_identifiers is not None and (self.order_type is not None or not self.position_identifiers):
            raise ValueError("identifiants de position : pour une fermeture seulement, et jamais vides")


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
    if query.position_identifiers is not None and deals:
        closing = all(d.entry_raw != int(DealEntryRaw.IN) for d in deals)
        _check(evidence, conflicts, closing, "DEAL_DIRECTION")
        told = {d.position_ticket for d in deals}  # l'identifiant, jamais le ticket ; ``None`` ne prouve rien
        if None not in told and (told <= query.position_identifiers or told.isdisjoint(query.position_identifiers)):
            _check(evidence, conflicts, told <= query.position_identifiers, "POSITION")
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
    if query.position_identifiers is not None and ticket in query.position_identifiers:
        conflicts.append("OPENING_ORDER")  # l'ordre qui a ouvert la position : l'identifiant est son numéro
    evidence += ["KNOWN_TICKET"] if ticket_known else []
    evidence += [f"COMMENT_{comment_match}"] if strong else []
    before = query.tickets_before
    already_there = before is not None and ticket in before
    if not already_there:
        evidence.append("TICKETS_BEFORE_UNKNOWN" if before is None else "NEW_TICKET")
    confidence: Confidence | None = None
    if ticket_known or strong:
        confidence = Confidence.CONFIRMED  # une contradiction éventuelle rendra le résultat AMBIGUOUS
    elif comment_match is CommentMatch.NONE and not conflicts and not already_there and "IN_WINDOW" in evidence:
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


def _late_history(match: Candidate) -> str | None:
    """Ce que l'ordre dit avoir exécuté n'est pas ce que montrent les transactions ou la position : motif."""
    order = match.order
    if order is None:
        return None
    if order.volume_initial - order.volume_current != match.filled_volume:
        unseen = order.state is OrderState.FILLED and not match.deals
        return "ORDER_DONE_WITHOUT_DEALS" if unseen else "DEALS_DISAGREE_WITH_ORDER"
    return "POSITION_WITHOUT_DEALS" if match.position is not None and not match.deals else None


def _only_elsewhere(seen: Candidate) -> bool:
    """Sans l'identifiant de sa position, ce candidat aurait convenu."""
    alone = seen.conflicts == ("POSITION_MISMATCH",) and seen.comment_match is CommentMatch.NONE
    return alone and "IN_WINDOW" in seen.evidence


def _without_fill(order: BrokerOrder | None) -> tuple[ReconcileStatus, bool, tuple[str, ...]]:
    if order is None:
        return ReconcileStatus.INCOMPLETE, False, ("POSITION_WITHOUT_ORDER_OR_DEALS",)
    if order.state in _FINAL_WITHOUT_FILL:
        return ReconcileStatus.NOT_EXECUTED, True, ()
    if order.done_time_msc is None:
        return ReconcileStatus.PENDING, False, ()
    return ReconcileStatus.INCOMPLETE, False, ("ORDER_DONE_WITHOUT_DEALS",)


def _outcome(query: ReconcileQuery, match: Candidate) -> tuple[ReconcileStatus, bool, tuple[str, ...]]:
    filled, order, late = match.filled_volume, match.order, _late_history(match)
    if late is not None:
        return ReconcileStatus.INCOMPLETE, False, (late,)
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
        elsewhere = ("ONLY_ANOTHER_POSITION",) if any(map(_only_elsewhere, candidates)) else ()
        return ReconcileResult(ReconcileStatus.NO_TRACE, query, reasons=elsewhere, candidates=candidates)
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


# ------------------------------------------------------------------------------------------------------------------
# Registre des issues inconnues : bloquant jusqu'à résolution
#
# Une commande dont l'issue est inconnue (``UNKNOWN``) entre au registre et y reste tant que sa réconciliation n'a pas
# établi un état SÛR du courtier. Tant qu'une entrée est ouverte, toute commande qui augmente le risque est refusée ;
# la réduction du risque reste permise. Rien n'est jamais renvoyé : une nouvelle tentative est une nouvelle décision,
# sous un nouvel identifiant, après clôture.
#
# - FILLED, PENDING, NOT_EXECUTED (candidat CONFIRMÉ, sans conflit) : clôture automatique ;
# - PARTIALLY_FILLED : clôture seulement si le résultat est ``final`` (reliquat clos chez le courtier). Un reliquat
#   encore ouvert garde l'entrée ouverte et bloquante ; on relit plus tard, rien n'est renvoyé (ADR 0045) ;
# - INCOMPLETE, NO_TRACE : reste ouverte, relire plus tard ; une absence de trace ne prouve jamais une absence
#   d'exécution, aucun délai ne la transforme en « non transmis ». Si l'historique ne se complète jamais, l'entrée reste
#   ``UNKNOWN`` sans fin : les entrées attendent, les sorties partent. Exception : si c'est une fermeture qui reste sans
#   issue, aucune seconde ne part sur sa position, dont le stop reste chez le courtier ;
# - PROBABLE, AMBIGUOUS : reste ouverte et attend une décision humaine explicite (``OwnerResolution``), auditée, qui
#   désigne le ticket retenu parmi les candidats observés et la preuve consultée.
# ------------------------------------------------------------------------------------------------------------------

SETTLING_STATUSES: Final = frozenset(
    {
        ReconcileStatus.FILLED,
        ReconcileStatus.PARTIALLY_FILLED,
        ReconcileStatus.PENDING,
        ReconcileStatus.NOT_EXECUTED,
    }
)
OWNER_STATUSES: Final = frozenset({ReconcileStatus.PROBABLE, ReconcileStatus.AMBIGUOUS})


def settles(result: ReconcileResult) -> bool:
    """La réconciliation établit-elle un état sûr qui sort la commande du registre ? Une exécution partielle seulement
    si elle est définitive (ADR 0045) ; la passerelle suit la même règle (``dispatch.settled_status``)."""
    if result.status is ReconcileStatus.PARTIALLY_FILLED:
        return result.final
    return result.status in SETTLING_STATUSES


class OutstandingError(RuntimeError):
    """Opération refusée sur le registre des issues inconnues."""


class OrderAuditRecorder(Protocol):
    def record(
        self,
        category: Literal["ORDER"],
        action: str,
        *,
        subject_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
    ) -> object: ...


@dataclass(frozen=True, slots=True)
class OwnerResolution:
    """Décision humaine sur une réconciliation PROBABLE ou AMBIGUOUS (ou restée sans trace). Ne déclenche rien chez le
    courtier : elle consigne ce que le propriétaire a constaté (terminal, relevé du courtier)."""

    command_id: UUID
    status: ReconcileStatus  # état constaté : FILLED, PARTIALLY_FILLED, PENDING ou NOT_EXECUTED
    order_ticket: int | None  # ticket retenu, parmi les candidats observés ; None seulement pour NOT_EXECUTED
    evidence: str  # preuve consultée, en clair (jamais un secret)
    decided_by: str  # référence du décideur (jamais un identifiant de compte)
    decided_at: datetime

    def __post_init__(self) -> None:
        if self.status not in SETTLING_STATUSES:
            raise ValueError("une résolution constate un état sûr : FILLED, PARTIALLY_FILLED, PENDING ou NOT_EXECUTED")
        if (self.order_ticket is None) != (self.status is ReconcileStatus.NOT_EXECUTED):
            raise ValueError("un état transmis désigne son ticket ; NOT_EXECUTED n'en désigne aucun")
        if not self.evidence.strip() or not self.decided_by.strip():
            raise ValueError("une résolution nomme sa preuve et son décideur")


@dataclass(frozen=True, slots=True)
class Outstanding:
    command_id: UUID
    query: ReconcileQuery
    opened_at: datetime
    last: ReconcileResult | Settlement | None = None
    stop_move_of: int | None = None  # position dont la commande déplaçait le stop
    decision: OwnerResolution | None = None  # décision du propriétaire (C11) : jamais un fait du courtier
    released: bool = False  # levé (ADR 0048, amendement 1) : ne retient plus que les stops de sa position

    @property
    def needs_owner(self) -> bool:
        return isinstance(self.last, ReconcileResult) and self.last.status in OWNER_STATUSES


class OutstandingBook:
    """Commandes à l'issue inconnue, en mémoire du connecteur (persistance avec la passerelle, jalon 1.6). Un seul fil
    l'utilise : celui du connecteur."""

    def __init__(self, audit: OrderAuditRecorder) -> None:
        self._audit = audit
        self._open: dict[UUID, Outstanding] = {}
        self._held = False

    @property
    def blocking(self) -> bool:
        """Une entrée décidée par le propriétaire ne bloque plus le registre ; elle y reste jusqu'à une preuve du
        courtier (C11). Le calcul des risques ne la perd pas pour autant : sans issue certaine au journal, elle reste
        une entrée sans issue (``ENTRY_UNSETTLED``). Un déplacement de stop levé ne bloque plus non plus, et reste lui
        aussi au registre. ``hold`` retient toutes les entrées, quel que soit le registre."""
        return self._held or any(entry.decision is None and not entry.released for entry in self._open.values())

    @property
    def held(self) -> bool:
        return self._held

    def hold(self) -> None:
        """Retient toutes les entrées du compte (``stop_move_releases``) : une levée est à revérifier."""
        self._held = True

    def free(self) -> None:
        self._held = False

    def entries(self) -> tuple[Outstanding, ...]:
        return tuple(self._open.values())

    def stop_move_unknown(self, position_ticket: int) -> bool:
        """Un déplacement de stop de cette position est-il à l'issue inconnue ? Un second attendrait sa résolution : la
        première demande, en retard, pourrait sinon élargir le stop posé par la seconde. Une décision du propriétaire
        n'y change rien, ni une levée : seule une preuve du courtier le libère (C11)."""
        return any(entry.stop_move_of == position_ticket for entry in self._open.values())

    def open(self, command_id: UUID, query: ReconcileQuery, *, opened_at: datetime, stop_move_of: int | None) -> None:
        if command_id in self._open:
            raise OutstandingError("commande déjà au registre des issues inconnues")
        self._open[command_id] = Outstanding(command_id, query, opened_at, stop_move_of=stop_move_of)
        self._audit.record("ORDER", "order.outcome.unknown", subject_id=str(command_id), payload={})

    def reopen(self, command_id: UUID, query: ReconcileQuery, *, opened_at: datetime, stop_move_of: int | None) -> None:
        """Après un redémarrage, rouvre une commande que le journal garde ``UNKNOWN`` (ADR 0045, règle 8). Le registre
        se déduit du journal : ``query`` et ``opened_at`` (instant de ``SENDING``) viennent de ce qu'il en garde. Le
        dernier résultat lu ne survit pas : il faut relire avant toute décision humaine."""
        if command_id in self._open:
            raise OutstandingError("commande déjà au registre des issues inconnues")
        self._open[command_id] = Outstanding(command_id, query, opened_at, stop_move_of=stop_move_of)
        self._audit.record("ORDER", "order.outcome.unknown_restored", subject_id=str(command_id), payload={})

    def record(self, command_id: UUID, result: ReconcileResult) -> bool:
        """Consigne une réconciliation ; rend ``True`` si la commande sort du registre (état sûr et confirmé)."""
        entry = self._require(command_id)
        if result.query != entry.query:
            raise OutstandingError("réconciliation d'une autre requête que celle de la commande")
        settled = settles(result)
        payload: dict[str, Any] = {"status": result.status.value, "reasons": list(result.reasons)}
        if entry.decision is not None and settled:  # la preuve du courtier l'emporte ; l'écart est consigné
            payload["after_owner_decision"] = entry.decision.status.value
            payload["agrees_with_decision"] = entry.decision.status is result.status
        if settled:
            del self._open[command_id]
            self._audit.record("ORDER", "order.reconciled", subject_id=str(command_id), payload=payload)
            return True
        self._open[command_id] = replace(entry, last=result)
        action = "order.reconciliation.needs_owner" if result.status in OWNER_STATUSES else "order.reconciliation.open"
        self._audit.record("ORDER", action, subject_id=str(command_id), payload=payload)
        return False

    def apply(self, command_id: UUID, settlement: Settlement) -> bool:
        """Consigne la lecture qui suit un stop déplacé ou une annulation ; rend ``True`` si l'entrée cesse de bloquer.
        Une issue établie sort du registre. Sans preuve, la commande y **reste**, levée : elle ne retient plus les
        entrées, et aucun autre déplacement de stop ne part sur sa position (ADR 0048, amendement 1). L'appelant a
        d'abord écrit la levée en base ; sans elle, la base refuse toujours les entrées."""
        entry = self._require(command_id)
        payload = {"status": settlement.status.value, "reason": settlement.reason}
        if not settlement.closes:
            self._open[command_id] = replace(entry, last=settlement)
            action = "order.reconciliation.open"
        elif settlement.status is CommandStatus.UNKNOWN:
            self._open[command_id] = replace(entry, last=settlement, released=True)
            action = "order.outcome.no_longer_blocking"
        else:
            del self._open[command_id]
            action = "order.reconciled"
        self._audit.record("ORDER", action, subject_id=str(command_id), payload=payload)
        return settlement.closes

    def resolve(self, resolution: OwnerResolution) -> None:
        """Décision humaine (C11) : elle lève le blocage du registre, mais n'est jamais un fait du courtier. L'entrée
        reste au registre avec sa décision, jusqu'à ce qu'une preuve du courtier la règle (``record`` ou ``apply``),
        conforme ou contraire. Le journal garde l'issue inconnue : rien ici ne l'appelle. Le ticket retenu doit
        figurer parmi les candidats que la réconciliation a observés : une décision ne crée pas de preuve non lue."""
        entry = self._require(resolution.command_id)
        if entry.decision is not None:
            raise OutstandingError("commande déjà décidée : seule une preuve du courtier la règle désormais")
        if entry.last is None:
            raise OutstandingError("aucune réconciliation consignée : réconcilier avant de décider")
        candidates = entry.last.candidates if isinstance(entry.last, ReconcileResult) else ()
        observed = {c.order_ticket for c in candidates}
        if resolution.order_ticket is not None and resolution.order_ticket not in observed:
            raise OutstandingError("ticket retenu absent des candidats observés : relire l'historique d'abord")
        self._open[resolution.command_id] = replace(entry, decision=resolution)
        self._audit.record(
            "ORDER",
            "order.reconciliation.resolved_by_owner",
            subject_id=str(resolution.command_id),
            payload={
                "decision_only": True,
                "broker_outcome": CommandStatus.UNKNOWN.value,
                "from_status": entry.last.status.value,
                "status": resolution.status.value,
                "order_ticket": resolution.order_ticket,
                "evidence": resolution.evidence,
                "decided_by": resolution.decided_by,
                "decided_at": resolution.decided_at.isoformat(),
            },
        )

    def _require(self, command_id: UUID) -> Outstanding:
        entry = self._open.get(command_id)
        if entry is None:
            raise OutstandingError("commande absente du registre des issues inconnues")
        return entry


__all__ = [
    "MIN_COMMENT_PREFIX",
    "OWNER_STATUSES",
    "SETTLING_STATUSES",
    "Candidate",
    "CommentMatch",
    "Confidence",
    "OrderAuditRecorder",
    "Outstanding",
    "OutstandingBook",
    "OutstandingError",
    "OwnerResolution",
    "ReconcileQuery",
    "ReconcileResult",
    "ReconcileStatus",
    "TradeHistoryReader",
    "classify_comment",
    "reconcile",
    "settles",
]
