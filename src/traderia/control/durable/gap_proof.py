"""Preuve reconstruite d'un trou de lectures : bornes défavorables de l'équité (blocage durable v2.1, § 3).

La preuve ne mesure pas l'équité réelle pendant le trou. Elle en démontre, minute par minute, une **borne basse** qui ne
peut pas être plus favorable que la réalité :

- **prix** : le plus bas de l'offre pour un achat, le plus haut de la demande pour une vente, lus chez le courtier ; une
  barre d'une minute ne borne pas la demande tant que ``H-XM-BAR-SPREAD`` n'est pas prouvée ;
- **coûts** : commission de sortie prévue, swap au début du trou et swap de chaque passage de jour, comptés dès leur
  minute ; un swap favorable compte zéro ; conversion au cours le plus défavorable de la minute ;
- **stop** : jamais supposé avoir limité une perte ; seule une transaction lue le prouve ;
- **somme sans compensation** : borne = solde au début + transactions du trou déjà passées + débits de la minute
  + pire latent de chaque position tenue pendant la minute, coûts compris. Un latent favorable compte zéro. Un gain
  ou un dépôt postérieur ne profite jamais à une minute antérieure ; un mouvement de capital (natures 3, 4 et 5 du
  texte n° 6) n'entre jamais dans la borne ; une correction favorable compte zéro.

Une position fermée pendant une minute y compte deux fois (son latent et sa sortie) : la borne en est plus basse, jamais
plus haute. C'est le choix prudent, et il s'appelle **borne conservatrice** (``conservative_minutes``) : il n'est jamais
présenté comme une perte financière réelle. La **perte constatée** (``realized_result``) vient des seules transactions
relues, hors capital, chacune une fois. ``lock_basis`` dit si la limite touchée l'est par la perte constatée ou par la
seule borne conservatrice ; le verrou est posé dans les deux cas (V20-r1 : comportement prudent inchangé sans accord).

**Donnée insuffisante : jamais concluante** (liste du § 3). Le résultat ne porte alors aucune borne, pour qu'aucun
appelant ne puisse s'en servir.

**Ce que la preuve ne fait pas.** Elle ne lève aucun blocage (``lifts_blocking`` est toujours faux) : la levée d'un
``EVIDENCE_MISSING`` demande un texte séparé et une décision signée distincte, non accordés (D6). Une borne qui touche
une limite pose le verrou de perte à la date de la minute (``loss_lock_at``) ; l'appelant l'inscrit.

Fonction pure : les lectures du courtier, deux fois chacune, sont fournies par l'appelant.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields, is_dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import IntEnum, StrEnum
from typing import Final

from traderia.core.contracts.enums import DataOrigin, Side
from traderia.core.signing import canonical_json, sha256_hex

H_XM_BAR_SPREAD_PROVEN: Final = False
"""Hypothèse ``H-XM-BAR-SPREAD`` : une barre d'une minute de XM borne l'écart le plus large de la minute.

Non prouvée : tant qu'elle ne l'est pas en démo (réponse à consigner dans ``docs/runbook/xm-facts.md``), une barre
ne borne que l'offre, et une vente jugée sur des barres rend la preuve non concluante.
"""

_MINUTE: Final = timedelta(minutes=1)
_ZERO: Final = Decimal(0)


class DealNature(IntEnum):
    """Nature économique d'une opération (texte n° 6, § 3.3 bis). Le classement est fait avant la preuve."""

    TRADING_RESULT = 1
    COSTS = 2
    CAPITAL = 3
    CREDIT = 4
    BONUS = 5
    CORRECTION = 6
    UNIDENTIFIED = 7


_OUTSIDE_BOUND: Final = frozenset({DealNature.CAPITAL, DealNature.CREDIT, DealNature.BONUS})
"""Mouvements de capital : jamais dans la borne, ni en plus ni en moins."""


class PriceSource(StrEnum):
    TICKS = "TICKS"  # offre et demande à chaque tick du courtier
    BAR = "BAR"  # barre d'une minute : l'offre seulement, tant que H-XM-BAR-SPREAD n'est pas prouvée


class PendingOutcome(StrEnum):
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    STILL_PENDING = "STILL_PENDING"
    UNKNOWN = "UNKNOWN"


class GapReason(StrEnum):
    """Pourquoi la preuve n'est pas concluante. Une seule suffit."""

    INVALID_WINDOW = "INVALID_WINDOW"
    PRICE_MISSING = "PRICE_MISSING"  # minute sans prix, séance ouverte ou inconnue, position tenue
    ASK_NOT_BOUNDED = "ASK_NOT_BOUNDED"  # demande non lue, ou déduite d'une barre
    COST_UNKNOWN = "COST_UNKNOWN"  # commission, swap ou frais inconnu
    CONVERSION_UNKNOWN = "CONVERSION_UNKNOWN"
    SPECIFICATION_UNKNOWN = "SPECIFICATION_UNKNOWN"  # taille de contrat inconnue
    PRICES_READ_ONCE = "PRICES_READ_ONCE"
    PRICES_READS_DIFFER = "PRICES_READS_DIFFER"
    DEALS_READ_ONCE = "DEALS_READ_ONCE"
    DEALS_READS_DIFFER = "DEALS_READS_DIFFER"
    FOREIGN_ORIGIN = "FOREIGN_ORIGIN"
    UNEXPLAINED_BALANCE = "UNEXPLAINED_BALANCE"
    UNCLASSIFIED_OPERATION = "UNCLASSIFIED_OPERATION"  # nature 7 dans le trou
    DEAL_OUTSIDE_GAP = "DEAL_OUTSIDE_GAP"
    PENDING_ORDER_UNKNOWN = "PENDING_ORDER_UNKNOWN"
    FILL_WITHOUT_POSITION = "FILL_WITHOUT_POSITION"
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"  # commande d'issue inconnue


class LossLockBasis(StrEnum):
    """Ce qui atteint la limite touchée. Le verrou est le même dans les deux cas (V20-r1 : comportement inchangé)."""

    REALIZED_LOSS = "REALIZED_LOSS"  # la perte constatée par les transactions relues atteint la limite à elle seule
    CONSERVATIVE_BOUND = "CONSERVATIVE_BOUND"  # seule la borne conservatrice l'atteint : jamais une perte réelle


class GapStatus(StrEnum):
    NOT_CONCLUSIVE = "NOT_CONCLUSIVE"  # le blocage reste
    LIMIT_TOUCHED = "LIMIT_TOUCHED"  # le verrou de perte est posé à la date du trou
    WITHIN_LIMITS = "WITHIN_LIMITS"  # une décision signée distincte pourrait lever le blocage : non codée (D6)


@dataclass(frozen=True, slots=True)
class GapWindow:
    """Le trou : premier et dernier numéro de lecture manquants, instants de début et de fin (UTC)."""

    first_missing_seq: int
    last_missing_seq: int
    started_at: datetime
    ended_at: datetime


@dataclass(frozen=True, slots=True)
class MinutePrice:
    """Prix d'un symbole pendant une minute, lus chez le courtier du compte."""

    symbol: str
    minute: datetime  # début de la minute, UTC
    source: PriceSource
    bid_low: Decimal | None
    ask_high: Decimal | None  # écart le plus large de la minute compris
    data_origin: DataOrigin


@dataclass(frozen=True, slots=True)
class ConversionMinute:
    """Cours le plus défavorable de la minute, de la monnaie du profit du symbole vers celle du compte."""

    symbol: str
    minute: datetime
    highest_rate: Decimal | None


@dataclass(frozen=True, slots=True)
class GapPosition:
    """Position tenue à un moment du trou, reconstruite à partir des transactions lues."""

    ticket: int
    symbol: str
    side: Side
    volume_lots: Decimal
    contract_size: Decimal | None
    open_price: Decimal
    held_from: datetime
    held_until: datetime | None  # instant de la transaction de sortie ; None : encore ouverte à la fin du trou
    exit_commission: Decimal | None  # coût positif ; None : inconnu, jamais zéro
    swap_at_start: Decimal | None
    profit_in_account_currency: bool


@dataclass(frozen=True, slots=True)
class RolloverCharge:
    """Swap d'un passage de jour compris dans le trou, pour une position tenue."""

    position_ticket: int
    at: datetime
    amount: Decimal | None


@dataclass(frozen=True, slots=True)
class GapDeal:
    """Transaction du courtier, montant total dans la monnaie du compte, nature déjà classée."""

    ticket: int
    broker_time: datetime
    amount: Decimal
    nature: DealNature


@dataclass(frozen=True, slots=True)
class PendingOrder:
    """Ordre en attente au début du trou, et ce que l'historique du courtier en dit."""

    order_ticket: int
    outcome: PendingOutcome
    position_ticket: int | None


@dataclass(frozen=True, slots=True)
class GapEvidence:
    """Tout ce que la preuve lit. Transactions et prix sont lus deux fois ; ``None`` : pas de seconde lecture."""

    account_ref: str
    window: GapWindow
    expected_origin: DataOrigin
    balance_start: Decimal
    balance_end: Decimal
    deals_first_read: tuple[GapDeal, ...]
    deals_second_read: tuple[GapDeal, ...] | None
    prices_first_read: tuple[MinutePrice, ...]
    prices_second_read: tuple[MinutePrice, ...] | None
    positions: tuple[GapPosition, ...]
    rollovers: tuple[RolloverCharge, ...]
    conversions: tuple[ConversionMinute, ...]
    closed_minutes: frozenset[tuple[str, datetime]]  # séance fermée, lue chez le courtier ; absente : ouverte
    pending_orders: tuple[PendingOrder, ...]
    unknown_outcomes: int


@dataclass(frozen=True, slots=True)
class LimitFloor:
    """Une limite exprimée en équité plancher : touchée si la pire borne est inférieure ou égale."""

    name: str
    equity_floor: Decimal


@dataclass(frozen=True, slots=True)
class GapProof:
    status: GapStatus
    reasons: tuple[GapReason, ...]
    worst_bound: Decimal | None  # borne conservatrice de l'équité, jamais une perte financière réelle
    worst_minute: datetime | None
    touched_limits: tuple[str, ...]
    loss_lock_at: datetime | None
    proof_sha256: str
    realized_result: Decimal | None = None  # perte ou gain constaté : transactions relues hors capital, une fois
    conservative_minutes: tuple[datetime, ...] = ()  # minutes où une position fermée compte deux fois
    lock_basis: LossLockBasis | None = None  # None : aucune limite touchée

    @property
    def lifts_blocking(self) -> bool:
        """Toujours faux : aucune preuve ne lève un blocage (texte séparé, décision signée distincte, non codés)."""
        return False


@dataclass(frozen=True, slots=True)
class _Facts:
    realized: Decimal | None
    doubled: tuple[datetime, ...]
    basis: LossLockBasis | None


def prove_gap(evidence: GapEvidence, limits: Iterable[LimitFloor]) -> GapProof:
    """Calcule la preuve reconstruite du trou, ou dit pourquoi elle n'est pas concluante."""
    limits = tuple(limits)
    reasons: list[GapReason] = []
    deals = _sorted_deals(evidence.deals_first_read)
    bounds: list[tuple[datetime, Decimal]] = []
    doubled: list[datetime] = []
    if _window_is_valid(evidence.window):
        reasons.extend(_check_reads(evidence))
        reasons.extend(_check_deals(evidence, deals))
        reasons.extend(_check_orders(evidence))
        prices, price_reasons = _index_prices(evidence)
        reasons.extend(price_reasons)
        bounds, bound_reasons, doubled = _minute_bounds(evidence, deals, prices)
        reasons.extend(bound_reasons)
    else:
        reasons.append(GapReason.INVALID_WINDOW)
    unique = tuple(dict.fromkeys(reasons))
    if unique or not bounds:
        return _result(evidence, limits, GapStatus.NOT_CONCLUSIVE, unique or (GapReason.INVALID_WINDOW,), None)
    worst_minute, worst = min(bounds, key=lambda item: (item[1], item[0]))
    touched = tuple(limit.name for limit in limits if worst <= limit.equity_floor)
    status = GapStatus.LIMIT_TOUCHED if touched else GapStatus.WITHIN_LIMITS
    realized = _realized_result(evidence, deals)
    basis = _lock_basis(evidence, limits, touched, realized)
    return _result(
        evidence, limits, status, (), (worst_minute, worst, touched), facts=_Facts(realized, tuple(doubled), basis)
    )


# --- Contrôles de la donnée ------------------------------------------------------------------------------------------


def _window_is_valid(window: GapWindow) -> bool:
    return window.first_missing_seq <= window.last_missing_seq and window.started_at < window.ended_at


def _sorted_deals(deals: Iterable[GapDeal]) -> tuple[GapDeal, ...]:
    return tuple(sorted(deals, key=lambda deal: (deal.broker_time, deal.ticket)))


def _price_key(price: MinutePrice) -> tuple[str, datetime, str]:
    return (price.symbol, price.minute, price.source.value)


def _check_reads(evidence: GapEvidence) -> list[GapReason]:
    reasons: list[GapReason] = []
    if evidence.deals_second_read is None:
        reasons.append(GapReason.DEALS_READ_ONCE)
    elif _sorted_deals(evidence.deals_first_read) != _sorted_deals(evidence.deals_second_read):
        reasons.append(GapReason.DEALS_READS_DIFFER)
    if evidence.prices_second_read is None:
        reasons.append(GapReason.PRICES_READ_ONCE)
    elif sorted(evidence.prices_first_read, key=_price_key) != sorted(evidence.prices_second_read, key=_price_key):
        reasons.append(GapReason.PRICES_READS_DIFFER)
    if any(price.data_origin is not evidence.expected_origin for price in evidence.prices_first_read):
        reasons.append(GapReason.FOREIGN_ORIGIN)
    if evidence.unknown_outcomes != 0:
        reasons.append(GapReason.OUTCOME_UNKNOWN)
    return reasons


def _check_deals(evidence: GapEvidence, deals: tuple[GapDeal, ...]) -> list[GapReason]:
    reasons: list[GapReason] = []
    window = evidence.window
    if any(not window.started_at <= deal.broker_time <= window.ended_at for deal in deals):
        reasons.append(GapReason.DEAL_OUTSIDE_GAP)
    if any(deal.nature is DealNature.UNIDENTIFIED for deal in deals):
        reasons.append(GapReason.UNCLASSIFIED_OPERATION)
    if evidence.balance_start + sum((deal.amount for deal in deals), _ZERO) != evidence.balance_end:
        reasons.append(GapReason.UNEXPLAINED_BALANCE)
    return reasons


def _check_orders(evidence: GapEvidence) -> list[GapReason]:
    reasons: list[GapReason] = []
    tickets = {position.ticket for position in evidence.positions}
    for order in evidence.pending_orders:
        if order.outcome is PendingOutcome.UNKNOWN:
            reasons.append(GapReason.PENDING_ORDER_UNKNOWN)
        elif order.outcome is PendingOutcome.FILLED and order.position_ticket not in tickets:
            reasons.append(GapReason.FILL_WITHOUT_POSITION)
    return reasons


def _index_prices(evidence: GapEvidence) -> tuple[dict[tuple[str, datetime], MinutePrice], list[GapReason]]:
    index: dict[tuple[str, datetime], MinutePrice] = {}
    reasons: list[GapReason] = []
    for price in evidence.prices_first_read:
        key = (price.symbol, price.minute)
        if key in index and index[key] != price:
            reasons.append(GapReason.PRICES_READS_DIFFER)
        index[key] = price
    return index, reasons


# --- Bornes ----------------------------------------------------------------------------------------------------------


def _minutes(window: GapWindow) -> list[datetime]:
    first = window.started_at.replace(second=0, microsecond=0)
    last = window.ended_at.replace(second=0, microsecond=0)
    out: list[datetime] = []
    minute = first
    while minute <= last:
        out.append(minute)
        minute += _MINUTE
    return out


def _held_during(position: GapPosition, minute: datetime) -> bool:
    return position.held_from < minute + _MINUTE and (position.held_until is None or position.held_until >= minute)


def _realized(deal: GapDeal) -> Decimal:
    """Part d'une transaction dans la borne : un mouvement de capital n'y entre pas ; une correction favorable compte
    zéro ; une nature 7 rend déjà la preuve non concluante et ne compte qu'à son débit."""
    if deal.nature in _OUTSIDE_BOUND:
        return _ZERO
    if deal.nature in (DealNature.CORRECTION, DealNature.UNIDENTIFIED):
        return min(_ZERO, deal.amount)
    return deal.amount


def _minute_bounds(
    evidence: GapEvidence, deals: tuple[GapDeal, ...], prices: Mapping[tuple[str, datetime], MinutePrice]
) -> tuple[list[tuple[datetime, Decimal]], list[GapReason], list[datetime]]:
    reasons: list[GapReason] = []
    rates = {(rate.symbol, rate.minute): rate.highest_rate for rate in evidence.conversions}
    previous: dict[int, Decimal] = {}
    bounds: list[tuple[datetime, Decimal]] = []
    doubled: list[datetime] = []
    for minute in _minutes(evidence.window):
        end = minute + _MINUTE
        bound = evidence.balance_start
        for deal in deals:
            if deal.broker_time < minute:
                bound += _realized(deal)
            elif deal.broker_time < end:
                bound += min(_ZERO, _realized(deal))
        for position in evidence.positions:
            if not _held_during(position, minute):
                continue
            worst, why = _position_worst(
                evidence, position, minute, prices=prices, rates=rates, previous=previous.get(position.ticket)
            )
            if why:
                reasons.extend(why)
                continue
            assert worst is not None  # noqa: S101 - aucune raison : la valeur est connue
            previous[position.ticket] = worst
            bound += worst
            if position.held_until is not None and minute <= position.held_until < end and minute not in doubled:
                doubled.append(minute)  # latent et sortie de la même minute : borne conservatrice
        bounds.append((minute, bound))
    return bounds, reasons, doubled


def _realized_result(evidence: GapEvidence, deals: tuple[GapDeal, ...]) -> Decimal:
    """Perte ou gain constaté pendant le trou : les transactions relues, hors mouvements de capital, chacune une fois,
    avec leur signe. Ce n'est pas la borne : aucun latent, aucun double compte."""
    return sum(
        (
            deal.amount
            for deal in deals
            if deal.nature not in _OUTSIDE_BOUND and evidence.window.started_at <= deal.broker_time
        ),
        _ZERO,
    )


def _lock_basis(
    evidence: GapEvidence, limits: tuple[LimitFloor, ...], touched: tuple[str, ...], realized: Decimal
) -> LossLockBasis | None:
    if not touched:
        return None
    floors = [limit.equity_floor for limit in limits if limit.name in touched]
    reached = any(evidence.balance_start + realized <= floor for floor in floors)
    return LossLockBasis.REALIZED_LOSS if reached else LossLockBasis.CONSERVATIVE_BOUND


def _position_worst(
    evidence: GapEvidence,
    position: GapPosition,
    minute: datetime,
    *,
    prices: Mapping[tuple[str, datetime], MinutePrice],
    rates: Mapping[tuple[str, datetime], Decimal | None],
    previous: Decimal | None,
) -> tuple[Decimal | None, list[GapReason]]:
    """Pire latent de la position pendant la minute, coûts compris, jamais positif."""
    reasons = _cost_reasons(evidence, position)
    price = prices.get((position.symbol, minute))
    if price is None:
        if (position.symbol, minute) in evidence.closed_minutes and previous is not None:
            return (previous, reasons) if not reasons else (None, reasons)
        return None, [*reasons, GapReason.PRICE_MISSING]
    move = _price_move(position, price)
    if isinstance(move, GapReason):
        return None, [*reasons, move]
    if not position.profit_in_account_currency:
        rate = rates.get((position.symbol, minute))
        if rate is None:
            return None, [*reasons, GapReason.CONVERSION_UNKNOWN]
        move *= rate
    if reasons:
        return None, reasons
    assert position.exit_commission is not None  # noqa: S101 - vérifié par _cost_reasons
    swap = _swap_until(evidence, position, minute + _MINUTE)
    return min(_ZERO, move) + min(_ZERO, swap) - position.exit_commission, []


def _price_move(position: GapPosition, price: MinutePrice) -> Decimal | GapReason:
    """Résultat de prix dans la monnaie du profit, au point le plus défavorable de la minute ; seule la perte compte."""
    if position.contract_size is None:
        return GapReason.SPECIFICATION_UNKNOWN
    units = position.volume_lots * position.contract_size
    if position.side is Side.BUY:
        if price.bid_low is None:
            return GapReason.PRICE_MISSING
        return min(_ZERO, (price.bid_low - position.open_price) * units)
    if price.ask_high is None or (price.source is PriceSource.BAR and not H_XM_BAR_SPREAD_PROVEN):
        return GapReason.ASK_NOT_BOUNDED
    return min(_ZERO, (position.open_price - price.ask_high) * units)


def _cost_reasons(evidence: GapEvidence, position: GapPosition) -> list[GapReason]:
    unknown = position.exit_commission is None or position.swap_at_start is None
    unknown = unknown or any(
        charge.amount is None for charge in evidence.rollovers if charge.position_ticket == position.ticket
    )
    return [GapReason.COST_UNKNOWN] if unknown else []


def _swap_until(evidence: GapEvidence, position: GapPosition, end: datetime) -> Decimal:
    swap = position.swap_at_start or _ZERO
    for charge in evidence.rollovers:
        if charge.position_ticket == position.ticket and charge.at < end and charge.amount is not None:
            swap += charge.amount
    return swap


# --- Résultat et empreinte -------------------------------------------------------------------------------------------


def _result(
    evidence: GapEvidence,
    limits: tuple[LimitFloor, ...],
    status: GapStatus,
    reasons: tuple[GapReason, ...],
    found: tuple[datetime, Decimal, tuple[str, ...]] | None,
    *,
    facts: _Facts | None = None,
) -> GapProof:
    worst_minute, worst, touched = found if found is not None else (None, None, ())
    facts = facts or _Facts(None, (), None)
    lock_at = worst_minute if status is GapStatus.LIMIT_TOUCHED else None
    body = {
        "evidence": _plain(_canonical_evidence(evidence)),
        "limits": _plain(limits),
        "status": status.value,
        "reasons": [reason.value for reason in reasons],
        "worst_bound": worst,
        "worst_minute": worst_minute,
        "touched_limits": list(touched),
        "realized_result": facts.realized,
        "conservative_minutes": list(facts.doubled),
        "lock_basis": facts.basis.value if facts.basis else None,
    }
    return GapProof(
        status=status,
        reasons=reasons,
        worst_bound=worst,
        worst_minute=worst_minute,
        touched_limits=touched,
        loss_lock_at=lock_at,
        proof_sha256=sha256_hex(canonical_json(body)),
        realized_result=facts.realized,
        conservative_minutes=facts.doubled,
        lock_basis=facts.basis,
    )


def _canonical_evidence(evidence: GapEvidence) -> dict[str, object]:
    """Les lectures, triées : l'ordre de lecture ne change pas l'empreinte."""
    second_deals = evidence.deals_second_read
    second_prices = evidence.prices_second_read
    return {
        "account_ref": evidence.account_ref,
        "window": evidence.window,
        "expected_origin": evidence.expected_origin,
        "balance_start": evidence.balance_start,
        "balance_end": evidence.balance_end,
        "deals_first_read": _sorted_deals(evidence.deals_first_read),
        "deals_second_read": None if second_deals is None else _sorted_deals(second_deals),
        "prices_first_read": tuple(sorted(evidence.prices_first_read, key=_price_key)),
        "prices_second_read": None if second_prices is None else tuple(sorted(second_prices, key=_price_key)),
        "positions": tuple(sorted(evidence.positions, key=lambda position: position.ticket)),
        "rollovers": tuple(sorted(evidence.rollovers, key=lambda charge: (charge.position_ticket, charge.at))),
        "conversions": tuple(sorted(evidence.conversions, key=lambda rate: (rate.symbol, rate.minute))),
        "closed_minutes": tuple(sorted(evidence.closed_minutes)),
        "pending_orders": tuple(sorted(evidence.pending_orders, key=lambda order: order.order_ticket)),
        "unknown_outcomes": evidence.unknown_outcomes,
    }


def _plain(value: object) -> object:
    """Forme simple d'une valeur, que ``canonical_json`` sait écrire."""
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, tuple | list):
        return [_plain(item) for item in value]
    return value
