"""Enregistrements financiers normalisés (brouillons v0, ADR 0038) : anticipation interdite, provenance externe."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from traderia.core.contracts import DRAFT_V0, FROZEN_V1
from traderia.core.contracts.enums import DataOrigin
from traderia.core.contracts.financial import (
    EconomicEvent,
    FundamentalFact,
    MacroObservation,
    NormalizedProvenance,
    PositioningReport,
    SentimentReading,
)

pytestmark = pytest.mark.contract

AT = datetime(2026, 12, 8, 15, tzinfo=UTC)


def prov(**over: Any) -> NormalizedProvenance:
    fields: dict[str, Any] = {
        "source_item_id": uuid4(),
        "source_id": "fred",
        "data_origin": DataOrigin.EXTERNAL_HISTORICAL,
        "acquisition": "LIVE",
        "available_at": AT,
        "availability_basis": "OBSERVED_FETCH",
    }
    fields.update(over)
    return NormalizedProvenance.model_validate(fields)


def test_records_are_drafts_and_never_frozen() -> None:
    drafts = {
        EconomicEvent,
        FundamentalFact,
        MacroObservation,
        NormalizedProvenance,
        PositioningReport,
        SentimentReading,
    }
    assert drafts <= set(DRAFT_V0) and not drafts & set(FROZEN_V1)


@pytest.mark.parametrize(
    "over",
    [
        {"data_origin": DataOrigin.XM_REAL},  # aucune observation XM
        {"data_origin": DataOrigin.SIMULATED},  # acquisition LIVE avec une provenance simulée
        {"availability_basis": "PROVIDER_CLAIM"},  # en direct, la disponibilité est la collecte
        {"acquisition": "HISTORICAL_DOWNLOAD"},  # un historique ne prouve pas sa disponibilité par la collecte
        {"revision": 2},  # révision sans la précédente
        {"untrusted": False},
    ],
)
def test_provenance_is_external_consistent_and_untrusted(over: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        prov(**over)


def test_provider_claim_is_never_confirmatory() -> None:
    claim = prov(acquisition="HISTORICAL_DOWNLOAD", availability_basis="PROVIDER_CLAIM")
    assert not claim.confirmatory_timing and prov().confirmatory_timing


def macro(**over: Any) -> MacroObservation:
    fields: dict[str, Any] = {
        "record_id": uuid4(),
        "provenance": prov(acquisition="HISTORICAL_DOWNLOAD", availability_basis="OFFICIAL_VINTAGE"),
        "series_id": "fred:GDPC1",
        "period": date(2026, 7, 1),
        "frequency": "QUARTERLY",
        "value": Decimal("23512.4"),
        "vintage": date(2026, 10, 30),
    }
    fields.update(over)
    return MacroObservation.model_validate(fields)


def test_a_macro_value_is_never_available_before_its_vintage_nor_its_period() -> None:
    assert macro().value == Decimal("23512.4")
    with pytest.raises(ValidationError, match="millésime"):
        macro(vintage=date(2026, 12, 9))  # millésime postérieur à la disponibilité
    with pytest.raises(ValidationError, match="période"):
        macro(period=date(2026, 11, 1))
    with pytest.raises(ValidationError, match="nomme le millésime"):
        macro(vintage=None)
    with pytest.raises(ValidationError, match="fin de millésime"):
        macro(vintage_end=date(2026, 10, 1))
    assert macro(value=None).value is None  # valeur manquante chez la source


def event(**over: Any) -> EconomicEvent:
    fields: dict[str, Any] = {
        "record_id": uuid4(),
        "provenance": prov(),
        "event_ref": "us-nfp-2026-12",
        "region": "US",
        "name": "Nonfarm payrolls",
        "scheduled_at": datetime(2026, 12, 4, 13, 30, tzinfo=UTC),
        "stage": "ACTUAL",
        "actual": Decimal("180"),
    }
    fields.update(over)
    return EconomicEvent.model_validate(fields)


def test_an_economic_release_is_never_known_before_it_happens() -> None:
    assert event().actual == Decimal("180")
    with pytest.raises(ValidationError, match="avant l'heure de publication"):
        event(scheduled_at=datetime(2026, 12, 9, 13, 30, tzinfo=UTC))
    with pytest.raises(ValidationError, match="prévue ou annulée"):
        event(stage="SCHEDULED")
    with pytest.raises(ValidationError, match="porte sa valeur"):
        event(actual=None)
    with pytest.raises(ValidationError, match="succède"):
        event(stage="REVISED")


def fact(**over: Any) -> FundamentalFact:
    fields: dict[str, Any] = {
        "record_id": uuid4(),
        "provenance": prov(),
        "cik": "0001234567",
        "entity_name": "Example Corp",
        "taxonomy": "us-gaap",
        "concept": "Revenues",
        "unit": "USD",
        "period_start": date(2026, 7, 1),
        "period_end": date(2026, 9, 30),
        "value": Decimal("1250000000"),
        "form": "10-Q",
        "accession": "0001234567-26-000123",
        "filed": date(2026, 10, 28),
    }
    fields.update(over)
    return FundamentalFact.model_validate(fields)


def test_a_fundamental_fact_is_never_available_before_its_filing() -> None:
    assert fact().value == Decimal("1250000000")
    with pytest.raises(ValidationError, match="avant son dépôt"):
        fact(filed=date(2026, 12, 9))
    with pytest.raises(ValidationError, match="inversée"):
        fact(period_start=date(2026, 10, 1))
    with pytest.raises(ValidationError):
        fact(accession="1234")


def cot(**over: Any) -> PositioningReport:
    fields: dict[str, Any] = {
        "record_id": uuid4(),
        "provenance": prov(),
        "report_kind": "COT_LEGACY_FUTURES",
        "market_code": "099741",
        "market_name": "EURO FX",
        "as_of": date(2026, 12, 1),
        "scheduled_release_at": datetime(2026, 12, 4, 20, 30, tzinfo=UTC),
        "open_interest": 700_000,
        "noncommercial_long": 200_000,
        "noncommercial_short": 120_000,
        "commercial_long": 300_000,
        "commercial_short": 420_000,
    }
    fields.update(over)
    return PositioningReport.model_validate(fields)


def test_a_positioning_report_is_never_available_before_its_release() -> None:
    assert cot().open_interest == 700_000
    with pytest.raises(ValidationError, match="avant sa publication"):
        cot(scheduled_release_at=datetime(2026, 12, 8, 20, 30, tzinfo=UTC))
    with pytest.raises(ValidationError, match="après la date de ses positions"):
        cot(scheduled_release_at=datetime(2026, 12, 1, 20, 30, tzinfo=UTC))
    with pytest.raises(ValidationError, match="intérêt ouvert"):
        cot(commercial_short=800_000)


def test_a_sentiment_reading_is_never_available_before_it_is_measured() -> None:
    fields: dict[str, Any] = {
        "record_id": uuid4(),
        "provenance": prov(),
        "subject": "EURUSD",
        "measured_at": datetime(2026, 12, 8, 14, tzinfo=UTC),
        "long_fraction": Decimal("0.62"),
        "short_fraction": Decimal("0.38"),
    }
    assert SentimentReading.model_validate(fields).long_fraction == Decimal("0.62")
    with pytest.raises(ValidationError, match="avant d'avoir été faite"):
        SentimentReading.model_validate({**fields, "measured_at": datetime(2026, 12, 8, 16, tzinfo=UTC)})
    with pytest.raises(ValidationError, match="au-delà de 1"):
        SentimentReading.model_validate({**fields, "short_fraction": Decimal("0.5")})
