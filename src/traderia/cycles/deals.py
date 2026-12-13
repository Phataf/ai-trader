"""Écritures du registre virtuel tirées des transactions du courtier (AC1-17 ; ADR 0022 et 0025).

Tout est pur : des transactions (``DealRecord``) et le registre entrent, les seules écritures manquantes sortent. Rien
n'est enregistré ici. Seules des transactions ``SIMULATED`` sont acceptées tant que la lecture d'un compte n'est pas
autorisée.

- **Exactement une fois.** L'identifiant d'une écriture se déduit du compte, du mandat, du ticket et de la famille :
  relire les mêmes transactions redonne les mêmes identifiants, que la clé de la table refuse en double. C'est la seule
  exception à ``uuid7()``. Une transaction déjà écrite puis relue avec un autre contenu est refusée, jamais corrigée.
- **Numéro de compte exclu.** Il n'entre jamais dans un identifiant : assez court, il se retrouverait par essais
  successifs. Un compte recréé sous la même référence demande donc un nouveau ``mandate_id``.
- **Jamais d'omission silencieuse.** Une position appartient au mandat de sa commande d'ouverture ; ses sorties, d'où
  qu'elles viennent (stop, gardien, propriétaire), lui appartiennent aussi. Une transaction sans propriétaire connu ou
  sans famille décidée lève une erreur : aucun état n'est calculé, donc aucune entrée. Ce qui relève d'un autre mandat
  ou précède l'ouverture du registre est nommé dans le résultat.
- **Historique en retard.** ``check_positions`` compare les volumes encore ouverts à ceux du courtier. Sans cela, une
  position fermée dont la sortie n'est pas encore lue perdrait son latent sans que sa perte soit comptée.
- La lecture attendue est complète (tout le journal du compte), jamais une fenêtre récente.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from itertools import groupby
from typing import Final
from uuid import UUID, uuid5

from traderia.core.contracts import DataOrigin, DealRecord, LedgerEntry, LedgerEntryKind, Mandate, PositionState, Side
from traderia.core.contracts.enums import DealEntry, DealKind, ExecutionOrigin
from traderia.core.contracts.ledger import GENESIS_HASH
from traderia.core.signing import chain_hash
from traderia.cycles.ledger_view import LedgerViewError, verify_chain
from traderia.cycles.schedule import CycleWindow, require_utc

ZERO: Final = Decimal("0")
K = LedgerEntryKind
_NAMESPACE: Final = UUID("6f0c6d0e-3f0a-5b5e-9d53-0d0f5c1a7b21")  # fixe : le changer ferait compter deux fois
_EXITS: Final = frozenset({DealEntry.OUT, DealEntry.OUT_BY})
_FLOWS: Final = frozenset({K.MANUAL_DEPOSIT, K.MANUAL_WITHDRAWAL})


class DealCode(StrEnum):
    ORIGIN = "ORIGIN"  # provenance autre que SIMULATED
    FOREIGN = "FOREIGN"  # autre compte, autre mandat ou autre registre
    CURRENCY = "CURRENCY"
    FUTURE = "FUTURE"  # fait postérieur à la lecture, ou écriture antérieure au cycle
    CONTRADICTION = "CONTRADICTION"  # même transaction, deux contenus ; registre incohérent
    UNATTRIBUTED = "UNATTRIBUTED"  # position sans mandat connu
    HISTORY_INCOMPLETE = "HISTORY_INCOMPLETE"  # une transaction manque
    BEFORE_OPENING = "BEFORE_OPENING"  # position du mandat plus ancienne que son registre
    UNSUPPORTED = "UNSUPPORTED"  # retournement d'un compte en compensation
    NO_FAMILY = "NO_FAMILY"  # opération dont la famille comptable n'est pas décidée


class DealLedgerError(ValueError):
    """Transactions inexploitables : aucune écriture ni aucun état (le Risk Engine refuse alors)."""

    def __init__(self, code: DealCode, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class AccountKey:
    """Compte que la lecture doit décrire, tel que la configuration le déclare."""

    account_ref: str
    login: int
    server: str
    currency: str


@dataclass(frozen=True, slots=True)
class BookedPosition:
    """Position reconstituée depuis ses transactions."""

    position_ticket: int
    trade_id: UUID
    mandate_id: str
    symbol: str
    side: Side
    open_volume: Decimal


@dataclass(frozen=True, slots=True)
class DealBook:
    """Transactions vérifiées et attribuées."""

    account: AccountKey
    mandate_id: str
    opened_at: datetime
    own: tuple[DealRecord, ...]  # positions du mandat et flux, dans l'ordre du courtier
    positions: tuple[BookedPosition, ...]  # tous mandats confondus, fermées comprises
    other_mandates: tuple[int, ...]  # tickets non comptés ici : positions d'un autre mandat
    before_opening: tuple[int, ...]  # tickets non comptés : antérieurs à l'ouverture du registre

    @property
    def open_trades(self) -> frozenset[UUID]:
        """Trades du mandat dont il reste du volume."""
        return frozenset(
            p.trade_id for p in self.positions if p.mandate_id == self.mandate_id and p.open_volume != ZERO
        )


# --- lecture et attribution -----------------------------------------------------------------------------------------


def _distinct(deals: Iterable[DealRecord]) -> list[DealRecord]:
    seen: dict[int, DealRecord] = {}
    for deal in deals:
        known = seen.setdefault(deal.deal_ticket, deal)
        same = known.model_copy(update={"record_id": deal.record_id, "recorded_at": deal.recorded_at})
        if same != deal:
            raise DealLedgerError(DealCode.CONTRADICTION, "même transaction lue avec deux contenus")
    return sorted(seen.values(), key=lambda d: (d.time_msc, d.deal_ticket))


def _check_deal(deal: DealRecord, account: AccountKey, as_of: datetime) -> None:
    if deal.data_origin is not DataOrigin.SIMULATED:
        raise DealLedgerError(DealCode.ORIGIN, "seules des transactions simulées sont comptées pour l'instant")
    if (deal.account_ref, deal.login, deal.server) != (account.account_ref, account.login, account.server):
        raise DealLedgerError(DealCode.FOREIGN, "transaction d'un autre compte")
    if deal.currency != account.currency:
        raise DealLedgerError(DealCode.CURRENCY, "transaction dans une autre devise que le registre")
    if deal.executed_at > as_of:
        raise DealLedgerError(DealCode.FUTURE, "transaction postérieure à la lecture")
    if deal.kind is DealKind.TRADE:
        if deal.entry is DealEntry.INOUT:
            raise DealLedgerError(DealCode.UNSUPPORTED, "retournement : compte en compensation non pris en charge")
    elif deal.kind is not DealKind.BALANCE or deal.net_amount != deal.profit:
        raise DealLedgerError(DealCode.NO_FAMILY, f"opération sans famille comptable décidée ({deal.kind.value})")


def _trade_id(account_ref: str, position_ticket: int) -> UUID:
    return uuid5(_NAMESPACE, f"trade|{account_ref}|{position_ticket}")


def _owner(entries: Sequence[DealRecord], owners: Mapping[UUID, str]) -> str | None:
    """Mandat commun à toutes les entrées de la position, ou ``None``."""
    found = {
        owners.get(deal.command_id) if deal.origin is ExecutionOrigin.GATEWAY and deal.command_id is not None else None
        for deal in entries
    }
    return found.pop() if len(found) == 1 else None


def _open_volume(entries: Sequence[DealRecord], exits: Sequence[DealRecord]) -> Decimal:
    if not entries:
        raise DealLedgerError(DealCode.HISTORY_INCOMPLETE, "sortie d'une position dont l'entrée manque")
    symbol, side = entries[0].symbol, entries[0].side
    if any(d.symbol != symbol or d.side is not side for d in entries) or any(
        d.symbol != symbol or d.side is side for d in exits
    ):
        raise DealLedgerError(DealCode.CONTRADICTION, "symbole ou sens incohérent dans une même position")
    volume = sum((d.volume_lots for d in entries), ZERO) - sum((d.volume_lots for d in exits), ZERO)
    if volume < ZERO:
        raise DealLedgerError(DealCode.HISTORY_INCOMPLETE, "plus de volume fermé qu'ouvert")
    return volume


def read_deals(
    deals: Iterable[DealRecord],
    *,
    account: AccountKey,
    mandate_id: str,
    owners: Mapping[UUID, str],
    opened_at: datetime,
    as_of: datetime,
) -> DealBook:
    """Vérifie et attribue toutes les transactions du compte. ``owners`` donne le mandat de chaque commande signée."""
    ordered = _distinct(deals)
    for deal in ordered:
        _check_deal(deal, account, as_of)
    own: list[DealRecord] = []
    elsewhere: list[int] = []
    early: list[int] = []
    for flow in (d for d in ordered if d.kind is DealKind.BALANCE):
        if flow.executed_at < opened_at:
            early.append(flow.deal_ticket)
        else:
            own.append(flow)
    positions: list[BookedPosition] = []
    trading = sorted((d for d in ordered if d.kind is DealKind.TRADE), key=lambda d: d.position_ticket or 0)
    for ticket, group in groupby(trading, key=lambda d: d.position_ticket or 0):
        chain = list(group)
        entries = [d for d in chain if d.entry not in _EXITS]
        volume = _open_volume(entries, [d for d in chain if d.entry in _EXITS])
        tickets = [d.deal_ticket for d in chain]
        owner = _owner(entries, owners)
        if owner is None:
            if volume != ZERO or any(d.executed_at >= opened_at for d in chain):
                raise DealLedgerError(DealCode.UNATTRIBUTED, "position sans mandat connu")
            early += tickets
            continue
        if owner == mandate_id:
            if any(d.executed_at < opened_at for d in chain):
                raise DealLedgerError(DealCode.BEFORE_OPENING, "position du mandat antérieure à son registre")
            own += chain
        else:
            elsewhere += tickets
        first = entries[0]
        if first.symbol is None or first.side is None:  # garanti par le contrat DealRecord ; garde de typage
            raise DealLedgerError(DealCode.CONTRADICTION, "entrée sans symbole ni sens")
        positions.append(
            BookedPosition(ticket, _trade_id(account.account_ref, ticket), owner, first.symbol, first.side, volume)
        )
    return DealBook(
        account=account,
        mandate_id=mandate_id,
        opened_at=opened_at,
        own=tuple(sorted(own, key=lambda d: (d.time_msc, d.deal_ticket))),
        positions=tuple(positions),
        other_mandates=tuple(sorted(elsewhere)),
        before_opening=tuple(sorted(early)),
    )


def check_positions(book: DealBook, positions: Sequence[PositionState]) -> None:
    """Les volumes encore ouverts selon les transactions sont exactement ceux que le courtier rapporte."""
    expected = Counter((p.position_ticket, p.symbol, p.side, p.open_volume) for p in book.positions if p.open_volume)
    actual = Counter((p.position_ticket, p.symbol, p.side, p.volume_lots) for p in positions)
    if expected != actual:
        raise DealLedgerError(DealCode.HISTORY_INCOMPLETE, "positions du courtier et transactions ne concordent pas")


def limit_day(instant: datetime) -> date:
    """Journée de la limite « trades par jour » : elle commence à minuit UTC.

    Le mandat ne définit pas cette journée. Elle est distincte des bornes des cycles, qui ne changent jamais un risque
    (règle absolue 12), et de la journée du serveur du courtier."""
    return require_utc(instant, "instant").date()


def trades_today(book: DealBook, *, as_of: datetime) -> int:
    """Positions du mandat ouvertes pendant la journée de ``as_of`` (``limit_day``), encore ouvertes ou non."""
    today = limit_day(as_of)
    return len(
        {
            deal.position_ticket
            for deal in book.own
            if deal.entry is DealEntry.IN and limit_day(deal.executed_at) == today
        }
    )


# --- écritures ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Line:
    deal_ticket: int
    kind: LedgerEntryKind
    amount: Decimal
    effective_at: datetime
    trade_id: UUID | None


def _lines(book: DealBook) -> list[_Line]:
    trades = {p.position_ticket: p.trade_id for p in book.positions}
    lines: list[_Line] = []
    for deal in book.own:
        if deal.kind is DealKind.BALANCE:
            if deal.profit != ZERO:
                kind = K.MANUAL_DEPOSIT if deal.profit > ZERO else K.MANUAL_WITHDRAWAL
                lines.append(_Line(deal.deal_ticket, kind, deal.profit, deal.executed_at, None))
            continue
        trade = trades[deal.position_ticket or 0]
        families = (
            (K.REALIZED_PNL, deal.profit),
            (K.COMMISSION, deal.commission),
            (K.SWAP, deal.swap),
            (K.FEE, deal.fee),
        )
        for kind, amount in families:
            # Une sortie laisse toujours son résultat, même nul : il distingue un trade fermé d'un trade ouvert.
            if amount != ZERO or (kind is K.REALIZED_PNL and deal.entry in _EXITS):
                lines.append(_Line(deal.deal_ticket, kind, amount, deal.executed_at, trade))
    return lines


def _check_register(book: DealBook, register: Sequence[LedgerEntry], mandate: Mandate) -> None:
    if not register:
        raise DealLedgerError(DealCode.FOREIGN, "registre vide : le capital d'ouverture manque")
    try:
        verify_chain(register)
    except LedgerViewError as error:
        raise DealLedgerError(DealCode.CONTRADICTION, "chaîne du registre rompue") from error
    wanted = (book.account.account_ref, book.mandate_id, book.account.currency, DataOrigin.SIMULATED)
    if mandate.mandate_id != book.mandate_id or any(
        (e.account_ref, e.mandate_id, e.currency, e.data_origin) != wanted for e in register
    ):
        raise DealLedgerError(DealCode.FOREIGN, "registre d'un autre compte, d'un autre mandat ou d'une autre devise")
    if register[0].effective_at != book.opened_at:
        raise DealLedgerError(DealCode.BEFORE_OPENING, "transactions lues depuis un autre instant d'ouverture")


def _missing(book: DealBook, register: Sequence[LedgerEntry]) -> list[_Line]:
    """Lignes attendues que le registre n'a pas encore ; toute différence avec ce qui est écrit est refusée."""
    lines = _lines(book)
    expected = {(line.deal_ticket, line.kind): line for line in lines}
    written: set[tuple[int, LedgerEntryKind]] = set()
    for entry in register:
        if entry.kind is K.CORRECTION or not (entry.is_performance or entry.kind in _FLOWS):
            continue
        if entry.deal_ticket is None:
            raise DealLedgerError(DealCode.CONTRADICTION, "flux écrit sans la transaction qui le prouve")
        key = (entry.deal_ticket, entry.kind)
        line = expected.get(key)
        if line is None:
            raise DealLedgerError(DealCode.HISTORY_INCOMPLETE, "écriture dont la transaction n'a pas été relue")
        if key in written or (line.amount, line.effective_at, line.trade_id) != (
            entry.amount,
            entry.effective_at,
            entry.trade_id,
        ):
            raise DealLedgerError(DealCode.CONTRADICTION, "transaction déjà écrite, avec un autre contenu ou deux fois")
        written.add(key)
    return [line for line in lines if (line.deal_ticket, line.kind) not in written]


def _entry_id(account_ref: str, mandate_id: str, subject: str) -> UUID:
    return uuid5(_NAMESPACE, f"entry|{account_ref}|{mandate_id}|{subject}")


def _chained(draft: LedgerEntry) -> LedgerEntry:
    return draft.model_copy(update={"hash": chain_hash(draft)})


def opening_entry(
    *, mandate: Mandate, account: AccountKey, window: CycleWindow, opened_at: datetime, recorded_at: datetime
) -> LedgerEntry:
    """Première écriture d'un registre simulé : le capital de référence du mandat, jamais le solde du compte."""
    if account.account_ref not in mandate.account_refs:
        raise DealLedgerError(DealCode.FOREIGN, "le mandat ne cite pas ce compte")
    if opened_at > window.started_at:
        raise DealLedgerError(DealCode.BEFORE_OPENING, "registre ouvert après le début de son premier cycle")
    return _chained(
        LedgerEntry(
            entry_id=_entry_id(account.account_ref, mandate.mandate_id, "opening"),
            seq=0,
            recorded_at=recorded_at,
            effective_at=opened_at,
            account_ref=account.account_ref,
            mandate_id=mandate.mandate_id,
            mandate_version=mandate.version,
            cycle_id=window.cycle_id,
            kind=K.OPENING_CAPITAL,
            amount=mandate.cycle.capital_reference,
            currency=account.currency,
            data_origin=DataOrigin.SIMULATED,
            prev_hash=GENESIS_HASH,
        )
    )


def new_entries(
    book: DealBook,
    *,
    register: Sequence[LedgerEntry],
    mandate: Mandate,
    window: CycleWindow,
    recorded_at: datetime,
) -> tuple[LedgerEntry, ...]:
    """Écritures qui manquent au registre, chaînées à sa tête. Une transaction constatée en retard va dans le cycle
    ouvert, à sa date effective : elle ne rouvre jamais un cycle clos (ADR 0025)."""
    _check_register(book, register, mandate)
    require_utc(recorded_at, "instant d'écriture")
    if recorded_at < window.started_at:
        raise DealLedgerError(DealCode.FUTURE, "écriture antérieure au début du cycle")
    head, added = register[-1], []
    for line in _missing(book, register):
        head = _chained(
            LedgerEntry(
                entry_id=_entry_id(book.account.account_ref, book.mandate_id, f"{line.deal_ticket}|{line.kind.value}"),
                seq=head.seq + 1,
                recorded_at=recorded_at,
                effective_at=line.effective_at,
                account_ref=book.account.account_ref,
                mandate_id=book.mandate_id,
                mandate_version=mandate.version,
                cycle_id=window.cycle_id,
                kind=line.kind,
                amount=line.amount,
                currency=book.account.currency,
                trade_id=line.trade_id,
                deal_ticket=line.deal_ticket,
                data_origin=DataOrigin.SIMULATED,
                prev_hash=head.hash or "",
            )
        )
        added.append(head)
    return tuple(added)
