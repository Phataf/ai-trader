"""Faits élémentaires tirés des entrées, sans modèle d'IA (jalon 3.3, étapes B à D).

Règles communes :
- rien de postérieur à ``instant`` n'est lu, même si un port le rend par erreur ;
- une absence, une péremption ou un désaccord devient un fait motivé, jamais une omission ;
- la fiabilité d'une source reste vide tant qu'elle n'est pas mesurée (``reliability.py``) ;
- aucun texte externe n'entre dans un fait : seulement des empreintes, des nombres et des codes.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from statistics import median
from typing import Any, Final
from uuid import UUID

from traderia.core.contracts.enums import DataOrigin
from traderia.core.contracts.financial import (
    EconomicEvent,
    FundamentalFact,
    MacroObservation,
    PositioningReport,
    SentimentReading,
)
from traderia.core.contracts.intelligence import FactSubject, IntelligenceFact
from traderia.core.contracts.lab import weakest_origin
from traderia.core.contracts.market import Bar
from traderia.core.contracts.sources import SourceItem
from traderia.core.ports import TIMEFRAME_SECONDS

from .identity import decimal_text, make_conflict, make_fact
from .observations import (
    MACRO_MAX_AGE_CALENDAR_DAYS,
    DatedRecord,
    assess_series,
    compare_period,
    default_max_age,
    latest_known,
    reference_instant,
)
from .ports import BarRequest, CalendarRead, SeriesRequest

ABSENCE_VALIDITY: Final = timedelta(minutes=15)
"""Une absence ou une péremption constatée à ``instant`` se revérifie vite : elle ne vaut pas pour la suite."""
WITHHELD: Final = "contenu retenu, droits non établis : la valeur la plus récente ou une révision peut manquer"
"""Motif d'un fait refusé faute de droits ; la sélection le reconnaît et en fait un motif d'abstention distinct."""
ATR_BARS: Final = 14
SPREAD_BARS: Final = 60
_PRECISION: Final = Decimal("0.0000000001")
_MARKET: Final = FactSubject(scope="MARKET")


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _subject(currency: str | None) -> FactSubject:
    return _MARKET if currency is None else FactSubject(scope="CURRENCY", currency=currency)


def absence(
    kind: str, subject: FactSubject, name: str, instant: datetime, *, reason: str, origin: DataOrigin
) -> IntelligenceFact:
    return make_fact(
        kind=kind,
        subject=subject,
        name=name,
        status="MISSING",
        observed_at=instant,
        available_at=instant,
        valid_until=instant + ABSENCE_VALIDITY,
        data_origin=origin,
        untrusted=kind == "NEWS",  # exigé par le contrat pour toute actualité, même absente
        reason=reason,
    )


# --- séries : macroéconomie, positionnement, fondamentaux, sentiment -------------------------------------------------


def _kind(record: DatedRecord) -> str:
    match record:
        case MacroObservation():
            return "MACRO"
        case FundamentalFact():
            return "FUNDAMENTAL"
        case PositioningReport() | SentimentReading():
            return "SENTIMENT"


def _value(record: DatedRecord) -> dict[str, Any]:
    match record:
        case MacroObservation():
            number = None if record.value is None else decimal_text(record.value)
            return {"value": number, "unit": _digest(record.unit) if record.unit else "", "period": str(record.period)}
        case FundamentalFact():
            start = None if record.period_start is None else str(record.period_start)
            return {
                "value": decimal_text(record.value),
                "unit": record.unit,
                "period_start": start,
                "period_end": str(record.period_end),
            }
        case PositioningReport():
            return {
                "open_interest": record.open_interest,
                "noncommercial_net": record.noncommercial_long - record.noncommercial_short,
                "commercial_net": record.commercial_long - record.commercial_short,
                "as_of": str(record.as_of),
            }
        case SentimentReading():
            return {"long_fraction": decimal_text(record.long_fraction)}


def _ref(record: DatedRecord) -> str:
    proof = record.provenance
    return f"{proof.source_id}:{proof.source_item_id}:r{proof.revision}"


def _observed_fields(
    request: SeriesRequest, records: Sequence[DatedRecord], instant: datetime, max_age: timedelta
) -> dict[str, Any]:
    newest = max(records, key=reference_instant)
    refs = sorted(_ref(r) for r in records)
    if request.equivalence is not None:
        refs.append(f"equivalence:{request.equivalence.name[:60]}:v{request.equivalence.version}")
    available = max(r.provenance.available_at for r in records)
    return {
        "kind": _kind(newest),
        "subject": _subject(request.currency),
        "name": request.name,
        "status": "OBSERVED",
        "value": _value(newest),
        "observed_at": reference_instant(newest),
        "available_at": available,
        # au moins jusqu'à l'instant de lecture : un fait périmé reste visible, avec son statut
        "valid_until": max(reference_instant(newest) + max_age, instant + ABSENCE_VALIDITY),
        "data_origin": weakest_origin(r.provenance.data_origin for r in records),
        "untrusted": True,
        "source_refs": tuple(refs),
    }


def series_facts(
    request: SeriesRequest, records: Iterable[DatedRecord], instant: datetime, origin: DataOrigin
) -> tuple[IntelligenceFact, ...]:
    """Dernière observation connue d'une grandeur : un fait, ou un fait par valeur en désaccord."""
    known = [r for r in records if r.provenance.available_at <= instant]
    if not known:
        return (_series_absence(request, instant, "aucune observation disponible", origin),)
    if request.equivalence is not None:
        return _equivalent_facts(request, known, instant, origin)
    latest = latest_known(known, instant)
    newest = max([*latest.records, *(g[0] for g in latest.ambiguous)], key=reference_instant)
    group = next((g for g in latest.ambiguous if g[0] is newest), None)
    max_age = _max_age(request, newest)
    if max_age is None:
        return (_series_absence(request, instant, "âge maximal non déclaré pour cette fréquence", origin),)
    if group is not None:
        fields = [_observed_fields(request, [r], instant, max_age) for r in group]
        return make_conflict(fields, "deux valeurs de même rang chez la même source")
    state = assess_series(known, instant, max_age=max_age)
    if state.status == "MISSING":
        return (_series_absence(request, instant, state.reason, origin),)
    fields_ = _observed_fields(request, [newest], instant, max_age)
    if state.status == "STALE":
        fields_ |= {"status": "STALE", "reason": state.reason}
    return (make_fact(**fields_),)


def _equivalent_facts(
    request: SeriesRequest, known: Sequence[DatedRecord], instant: datetime, origin: DataOrigin
) -> tuple[IntelligenceFact, ...]:
    equivalence = request.equivalence
    if equivalence is None:
        raise ValueError("équivalence attendue")
    macro = [r for r in known if isinstance(r, MacroObservation)]
    if len(macro) != len(known):
        raise ValueError("une équivalence ne compare que des séries macroéconomiques")
    if not macro:
        return (_series_absence(request, instant, "aucune observation disponible", origin),)
    period = max(r.period for r in macro)
    if len({r.unit for r in macro if r.period == period}) > 1:
        return (_series_absence(request, instant, "séries équivalentes dans des unités différentes", origin),)
    result = compare_period(macro, equivalence, period, instant)
    if result.status == "MISSING":
        return (_series_absence(request, instant, "valeur absente pour la dernière période", origin),)
    max_age = _max_age(request, result.records[0])
    if max_age is None:
        return (_series_absence(request, instant, "âge maximal non déclaré pour cette fréquence", origin),)
    if result.status == "CONFLICTING":
        rows = [_observed_fields(request, [r], instant, max_age) for r in result.records]
        return make_conflict(rows, "séries déclarées équivalentes en désaccord")
    fields = _observed_fields(request, result.records, instant, max_age)
    fields["value"] |= {"independent_producers": result.independent_producers}
    if instant - reference_instant(result.records[0]) > max_age:
        fields |= {"status": "STALE", "reason": f"dernière période plus ancienne que {max_age.days} jours"}
    return (make_fact(**fields),)


def _series_absence(request: SeriesRequest, instant: datetime, reason: str, origin: DataOrigin) -> IntelligenceFact:
    return absence(request.kind, _subject(request.currency), request.name, instant, reason=reason, origin=origin)


def _max_age(request: SeriesRequest, record: DatedRecord) -> timedelta | None:
    """Une fréquence sans âge connu n'est pas supposée fraîche : l'observation n'est pas retenue."""
    if request.max_age is not None:
        return request.max_age
    if isinstance(record, MacroObservation) and record.frequency not in MACRO_MAX_AGE_CALENDAR_DAYS:
        return None
    return default_max_age(record)


# --- actualités ------------------------------------------------------------------------------------------------------


def news_facts(
    items: Sequence[SourceItem], stories: Sequence[Sequence[UUID]], instant: datetime, window: timedelta
) -> tuple[IntelligenceFact, ...]:
    """Un fait par contenu, sans son texte. ``story`` relie les reprises d'une même information : elles ne comptent
    jamais comme des confirmations, et deux dépêches contraires peuvent partager une grappe."""
    story_of: dict[UUID, UUID] = {}
    for members in stories:
        for member in members:
            if member in story_of:
                raise ValueError("une dépêche dans deux grappes")
            story_of[member] = members[0]
    facts = []
    for item in items:
        if not instant - window < item.available_at <= instant:
            continue
        facts.append(
            make_fact(
                kind="NEWS",
                subject=_MARKET,
                name="news-item",
                status="OBSERVED",
                value={
                    "source_id": item.source_id,
                    "content_sha256": item.content_sha256,
                    "language": item.language,
                    "story": str(story_of.get(item.item_id, item.item_id)),
                },
                observed_at=item.available_at,
                available_at=item.available_at,
                valid_until=item.available_at + window,
                data_origin=item.data_origin,
                untrusted=True,
                source_refs=(f"{item.source_id}:{item.item_id}:r{item.revision}",),
            )
        )
    return tuple(facts)


# --- calendrier économique -------------------------------------------------------------------------------------------


def _latest_events(events: Iterable[EconomicEvent], instant: datetime) -> list[EconomicEvent]:
    latest: dict[tuple[str, str], EconomicEvent] = {}
    for event in events:
        if event.provenance.available_at > instant:
            continue
        key = (event.provenance.source_id, event.event_ref)
        rank = (event.provenance.available_at, event.provenance.revision, str(event.provenance.source_item_id))
        known = latest.get(key)
        if known is None or rank > (
            known.provenance.available_at,
            known.provenance.revision,
            str(known.provenance.source_item_id),
        ):
            latest[key] = event
    return list(latest.values())


def _uncovered(
    start: datetime, end: datetime, spans: Iterable[tuple[datetime, datetime]]
) -> list[tuple[datetime, datetime]]:
    holes = []
    cursor = start
    for low, high in sorted(spans):
        if low > cursor:
            holes.append((cursor, min(low, end)))
        cursor = max(cursor, high)
        if cursor >= end:
            break
    if cursor < end:
        holes.append((cursor, end))
    return [(a, b) for a, b in holes if a < b]


def calendar_facts(
    read: CalendarRead, region: str, instant: datetime, *, horizon: timedelta, max_age: timedelta, origin: DataOrigin
) -> tuple[IntelligenceFact, ...]:
    """L'absence d'événement n'est jamais une sécurité : elle n'a de sens que sur une période prouvée couverte."""
    end = instant + horizon
    name = f"calendar-coverage-{region.lower()}"
    spans = [
        c for c in read.coverage if c.region == region and c.read_at <= instant and c.end > instant and c.start < end
    ]
    fresh = [c for c in spans if instant - c.read_at <= max_age]
    facts: list[IntelligenceFact] = []
    for coverage in fresh:
        facts.append(
            make_fact(
                kind="EVENT",
                subject=_MARKET,
                name=name,
                status="OBSERVED",
                value={
                    "region": region,
                    "from": _iso(max(coverage.start, instant)),
                    "to": _iso(min(coverage.end, end)),
                },
                observed_at=coverage.read_at,
                available_at=coverage.read_at,
                valid_until=coverage.read_at + max_age + timedelta(microseconds=1),
                data_origin=coverage.data_origin,
                untrusted=True,
                source_refs=(f"calendar:{_digest(coverage.source_id)[:16]}",),
            )
        )
    for low, high in _uncovered(instant, end, ((c.start, c.end) for c in fresh)):
        stale = any(c.start < high and c.end > low for c in spans)
        why = "couverture trop ancienne" if stale else "couverture non prouvée"
        reason = f"{why} de {_iso(low)} à {_iso(high)}"
        facts.append(absence("EVENT", _MARKET, name, instant, reason=reason, origin=origin))
    for event in _latest_events(read.events, instant):
        if event.region == region and instant <= event.scheduled_at < end:
            facts.append(_event_fact(event))
    return tuple(facts)


def _iso(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat(timespec="seconds")


def _event_fact(event: EconomicEvent) -> IntelligenceFact:
    proof = event.provenance
    return make_fact(
        kind="EVENT",
        subject=_MARKET,
        name=f"economic-event-{event.region.lower()}",
        status="OBSERVED",
        value={
            "region": event.region,
            "event": _digest(event.event_ref),  # le libellé externe reste dans la quarantaine
            "importance": event.importance,
            "stage": event.stage,
            "forecast": None if event.forecast is None else decimal_text(event.forecast),
            "previous": None if event.previous is None else decimal_text(event.previous),
        },
        observed_at=event.scheduled_at,
        available_at=proof.available_at,
        valid_until=event.scheduled_at + timedelta(minutes=1),
        data_origin=proof.data_origin,
        untrusted=True,
        source_refs=(f"{proof.source_id}:{proof.source_item_id}:r{proof.revision}",),
    )


# --- marché : technique et liquidité ---------------------------------------------------------------------------------


def bar_facts(
    request: BarRequest, bars: Sequence[Bar], instant: datetime, origin: DataOrigin
) -> tuple[IntelligenceFact, ...]:
    """Une barre n'est connue qu'à sa clôture : la barre en cours est ignorée."""
    subject = FactSubject(scope="SYMBOL", symbol=request.symbol)
    suffix = request.timeframe.lower()
    names = {"TECHNICAL": f"atr-{ATR_BARS}-{suffix}", "LIQUIDITY": f"spread-median-{suffix}"}

    def missing(kind: str, reason: str) -> IntelligenceFact:
        return absence(kind, subject, names[kind], instant, reason=reason, origin=origin)

    step = timedelta(seconds=TIMEFRAME_SECONDS[request.timeframe])
    closed = sorted((b for b in bars if b.open_time_utc + step <= instant), key=lambda b: b.open_time_utc)
    opened = [b.open_time_utc for b in closed]
    foreign = any(b.symbol != request.symbol or b.timeframe != request.timeframe for b in closed)
    if foreign or len(set(opened)) != len(opened) or len({b.data_origin for b in closed}) > 1:
        why = "barres incohérentes : instrument, unité de temps, doublon ou provenance mêlée"
        return (missing("TECHNICAL", why), missing("LIQUIDITY", why))
    if not closed:
        return (missing("TECHNICAL", "aucune barre close"), missing("LIQUIDITY", "aucune barre close"))
    last_close = closed[-1].open_time_utc + step
    common: Mapping[str, Any] = {
        "subject": subject,
        "observed_at": last_close,
        "available_at": last_close,
        "valid_until": max(last_close + request.max_age, instant + ABSENCE_VALIDITY),
        "data_origin": closed[-1].data_origin,
        "source_refs": (f"bars:{request.symbol}:{request.timeframe}:{_iso(last_close)}",),
    }
    late = instant - last_close > request.max_age
    status = {"status": "STALE", "reason": "dernière barre close trop ancienne"} if late else {"status": "OBSERVED"}
    spreads = [b.spread_points for b in closed[-SPREAD_BARS:]]
    spread = {"points": decimal_text(Decimal(str(median(spreads)))), "bars": len(spreads)}
    liquidity = make_fact(kind="LIQUIDITY", name=names["LIQUIDITY"], value=spread, **common, **status)
    if len(closed) < ATR_BARS + 1:
        return (missing("TECHNICAL", f"{len(closed)} barres closes, {ATR_BARS + 1} nécessaires"), liquidity)
    window = closed[-(ATR_BARS + 1) :]
    ranges = [max(bar.high, previous.close) - min(bar.low, previous.close) for previous, bar in pairwise(window)]
    atr = (sum(ranges, Decimal(0)) / ATR_BARS).quantize(_PRECISION)
    value = {"atr": decimal_text(atr), "close": decimal_text(closed[-1].close), "bars": ATR_BARS}
    return (make_fact(kind="TECHNICAL", name=names["TECHNICAL"], value=value, **common, **status), liquidity)
