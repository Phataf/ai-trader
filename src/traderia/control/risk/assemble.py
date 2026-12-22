"""Assemble le ``RiskContext`` d'une intention (jalon 1.7). Fonction pure : ne lit rien, n'envoie rien.

L'appelant fournit ce qu'il a lu. Une pièce absente, périmée, d'un autre compte, d'un autre symbole ou d'une autre
stratégie devient ``None`` : la règle qui en dépend refuse. Aucune règle ni limite n'est jugée ici.

Deux champs du contexte ne savent pas dire « inconnu » : le nombre de positions (un entier) et le coût par lot (zéro par
défaut). S'ils sont inconnus, aucun contexte n'est construit et ``RiskInputUnavailableError`` est levée, comme le fait
le moteur sans registre.

Le nombre de positions compte ensemble les positions du compte et ses ordres en attente. Un ordre dont la position
existe déjà compte une fois, reconnu par son ticket ou par le commentaire du système.

Une entrée signée sans issue bloque toute autre entrée du compte : son risque et sa marge ne se lisent nulle part. Elle
bloque encore quand sa position apparaît, jusqu'à ce que son issue soit enregistrée. Les sorties ne passent pas ici.

**Deux listes, deux dates.** Les ordres en attente se lisent **avant** les positions, dans la même passe : dans
l'autre sens, un ordre exécuté entre les deux lectures manquerait partout. ``listed_at`` est le début de cette passe.
Les entrées sans issue se lisent **après**, mais décrivent ce début (``as_of``) ou un instant plus ancien : une entrée
aboutie pendant la passe reste comptée sans issue, puisque sa position a pu ne pas être vue.

Le certificat reste non vérifié : rien ne le vérifie encore, donc le risque offensif est refusé (ADR 0009).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import NoReturn
from uuid import UUID

from traderia.control.readings import AssemblyLimits, account_refusal, check_bounds, spec_refusal, tick_refusal
from traderia.control.risk.engine import DEFAULT_SETTINGS, RiskContext, RiskInputCode, RiskInputUnavailableError
from traderia.control.risk.rules import RiskSettings
from traderia.control.simulation import SimulationStatus
from traderia.core.contracts import (
    AccountSnapshot,
    CalendarEvent,
    DataOrigin,
    KillSwitchState,
    Mandate,
    MandateLedgerState,
    ServerClockSample,
    Side,
    StrategyHorizon,
    SymbolSpec,
    Tick,
    TradeIntent,
)
from traderia.core.ids import COMMENT_PREFIX
from traderia.core.provenance import EnvironmentKind
from traderia.core.status_journal import VerifiedStatus
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class RiskAssemblyLimits(AssemblyLimits):
    ledger_max_age_seconds: int
    margin_max_age_seconds: int
    server_clock_max_age_seconds: int
    measures_max_age_seconds: int

    def __post_init__(self) -> None:
        AssemblyLimits.__post_init__(self)
        check_bounds(
            self,
            (
                ("ledger_max_age_seconds", 1, 60),
                ("margin_max_age_seconds", 1, 300),
                ("server_clock_max_age_seconds", 1, 86_400),
                ("measures_max_age_seconds", 1, 604_800),
            ),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class MandateReading:
    mandate: Mandate
    sha256: str  # empreinte de l'enveloppe signée, lue en même temps que le mandat


@dataclass(frozen=True, slots=True, kw_only=True)
class LedgerReading:
    state: MandateLedgerState
    last_loss_at: datetime | None  # du même registre


@dataclass(frozen=True, slots=True, kw_only=True)
class KillSwitchReading:
    account_ref: str
    state: KillSwitchState | None  # None : l'arrêt d'urgence ne sait pas répondre
    read_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class IntegrityReading:
    allows_new_risk: bool
    checked_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyReading:
    strategy_id: str
    version: str
    status: VerifiedStatus | SimulationStatus | None
    registered_horizon: StrategyHorizon | None


@dataclass(frozen=True, slots=True, kw_only=True)
class CalendarReading:
    captured_at: datetime
    events: tuple[CalendarEvent, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class PendingOrder:
    ticket: int
    comment: str


@dataclass(frozen=True, slots=True, kw_only=True)
class UnsettledEntries:
    """Commandes d'entrée signées sans issue à ``as_of``, ou signées depuis."""

    command_ids: tuple[UUID, ...]
    as_of: datetime
    read_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class ExitsDue:
    """Positions du compte dont une sortie décidée n'était pas finie à ``as_of``, ou s'est finie depuis (173-Q3).
    Vide seulement si le suivi des sorties a été lu ; une lecture impossible est ``None`` chez l'appelant."""

    position_tickets: tuple[int, ...]
    as_of: datetime
    read_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class ExposureReading:
    account: AccountSnapshot
    pending_orders: tuple[PendingOrder, ...]  # tous ceux du compte
    listed_at: datetime  # début de la passe : ordres en attente, puis positions
    unsettled: UnsettledEntries
    exits_due: ExitsDue


@dataclass(frozen=True, slots=True, kw_only=True)
class SymbolMeasures:
    """Coût par lot et spread de référence du symbole. Un coût nul se déclare, il ne se suppose pas."""

    account_ref: str
    symbol: str
    data_origin: DataOrigin
    measured_at: datetime  # la plus ancienne des deux mesures
    cost_per_lot: Decimal | None
    spread_reference_points: Decimal | None


@dataclass(frozen=True, slots=True, kw_only=True)
class MarginReading:
    account_ref: str
    symbol: str
    side: Side
    per_lot: Decimal
    measured_at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class RiskReadings:
    """Ce que l'appelant a lu ; ``None`` : lecture absente ou en échec, jamais « vide »."""

    mandate: MandateReading | None
    ledger: LedgerReading | None
    spec: SymbolSpec | None
    tick: Tick | None
    kill_switch: KillSwitchReading | None
    integrity: IntegrityReading | None
    strategy: StrategyReading | None
    calendar: CalendarReading | None
    exposure: ExposureReading | None
    measures: SymbolMeasures | None
    margin: MarginReading | None
    server_clock: ServerClockSample | None


def risk_context(
    intent: TradeIntent,
    readings: RiskReadings,
    *,
    now: datetime,
    environment: EnvironmentKind,
    limits: RiskAssemblyLimits,
    settings: RiskSettings = DEFAULT_SETTINGS,
) -> RiskContext:
    """``RiskInputUnavailableError`` : nombre de positions ou coût inconnu, ou entrée encore sans issue."""
    r = readings
    open_positions = _open_positions(intent, r.exposure, now, limits)
    cost, spread = _measures(intent, r.measures, now, limits)
    refusals = {
        "spec": spec_refusal(intent, r.spec, now, limits),
        "tick": tick_refusal(intent, r.tick),
        "ledger": _ledger_refusal(r.ledger, now, limits),
        "kill_switch": _kill_switch_refusal(intent, r.kill_switch, now, limits),
        "strategy": _strategy_refusal(intent, r.strategy),
        "margin": _margin_refusal(intent, r.margin, now, limits),
        "server_clock": _server_clock_refusal(intent, r.server_clock, now, limits),
        "mandate": "MISSING" if r.mandate is None else None,
        "integrity": "MISSING" if r.integrity is None else None,
        "calendar": "MISSING" if r.calendar is None else None,
        "spread_reference": "MISSING" if spread is None else None,
    }
    for piece, code in refusals.items():
        if code is not None:
            _log.warning(
                "risk_piece_dropped",
                piece=piece,
                code=code,
                intent_id=str(intent.intent_id),
                account_ref=intent.account_ref,
            )
    ledger = r.ledger if refusals["ledger"] is None else None
    strategy = r.strategy if refusals["strategy"] is None else None
    return RiskContext(
        now=now,
        mandate=r.mandate.mandate if r.mandate else None,
        mandate_sha256=r.mandate.sha256 if r.mandate else None,
        ledger=ledger.state if ledger else None,
        last_loss_at=ledger.last_loss_at if ledger else None,
        spec=r.spec if refusals["spec"] is None else None,
        tick=r.tick if refusals["tick"] is None else None,
        environment=environment,
        kill_switch=r.kill_switch.state if r.kill_switch and refusals["kill_switch"] is None else None,
        integrity_allows_new_risk=r.integrity.allows_new_risk if r.integrity else None,
        integrity_checked_at=r.integrity.checked_at if r.integrity else None,
        strategy_status=strategy.status if strategy else None,
        registered_horizon=strategy.registered_horizon if strategy else None,
        spread_reference_points=spread,
        calendar_captured_at=r.calendar.captured_at if r.calendar else None,
        calendar_events=r.calendar.events if r.calendar else (),
        open_positions=open_positions,
        margin_per_lot=r.margin.per_lot if r.margin and refusals["margin"] is None else None,
        server_offset_seconds=(
            r.server_clock.offset_seconds if r.server_clock and refusals["server_clock"] is None else None
        ),
        cost_per_lot=cost,
        settings=settings,
    )


def _refuse(intent: TradeIntent, code: RiskInputCode, message: str) -> NoReturn:
    _log.warning(
        "risk_context_refused", code=code.value, intent_id=str(intent.intent_id), account_ref=intent.account_ref
    )
    raise RiskInputUnavailableError(code, message)


def _open_positions(
    intent: TradeIntent, exposure: ExposureReading | None, now: datetime, limits: RiskAssemblyLimits
) -> int:
    refusal = account_refusal(intent, intent.account_ref, exposure.account if exposure else None, now, limits)
    if exposure is None or refusal is not None:
        _refuse(intent, RiskInputCode(f"POSITIONS_{refusal}"), "positions ouvertes inconnues")
    if exposure.listed_at > exposure.account.captured_at:
        _refuse(intent, RiskInputCode.LISTS_AFTER_POSITIONS, "ordres lus après les positions")
    if not limits.recent(exposure.listed_at, now, limits.account_max_age_seconds):
        _refuse(intent, RiskInputCode.LISTS_STALE, "liste des ordres périmée")
    unsettled = exposure.unsettled
    if unsettled.as_of > exposure.listed_at:
        _refuse(intent, RiskInputCode.UNSETTLED_AFTER_START, "entrées sans issue décrites après le début de la passe")
    if unsettled.read_at < unsettled.as_of:
        _refuse(intent, RiskInputCode.UNSETTLED_READ_EARLY, "entrées sans issue lues avant l'instant décrit")
    if not limits.recent(unsettled.read_at, now, limits.account_max_age_seconds):
        _refuse(intent, RiskInputCode.UNSETTLED_STALE, "entrées sans issue lues il y a trop longtemps")
    if unsettled.command_ids:
        _refuse(intent, RiskInputCode.ENTRY_UNSETTLED, "entrée signée sans issue connue")
    _exits_due(intent, exposure, now, limits)
    positions = exposure.account.positions
    tickets = {p.position_ticket for p in positions}
    tags = {p.comment for p in positions if p.comment.startswith(COMMENT_PREFIX)}
    pending = [o for o in exposure.pending_orders if o.ticket not in tickets and o.comment not in tags]
    return len(positions) + len(pending)


def _exits_due(intent: TradeIntent, exposure: ExposureReading, now: datetime, limits: RiskAssemblyLimits) -> None:
    """173-Q3, décision du propriétaire du 2026-12-18 à 11:40 : « Aucune nouvelle entrée sur un compte lorsqu'une
    sortie reste due. » Même règle d'horloges que les entrées sans issue ; une seule sortie due suffit."""
    due = exposure.exits_due
    if due.as_of > exposure.listed_at:
        _refuse(intent, RiskInputCode.EXITS_DUE_AFTER_START, "sorties dues décrites après le début de la passe")
    if due.read_at < due.as_of:
        _refuse(intent, RiskInputCode.EXITS_DUE_READ_EARLY, "sorties dues lues avant l'instant décrit")
    if not limits.recent(due.read_at, now, limits.account_max_age_seconds):
        _refuse(intent, RiskInputCode.EXITS_DUE_STALE, "sorties dues lues il y a trop longtemps")
    if due.position_tickets:
        _refuse(intent, RiskInputCode.EXIT_DUE, "une sortie reste due sur le compte")


def _measures(
    intent: TradeIntent, measures: SymbolMeasures | None, now: datetime, limits: RiskAssemblyLimits
) -> tuple[Decimal, Decimal | None]:
    wanted = (intent.account_ref, intent.symbol, intent.data_origin)
    if measures is None or (measures.account_ref, measures.symbol, measures.data_origin) != wanted:
        _refuse(intent, RiskInputCode.COST_UNKNOWN, "coût par lot absent ou d'un autre symbole")
    if not limits.recent(measures.measured_at, now, limits.measures_max_age_seconds):
        _refuse(intent, RiskInputCode.MEASURES_STALE, "coût et spread de référence périmés")
    if measures.cost_per_lot is None or measures.cost_per_lot < 0:
        _refuse(intent, RiskInputCode.COST_UNKNOWN, "coût par lot inconnu")
    return measures.cost_per_lot, measures.spread_reference_points


def _ledger_refusal(ledger: LedgerReading | None, now: datetime, limits: RiskAssemblyLimits) -> str | None:
    """Un registre d'un autre compte ou mandat reste en place : la règle de cohérence le refuse et l'enregistre."""
    if ledger is None:
        return "MISSING"
    return None if limits.recent(ledger.state.as_of, now, limits.ledger_max_age_seconds) else "STALE"


def _kill_switch_refusal(
    intent: TradeIntent, reading: KillSwitchReading | None, now: datetime, limits: RiskAssemblyLimits
) -> str | None:
    if reading is None or reading.state is None:
        return "MISSING"
    if reading.account_ref != intent.account_ref:
        return "FOREIGN"
    return None if limits.recent(reading.read_at, now, limits.account_max_age_seconds) else "STALE"


def _strategy_refusal(intent: TradeIntent, reading: StrategyReading | None) -> str | None:
    if reading is None:
        return "MISSING"
    source = intent.source
    same = (reading.strategy_id, reading.version) == (source.strategy_id, source.strategy_version)
    return None if same else "FOREIGN"


def _margin_refusal(
    intent: TradeIntent, margin: MarginReading | None, now: datetime, limits: RiskAssemblyLimits
) -> str | None:
    if margin is None:
        return "MISSING"
    if (margin.account_ref, margin.symbol, margin.side) != (intent.account_ref, intent.symbol, intent.side):
        return "FOREIGN"
    return None if limits.recent(margin.measured_at, now, limits.margin_max_age_seconds) else "STALE"


def _server_clock_refusal(
    intent: TradeIntent, sample: ServerClockSample | None, now: datetime, limits: RiskAssemblyLimits
) -> str | None:
    if sample is None:
        return "MISSING"
    if sample.account_ref != intent.account_ref:
        return "FOREIGN"
    return None if limits.recent(sample.measured_at_utc, now, limits.server_clock_max_age_seconds) else "STALE"
