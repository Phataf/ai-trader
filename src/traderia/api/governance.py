"""Mandats et risques en consultation (arbitrage de la coordination du 2026-12-18), sans migration.

Sources, déjà accordées à ``tia_ui`` par la migration 0012 et lues par ``ReadRepository.chains`` comme pour
``/integrity`` : la vue ``tia.document_registry_redacted`` (flux ``control.mandates`` et ``control.global-budgets``) et
``tia.loss_budget_journal`` (flux ``control.loss-budget``). Fonctions pures : aucune n'écrit, aucune n'invente.

- **Démonstration d'abord** : un flux est recalculé (``verify_chain``) ; tant qu'il n'est pas ``VERIFIED`` et que
  chaque corps n'est pas lisible, aucun document n'est « en vigueur » (``UNPROVEN``). Un corps retenu par la vue
  n'est jamais reconstitué : il est seulement compté.
- **En vigueur**, comme ``traderia.control.registry`` : pour chaque identifiant, la plus haute version dont la prise
  d'effet est passée ; si elle est hors de sa validité, aucune (jamais de repli sur une version antérieure).
- **Réel verrouillé** (ADR 0006) : un mandat réel n'est jamais affiché en vigueur (``REAL_LOCKED``) et ses comptes ne
  sont pas exposés.
- **Signature** : vérifiée par le registre à l'enregistrement ; l'API recalcule la chaîne, qui prouve que rien n'a
  changé depuis. Elle ne lit aucune clé.
- **Consommation** : seulement sur un journal vérifié et lisible ; sinon ``None``, jamais zéro. Les positions et trades
  ne sont pas accordés à l'interface : leur usage n'est jamais lu (``None``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Final, Literal, cast

from pydantic import ValidationError

from traderia.api import read as r
from traderia.api.chains import verify_chain
from traderia.api.schemas import (
    SIMULATED_ACCOUNT_PATTERN,
    Availability,
    ChainState,
    DocumentStatus,
    GlobalBudgetView,
    KillSwitchView,
    LimitUsageView,
    MandateRiskView,
    MandatesResponse,
    MandateView,
    ResponseMeta,
    RiskLimitsView,
    RiskResponse,
    Source,
)
from traderia.core.contracts import GlobalLossBudget, Mandate, MandateLossConsumption, SignedEnvelope, TradingMode
from traderia.core.provenance import EnvironmentKind

MANDATES_STREAM: Final = "control.mandates"
BUDGETS_STREAM: Final = "control.global-budgets"
LOSS_STREAM: Final = "control.loss-budget"
REGISTRY_SOURCE: Final = "tia.document_registry_redacted"
LOSS_SOURCE: Final = "tia.loss_budget_journal"
DEMO_ACCOUNT_PREFIX: Final = "xm-demo-"


@dataclass(frozen=True, slots=True)
class Entry[D: Mandate | GlobalLossBudget]:
    """Un enregistrement lisible du registre."""

    document: D
    doc_id: str
    version: int
    key_id: str
    signed_at: datetime
    received_at: datetime
    effective_at: datetime
    envelope_sha256: str


@dataclass(frozen=True, slots=True)
class Registry[D: Mandate | GlobalLossBudget]:
    """Lecture d'un flux du registre : entrées lisibles, retenues et illisibles, état de la chaîne."""

    availability: Availability
    chain_state: ChainState | None
    records: int | None
    entries: tuple[Entry[D], ...]
    withheld: int
    unreadable: int

    @property
    def demonstrated(self) -> bool:
        return self.chain_state is ChainState.VERIFIED and self.withheld == 0 and self.unreadable == 0


def _find(streams: Sequence[r.ChainStream], table: r.ChainTable, stream: str) -> r.ChainStream | None:
    return next((s for s in streams if s.table == table and s.stream == stream), None)


def _entry[D: Mandate | GlobalLossBudget](body: object, model: type[D]) -> Entry[D] | None:
    if not isinstance(body, dict) or body.get("doc_type") != model.__name__:
        return None
    try:
        envelope = SignedEnvelope.model_validate(body["envelope"])
        document = cast("D", model.model_validate(envelope.payload))
        return Entry(
            document=document,
            doc_id=str(body["doc_id"]),
            version=int(body["version"]),
            key_id=envelope.key_id,
            signed_at=envelope.signed_at,
            received_at=datetime.fromisoformat(str(body["received_at"])),
            effective_at=datetime.fromisoformat(str(body["effective_at"])),
            envelope_sha256=str(body["envelope_sha256"]),
        )
    except (KeyError, TypeError, ValueError, ValidationError):
        return None


def read_registry[D: Mandate | GlobalLossBudget](
    chains: r.ChainStream | None, read: Availability, model: type[D]
) -> Registry[D]:
    """Entrées d'un flux du registre ; ``read`` : état de la lecture des journaux."""
    if read is not Availability.AVAILABLE:
        return Registry(read, None, None, (), 0, 0)
    if chains is None or chains.count == 0:
        return Registry(Availability.NOT_DEPLOYED, None, None, (), 0, 0)
    if chains.rows is None:
        return Registry(Availability.UNKNOWN, ChainState.TOO_LONG, chains.count, (), 0, 0)
    state = verify_chain(chains.rows, chains.count)
    entries: list[Entry[D]] = []
    withheld = unreadable = 0
    for row in chains.rows:
        if row.body_json is None:
            withheld += 1
            continue
        try:
            body = json.loads(row.body_json)
        except ValueError:
            unreadable += 1
            continue
        entry = _entry(body, model)
        if entry is None:
            unreadable += 1
        else:
            entries.append(entry)
    registry = Registry(Availability.AVAILABLE, state, chains.count, tuple(entries), withheld, unreadable)
    if not registry.demonstrated:
        return Registry(Availability.UNKNOWN, state, chains.count, tuple(entries), withheld, unreadable)
    return registry


def _validity(document: Mandate | GlobalLossBudget, now: datetime) -> DocumentStatus:
    if now < document.valid_from:
        return DocumentStatus.NOT_STARTED
    end = getattr(document, "valid_until", None)
    if isinstance(end, datetime) and now >= end:
        return DocumentStatus.EXPIRED
    return DocumentStatus.IN_FORCE


def statuses[D: Mandate | GlobalLossBudget](
    registry: Registry[D], now: datetime
) -> list[tuple[Entry[D], DocumentStatus]]:
    """Versions à montrer pour chaque identifiant : celle qui fait foi (en vigueur, expirée ou pas encore valide), puis
    les versions plus récentes en attente de leur prise d'effet."""
    out: list[tuple[Entry[D], DocumentStatus]] = []
    for doc_id in sorted({e.doc_id for e in registry.entries}):
        mine = sorted((e for e in registry.entries if e.doc_id == doc_id), key=lambda e: e.version)
        effective = [e for e in mine if e.effective_at <= now]
        top = max(effective, key=lambda e: e.version) if effective else None
        if top is not None:
            out.append((top, _validity(top.document, now)))
        out.extend(
            (e, DocumentStatus.PENDING)
            for e in mine
            if e.effective_at > now and (top is None or e.version > top.version)
        )
    if registry.demonstrated:
        return out
    return [(e, DocumentStatus.UNPROVEN if s is DocumentStatus.IN_FORCE else s) for e, s in out]


def _text(value: Decimal | int) -> str:
    return format(value, "f") if isinstance(value, Decimal) else str(value)


@dataclass(frozen=True, slots=True)
class _Accounts:
    """Comptes montrés d'un mandat. Aucun compte d'un mandat réel n'est montré."""

    demo: tuple[str, ...]
    simulated: tuple[str, ...]
    withheld: int  # compté sur une base de simulation seulement : ailleurs, rien ne change


def _accounts(mandate: Mandate, environment: EnvironmentKind | None) -> _Accounts:
    refs = mandate.account_refs if mandate.mode is TradingMode.DEMO else ()
    demo = tuple(ref for ref in refs if ref.startswith(DEMO_ACCOUNT_PREFIX))
    if environment is not EnvironmentKind.SIMULATION:
        return _Accounts(demo, (), 0)
    simulated = tuple(ref for ref in refs if re.fullmatch(SIMULATED_ACCOUNT_PATTERN, ref))
    return _Accounts(demo, simulated, len(mandate.account_refs) - len(demo) - len(simulated))


def _mandate_view(entry: Entry[Mandate], status: DocumentStatus, environment: EnvironmentKind | None) -> MandateView:
    m = entry.document
    accounts = _accounts(m, environment)
    if m.mode is TradingMode.REAL and status is DocumentStatus.IN_FORCE:
        status = DocumentStatus.REAL_LOCKED
    limits = m.limits
    return MandateView(
        mandate_id=m.mandate_id,
        version=m.version,
        mode="REAL" if m.mode is TradingMode.REAL else "DEMO",
        status=status,
        account_refs=accounts.demo,
        simulated_account_refs=accounts.simulated,
        withheld_account_refs=accounts.withheld,
        valid_from=m.valid_from,
        valid_until=m.valid_until,
        issued_at=m.issued_at,
        signed_at=entry.signed_at,
        received_at=entry.received_at,
        effective_at=entry.effective_at,
        key_id=entry.key_id,
        envelope_sha256=entry.envelope_sha256,
        limits=RiskLimitsView(
            risk_per_trade=_text(limits.risk_per_trade),
            max_open_risk_multiple=_text(limits.max_open_risk_multiple),
            max_positions=limits.max_positions,
            max_trades_per_day=limits.max_trades_per_day,
            pause_after_consecutive_losses=limits.pause_after_consecutive_losses,
            pause_minutes=limits.pause_minutes,
            capital_floor=_text(limits.capital_floor),
            max_margin_fraction=_text(limits.max_margin_fraction),
            max_spread_multiple=_text(limits.max_spread_multiple),
        ),
        capital_reference=_text(m.cycle.capital_reference),
        loss_budget_total_usd=None if m.loss_budget.total_usd is None else _text(m.loss_budget.total_usd),
        loss_budget_per_cycle_usd=None if m.loss_budget.per_cycle_usd is None else _text(m.loss_budget.per_cycle_usd),
        allowed_asset_classes=tuple(str(a) for a in m.allowed_asset_classes),
        allowed_approaches=tuple(str(a) for a in m.allowed_approaches),
        allowed_horizons=tuple(str(h) for h in m.holding.allowed_horizons),
        allowed_strategies=m.allowed_strategies,
        allowed_symbols=m.allowed_symbols,
    )


def mandates_response(
    meta: ResponseMeta, streams: Sequence[r.ChainStream], read: Availability, now: datetime
) -> MandatesResponse:
    registry = read_registry(_find(streams, "document_registry", MANDATES_STREAM), read, Mandate)
    return MandatesResponse(
        meta=meta,
        availability=registry.availability,
        chain_state=registry.chain_state,
        records=registry.records,
        withheld_records=registry.withheld,
        unreadable_records=registry.unreadable,
        mandates=tuple(_mandate_view(e, s, meta.environment) for e, s in statuses(registry, now)),
        drafts_availability=Availability.NOT_DEPLOYED,  # aucune source opérationnelle des brouillons
        source=Source(name=REGISTRY_SOURCE),
    )


# --- risques ----------------------------------------------------------------------------------------------------------

_NOT_READ: Final = Availability.NOT_DEPLOYED  # positions et trades : aucune source accordée à l'interface

Unit = Literal["FRACTION", "MULTIPLE", "COUNT", "USD"]


def _usage(mandate: Mandate) -> tuple[LimitUsageView, ...]:
    limits = mandate.limits
    rows: list[tuple[str, Decimal | int, Unit]] = [
        ("risk_per_trade", limits.risk_per_trade, "FRACTION"),
        ("max_open_risk_multiple", limits.max_open_risk_multiple, "MULTIPLE"),
        ("max_positions", limits.max_positions, "COUNT"),
        ("max_trades_per_day", limits.max_trades_per_day, "COUNT"),
        ("max_margin_fraction", limits.max_margin_fraction, "FRACTION"),
        ("capital_floor", limits.capital_floor, "USD"),
    ]
    if mandate.loss_budget.total_usd is not None:
        rows.append(("loss_budget_total_usd", mandate.loss_budget.total_usd, "USD"))
    return tuple(
        LimitUsageView.model_validate(
            {"limit": name, "max": _text(value), "unit": unit, "used": None, "used_availability": _NOT_READ}
        )
        for name, value, unit in rows
    )


def _mandates_risk(
    registry: Registry[Mandate], now: datetime, environment: EnvironmentKind | None
) -> tuple[MandateRiskView, ...]:
    """Limites applicables : mandats de démo en vigueur sur un registre démontré, rien d'autre."""
    views: list[MandateRiskView] = []
    for e, s in statuses(registry, now):
        if s is not DocumentStatus.IN_FORCE or e.document.mode is not TradingMode.DEMO:
            continue
        accounts = _accounts(e.document, environment)
        views.append(
            MandateRiskView(
                mandate_id=e.document.mandate_id,
                version=e.document.version,
                account_refs=accounts.demo,
                simulated_account_refs=accounts.simulated,
                withheld_account_refs=accounts.withheld,
                limits=_usage(e.document),
            )
        )
    return tuple(views)


def _journal(stream: r.ChainStream | None, read: Availability) -> tuple[Availability, list[dict[str, object]] | None]:
    """Corps du journal de consommation, seulement s'il est vérifié et entièrement lisible."""
    if read is not Availability.AVAILABLE:
        return read, None
    if stream is None or stream.count == 0:
        return Availability.NOT_DEPLOYED, None
    if stream.rows is None or verify_chain(stream.rows, stream.count) is not ChainState.VERIFIED:
        return Availability.UNKNOWN, None
    bodies: list[dict[str, object]] = []
    for row in stream.rows:
        try:
            body = json.loads(row.body_json or "")
        except ValueError:
            return Availability.UNKNOWN, None
        if not isinstance(body, dict):
            return Availability.UNKNOWN, None
        bodies.append(body)
    return Availability.AVAILABLE, bodies


def _consumption(
    bodies: Sequence[dict[str, object]], budget: GlobalLossBudget
) -> tuple[Decimal, Decimal, datetime | None] | None:
    """Comme ``traderia.control.global_budget`` : dernière consommation de chaque (mandat, compte), verrou levé
    seulement par une version ultérieure du budget au-dessus de la consommation. ``None`` : un enregistrement
    illisible."""
    latest: dict[tuple[str, str], MandateLossConsumption] = {}
    latch: tuple[datetime, int] | None = None
    try:
        for body in bodies:
            if body.get("budget_id") != budget.budget_id:
                continue
            if body.get("kind") == "consumption":
                item = MandateLossConsumption.model_validate(body["consumption"])
                latest[(item.mandate_id, item.account_ref)] = item
            elif body.get("kind") == "latch":
                latch = (datetime.fromisoformat(str(body["at"])), int(str(body["budget_version"])))
    except (KeyError, TypeError, ValueError, ValidationError):
        return None
    consumed = sum((c.loss_budget_consumed for c in latest.values()), Decimal(0))
    open_risk = sum((c.open_risk for c in latest.values()), Decimal(0))
    exhausted = None
    if latch is not None and not (budget.version > latch[1] and budget.total_usd > consumed):
        exhausted = latch[0]
    return consumed, open_risk, exhausted


def _global_budget(streams: Sequence[r.ChainStream], read: Availability, now: datetime) -> GlobalBudgetView:
    source, consumption_source = Source(name=REGISTRY_SOURCE), Source(name=LOSS_SOURCE)
    registry = read_registry(_find(streams, "document_registry", BUDGETS_STREAM), read, GlobalLossBudget)
    shown = statuses(registry, now)
    # Le budget qui fait foi : celui dont la prise d'effet est passée, sinon le plus récent en attente.
    current = next(((e, s) for e, s in shown if s is not DocumentStatus.PENDING), shown[-1] if shown else None)
    if current is None:
        availability = (
            registry.availability
            if registry.availability is not Availability.AVAILABLE
            else (Availability.NOT_DEPLOYED)
        )
        return GlobalBudgetView(
            availability=availability,
            consumed_availability=availability,
            source=source,
            consumption_source=consumption_source,
        )
    entry, status = current
    budget = entry.document
    journal_state, bodies = _journal(_find(streams, "loss_budget_journal", LOSS_STREAM), read)
    consumed = open_risk = exhausted = None
    consumed_availability = journal_state
    if bodies is not None and registry.demonstrated:
        result = _consumption(bodies, budget)
        if result is None:
            consumed_availability = Availability.UNKNOWN
        else:
            consumed, open_risk, exhausted = result
    elif bodies is not None:
        consumed_availability = Availability.UNKNOWN  # budget non démontré : sa consommation non plus
    return GlobalBudgetView(
        availability=registry.availability,
        budget_id=budget.budget_id,
        version=budget.version,
        status=status,
        total_usd=_text(budget.total_usd),
        valid_from=budget.valid_from,
        effective_at=entry.effective_at,
        consumed_usd=None if consumed is None else _text(consumed),
        open_risk_usd=None if open_risk is None else _text(open_risk),
        consumed_availability=consumed_availability,
        exhausted_at=exhausted,
        source=source,
        consumption_source=consumption_source,
    )


def risk_response(
    meta: ResponseMeta,
    streams: Sequence[r.ChainStream],
    read: Availability,
    kill_switch: KillSwitchView,
    now: datetime,
) -> RiskResponse:
    registry = read_registry(_find(streams, "document_registry", MANDATES_STREAM), read, Mandate)
    return RiskResponse(
        meta=meta,
        mandates_availability=registry.availability,
        mandates=_mandates_risk(registry, now, meta.environment),
        kill_switch=kill_switch,
        global_budget=_global_budget(streams, read, now),
        incidents_availability=Availability.NOT_DEPLOYED,  # aucune table d'incidents accordée à l'interface
    )


__all__ = [
    "BUDGETS_STREAM",
    "LOSS_STREAM",
    "MANDATES_STREAM",
    "mandates_response",
    "read_registry",
    "risk_response",
    "statuses",
]
