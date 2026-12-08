"""Normalisation des contenus en quarantaine en enregistrements financiers typés (brouillons v0, ADR 0038).

- La normalisation est une **transformation** : elle exige le droit ``TRANSFORMATION``, à la collecte et aujourd'hui
  (``RightsPolicy``). Sans lui, rien n'est produit.
- Le corps d'un contenu est lu comme une donnée JSON, jamais comme une consigne ; un corps hors format lève
  ``NormalizationError`` et ne produit rien.
- La provenance est recopiée du ``SourceItem`` : source, ``data_origin``, acquisition, disponibilité et sa preuve,
  révision. Un enregistrement n'est donc jamais disponible avant le contenu dont il vient.
- Un enregistrement normalisé reste une donnée non fiable. Son usage pour une intention opérationnelle exige en plus les
  droits ``ALGORITHMIC_USE`` et ``TRADING_DECISION``, contrôlés par le port des droits du jalon 3.3.
"""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Final

from pydantic import ValidationError

from traderia.core.contracts.base import ContractModel
from traderia.core.contracts.financial import (
    Frequency,
    FundamentalFact,
    MacroObservation,
    NormalizedProvenance,
    PositioningReport,
)
from traderia.core.contracts.sources import SourceItem, SourceKind
from traderia.core.ids import uuid7

from .adapters.dates import cot_scheduled_release
from .adapters.dbnomics import HYPOTHESIS_MISSING_MARKER as DBNOMICS_MISSING
from .adapters.fred import HYPOTHESIS_MISSING_MARKER as FRED_MISSING
from .rights import RightsPolicy


class NormalizationError(ValueError):
    """Contenu en quarantaine hors du format attendu : aucun enregistrement n'est produit."""


_PERIODS: Final[tuple[tuple[re.Pattern[str], Frequency], ...]] = (
    (re.compile(r"^\d{4}$"), "ANNUAL"),
    (re.compile(r"^\d{4}-S[12]$"), "SEMIANNUAL"),
    (re.compile(r"^\d{4}-Q[1-4]$"), "QUARTERLY"),
    (re.compile(r"^\d{4}-\d{2}$"), "MONTHLY"),
    (re.compile(r"^\d{4}-W\d{2}$"), "WEEKLY"),
    (re.compile(r"^\d{4}-\d{2}-\d{2}$"), "DAILY"),
)


def provenance(item: SourceItem) -> NormalizedProvenance:
    return NormalizedProvenance(
        source_item_id=item.item_id,
        source_id=item.source_id,
        data_origin=item.data_origin,
        acquisition=item.acquisition,
        available_at=item.available_at,
        availability_basis=item.availability_basis,
        revision=item.revision,
        supersedes=item.supersedes,
    )


def dbnomics_frequency(period: str) -> Frequency:
    return next((frequency for pattern, frequency in _PERIODS if pattern.match(period)), "OTHER")


class Normalizer:
    """Produit des enregistrements typés à partir de contenus en quarantaine, sous le contrôle des droits."""

    def __init__(self, rights: RightsPolicy) -> None:
        self._rights = rights

    def fred(self, item: SourceItem, *, frequency: Frequency = "OTHER", unit: str = "") -> MacroObservation:
        body = self._body(item, "MACRO")
        value = _decimal_or_missing(body.get("value"), FRED_MISSING)
        vintage = _date(body.get("realtime_start"))
        return self._build(
            MacroObservation,
            record_id=uuid7(),
            provenance=provenance(item),
            series_id=f"fred:{_text(body.get('series_id'))}",
            period=_date(body.get("date")),
            frequency=frequency,
            value=value,
            unit=unit,
            vintage=vintage,
        )

    def dbnomics(self, item: SourceItem, *, unit: str = "") -> MacroObservation:
        body = self._body(item, "MACRO")
        period = _text(body.get("period"))
        return self._build(
            MacroObservation,
            record_id=uuid7(),
            provenance=provenance(item),
            series_id=f"dbnomics:{_text(body.get('series_code'))}",
            period=_date(body.get("period_start_day")),
            frequency=dbnomics_frequency(period),
            value=_decimal_or_missing(body.get("value"), DBNOMICS_MISSING),
            unit=unit,
        )

    def cftc_legacy_futures(self, item: SourceItem) -> PositioningReport:
        body = self._body(item, "POSITIONING")
        as_of = _date(body.get("as_of"))
        return self._build(
            PositioningReport,
            record_id=uuid7(),
            provenance=provenance(item),
            report_kind="COT_LEGACY_FUTURES",
            market_code=_text(body.get("market_code")),
            market_name=_text(body.get("market_name")),
            as_of=as_of,
            scheduled_release_at=cot_scheduled_release(as_of),
            open_interest=_int(body.get("open_interest_all")),
            noncommercial_long=_int(body.get("noncomm_positions_long_all")),
            noncommercial_short=_int(body.get("noncomm_positions_short_all")),
            commercial_long=_int(body.get("comm_positions_long_all")),
            commercial_short=_int(body.get("comm_positions_short_all")),
        )

    def sec_fact(self, item: SourceItem) -> FundamentalFact:
        body = self._body(item, "FUNDAMENTAL")
        start = body.get("start")
        value = _decimal_or_missing(body.get("val"), None)
        if value is None:
            raise NormalizationError("fait sans valeur")
        return self._build(
            FundamentalFact,
            record_id=uuid7(),
            provenance=provenance(item),
            cik=_text(body.get("cik")),
            entity_name=_text(body.get("entity_name")),
            taxonomy=_text(body.get("taxonomy")),
            concept=_text(body.get("concept")),
            unit=_text(body.get("unit")),
            period_start=_date(start) if start is not None else None,
            period_end=_date(body.get("end")),
            value=value,
            form=_text(body.get("form")),
            accession=_text(body.get("accn")),
            filed=_date(body.get("filed")),
            fiscal_year=body.get("fy") if isinstance(body.get("fy"), int) else None,
            fiscal_period=body.get("fp") if body.get("fp") in {"FY", "Q1", "Q2", "Q3", "Q4", "H1", "H2"} else None,
        )

    def _body(self, item: SourceItem, kind: SourceKind) -> dict[str, object]:
        self._rights.require(item, "TRANSFORMATION")
        if item.kind != kind:
            raise NormalizationError(f"contenu de type {item.kind}, {kind} attendu")
        try:
            body = json.loads(item.body)
        except json.JSONDecodeError:
            raise NormalizationError("corps JSON attendu") from None
        if not isinstance(body, dict):
            raise NormalizationError("objet JSON attendu")
        return body

    @staticmethod
    def _build[R: ContractModel](model: type[R], **fields: object) -> R:
        try:
            return model.model_validate(fields)
        except ValidationError as exc:
            # le motif cite les champs en cause, jamais le contenu reçu
            fields_in_error = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
            raise NormalizationError(f"enregistrement refusé : {', '.join(fields_in_error)}") from None


def _text(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise NormalizationError("texte attendu")
    return value


def _date(value: object) -> date:
    try:
        return date.fromisoformat(_text(value))
    except ValueError:
        raise NormalizationError("date attendue") from None


def _int(value: object) -> int:
    text = _text(value)
    if not text.isdigit():
        raise NormalizationError("entier attendu")
    return int(text)


def _decimal_or_missing(value: object, missing: str | None) -> Decimal | None:
    text = _text(value)
    if missing is not None and text == missing:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise NormalizationError("nombre attendu") from None
    if not number.is_finite():
        raise NormalizationError("nombre fini attendu")
    return number
