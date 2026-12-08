"""Contrats ``sources`` (candidats au gel, ADR 0038) : droits refusés par défaut, provenance et disponibilité."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from traderia.core.contracts.enums import XM_ORIGINS, DataOrigin
from traderia.core.contracts.sources import (
    ALL_USES,
    LicenceRights,
    SourceContribution,
    SourceDescriptor,
    SourceFallback,
    SourceItem,
)

T0 = datetime(2026, 12, 7, 12, tzinfo=UTC)
COLLECT = LicenceRights(
    automated_collection=True, storage=True, evidence="conditions art. 3", reviewed_on=date(2026, 12, 7)
)


def item(**overrides: Any) -> SourceItem:
    title, body = overrides.pop("title", "CPI US"), overrides.pop("body", "valeur 3,1 %")
    fields: dict[str, Any] = {
        "item_id": uuid4(),
        "source_id": "fake-news",
        "kind": "NEWS",
        "data_origin": DataOrigin.SIMULATED,
        "acquisition": "SIMULATED",
        "fetched_at": T0,
        "available_at": T0,
        "availability_basis": "OBSERVED_FETCH",
        "title": title,
        "body": body,
        "content_sha256": SourceItem.digest(title, body),
        "rights": COLLECT,
    }
    fields.update(overrides)
    return SourceItem.model_validate(fields)


def test_rights_are_refused_by_default() -> None:
    rights = LicenceRights()
    assert rights.granted == frozenset()
    assert not any(rights.allows(u) for u in ALL_USES)


def test_a_granted_right_needs_evidence_and_review_date() -> None:
    with pytest.raises(ValidationError, match="preuve"):
        LicenceRights(ai_transmission=True)
    with pytest.raises(ValidationError, match="preuve"):
        LicenceRights(ai_transmission=True, evidence="art. 4")
    rights = LicenceRights(ai_transmission=True, evidence="art. 4", reviewed_on=date(2026, 12, 7))
    assert rights.granted == frozenset({"AI_TRANSMISSION"})


def test_the_five_owner_rights_are_distinct() -> None:
    for use in ("AUTOMATED_COLLECTION", "STORAGE", "TRANSFORMATION", "DISPLAY", "AI_TRANSMISSION"):
        others = {u for u in ALL_USES if u != use}
        field = use.lower()
        rights = LicenceRights.model_validate({field: True, "evidence": "art. 1", "reviewed_on": date(2026, 12, 7)})
        assert rights.allows(use)
        assert not any(rights.allows(u) for u in others)


def descriptor(**overrides: Any) -> SourceDescriptor:
    fields: dict[str, Any] = {
        "source_id": "fred",
        "name": "FRED",
        "kinds": ("MACRO",),
        "access": "API",
        "licence_kind": "PUBLIC",
        "billing": "FREE",
        "rights": COLLECT,
    }
    fields.update(overrides)
    return SourceDescriptor.model_validate(fields)


def test_active_source_requires_the_automated_collection_right() -> None:
    with pytest.raises(ValidationError, match="collecte automatisée"):
        descriptor(rights=LicenceRights(), status="ACTIVE")
    assert descriptor(status="ACTIVE").status == "ACTIVE"
    assert descriptor(rights=LicenceRights()).status == "CANDIDATE"


def test_fallbacks_are_one_per_kind_and_never_self() -> None:
    fb = SourceFallback(kind="MACRO", source_id="dbnomics")
    assert descriptor(fallbacks=(fb,)).fallback_for("MACRO") == "dbnomics"
    with pytest.raises(ValidationError, match="un seul secours"):
        descriptor(fallbacks=(fb, SourceFallback(kind="MACRO", source_id="ecb")))
    with pytest.raises(ValidationError, match="propre secours"):
        descriptor(fallbacks=(SourceFallback(kind="MACRO", source_id="fred"),))
    with pytest.raises(ValidationError, match="type que la source fournit"):
        descriptor(fallbacks=(SourceFallback(kind="NEWS", source_id="dbnomics"),))


def test_billing_must_be_declared() -> None:
    fields = descriptor().model_dump()
    del fields["billing"]
    with pytest.raises(ValidationError, match="billing"):
        SourceDescriptor.model_validate(fields)


@pytest.mark.parametrize(
    ("billing", "cost", "paid"),
    [("FREE", "0", False), ("SUBSCRIPTION", "29", True), ("USAGE", "0", True), ("UNKNOWN", "0", True)],
)
def test_only_free_billing_is_unpaid(billing: str, cost: str, paid: bool) -> None:
    assert descriptor(billing=billing, cost_monthly_usd=cost).paid is paid


def test_unknown_billing_with_a_secret_is_paid() -> None:
    assert descriptor(billing="UNKNOWN", secret_ref="fred.api_key").paid


def test_free_billing_has_no_monthly_cost_and_a_subscription_states_its_price() -> None:
    with pytest.raises(ValidationError, match="gratuite"):
        descriptor(billing="FREE", cost_monthly_usd="29")
    with pytest.raises(ValidationError, match="prix mensuel"):
        descriptor(billing="SUBSCRIPTION", cost_monthly_usd="0")


def test_source_item_is_always_quarantined_and_untrusted() -> None:
    i = item()
    assert i.quarantined and i.untrusted
    with pytest.raises(ValidationError):
        item(untrusted=False)
    with pytest.raises(ValidationError):
        item(quarantined=False)


def test_digest_must_match_content() -> None:
    with pytest.raises(ValidationError, match="content_sha256"):
        item(content_sha256="0" * 64)


@pytest.mark.parametrize("origin", sorted(XM_ORIGINS))
def test_an_external_source_is_never_an_xm_observation(origin: DataOrigin) -> None:
    with pytest.raises(ValidationError, match="observation XM"):
        item(data_origin=origin, acquisition="LIVE")


def test_simulated_acquisition_and_origin_go_together() -> None:
    with pytest.raises(ValidationError, match="simulée"):
        item(data_origin=DataOrigin.EXTERNAL_HISTORICAL)
    with pytest.raises(ValidationError, match="simulée"):
        item(acquisition="LIVE")


def test_live_availability_is_the_fetch_instant() -> None:
    live = item(data_origin=DataOrigin.EXTERNAL_HISTORICAL, acquisition="LIVE")
    assert live.confirmatory_timing
    with pytest.raises(ValidationError, match="en direct"):
        item(
            data_origin=DataOrigin.EXTERNAL_HISTORICAL,
            acquisition="LIVE",
            available_at=T0 - timedelta(minutes=1),
        )
    with pytest.raises(ValidationError, match="en direct"):
        item(data_origin=DataOrigin.EXTERNAL_HISTORICAL, acquisition="LIVE", availability_basis="PROVIDER_CLAIM")


def test_historical_download_never_proves_availability_by_fetch() -> None:
    base = {"data_origin": DataOrigin.EXTERNAL_HISTORICAL, "acquisition": "HISTORICAL_DOWNLOAD"}
    with pytest.raises(ValidationError, match="historique téléchargé"):
        item(**base)
    claimed = item(**base, availability_basis="PROVIDER_CLAIM", available_at=T0 - timedelta(days=30))
    assert not claimed.confirmatory_timing
    with pytest.raises(ValidationError, match="millésime"):
        item(**base, availability_basis="OFFICIAL_VINTAGE", available_at=T0 - timedelta(days=30))
    vintage = item(
        **base, availability_basis="OFFICIAL_VINTAGE", available_at=T0 - timedelta(days=30), vintage=date(2026, 11, 7)
    )
    assert vintage.confirmatory_timing


def test_nothing_is_available_after_its_collection() -> None:
    with pytest.raises(ValidationError, match="après sa collecte"):
        item(available_at=T0 + timedelta(seconds=1))


def test_revisions_cite_their_predecessor() -> None:
    first = item()
    with pytest.raises(ValidationError, match="révision"):
        item(revision=2)
    with pytest.raises(ValidationError, match="révision"):
        item(supersedes=first.item_id)
    assert item(revision=2, supersedes=first.item_id).supersedes == first.item_id


def test_collected_content_requires_the_collection_right() -> None:
    with pytest.raises(ValidationError, match="collecte automatisée"):
        item(rights=LicenceRights())


def test_contribution_window_is_not_empty() -> None:
    with pytest.raises(ValidationError, match="fenêtre"):
        SourceContribution(
            source_id="fred",
            window_start=T0,
            window_end=T0,
            trading_days=0,
            situations_compared=0,
            cost_usd="0",
            recommendation="WATCH",
        )
