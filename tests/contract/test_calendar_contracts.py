"""Contrats du calendrier officiel intérimaire (ADR 0046) : publications, liste, vérification signée, enveloppe v3."""

from __future__ import annotations

import base64
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError

from tests import calendar_samples as cs
from traderia.config.signed import DocumentRefusedError, check_applicable
from traderia.core.contracts import FROZEN_V1, KNOWN_SIGNED_VERSIONS, CalendarEvent, Mandate, SignedEnvelope
from traderia.core.contracts.documents import (
    CALENDAR_VERIFICATION_STATEMENT,
    MAX_CALENDAR_VERIFICATION_AGE,
    SIGNER_ROLE_BY_DOC_TYPE,
    CalendarVerification,
    StrategyStatusDecision,
)
from traderia.core.contracts.enums import DataOrigin
from traderia.core.contracts.market import (
    CALENDAR_CATEGORY_SCOPE,
    MAX_RELEASE_LIST_VALIDITY,
    UNSCHEDULED_STATEMENTS,
    CategoryCoverage,
    ScheduledRelease,
    ScheduledReleaseList,
)
from traderia.core.signing import SignatureError, open_envelope, public_key_from_raw, seal, verify_archived_envelope

OWNER = Ed25519PrivateKey.generate()
GATE = Ed25519PrivateKey.generate()
KEYS = {"owner-2027": OWNER.public_key(), "gate-2027": GATE.public_key()}
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "signed_before_v3"


def verification(**over: Any) -> CalendarVerification:
    fields: dict[str, Any] = {
        "verification_id": UUID("01940000-0000-7000-8000-00000000cb01"),
        "verified_at": cs.NOW,
        "list_id": cs.LIST_ID,
        "list_version": "1.0.0",
        "list_sha256": "ab" * 32,
        "importance_table_version": "1.0.0",
        "importance_table_sha256": "cd" * 32,
        "producers_checked": ("BLS", "EUROSTAT"),
        "statement": CALENDAR_VERIFICATION_STATEMENT,
    }
    fields.update(over)
    return CalendarVerification(**fields)


# --- versions et registre des contrats --------------------------------------------------------------------------------


def test_the_three_contracts_are_frozen_at_version_1_and_calendar_event_is_untouched() -> None:
    for model in (ScheduledRelease, ScheduledReleaseList, CalendarVerification):
        assert model in FROZEN_V1 and model.CONTRACT_VERSION == 1
    assert CalendarEvent.CONTRACT_VERSION == 1
    assert CalendarEvent.model_fields["source"].default == "MQL5_CALENDAR"


def test_the_envelope_moves_to_version_3_and_admits_the_owner_signed_verification() -> None:
    assert SignedEnvelope.CONTRACT_VERSION == 4  # 4 depuis l'ADR 0049 (plan de phase)
    assert SIGNER_ROLE_BY_DOC_TYPE["CalendarVerification"] == "owner"
    assert KNOWN_SIGNED_VERSIONS["CalendarVerification"] == frozenset({1})


@pytest.mark.parametrize(
    ("name", "model"), [("mandate", Mandate), ("status_decision", StrategyStatusDecision)], ids=["v1", "v2"]
)
def test_documents_signed_before_version_3_still_verify_and_read(name: str, model: type[Any]) -> None:
    """Enveloppes scellées par le code d'ec447b1 (``SignedEnvelope`` v2) : elles se vérifient toujours en archive. Le
    mandat est plus strict depuis l'ADR 0051 (version 2) : sa version 1 n'est plus acceptée à l'enregistrement et se
    resigne ; la décision de statut reste acceptée telle quelle."""
    raw = base64.b64decode((FIXTURES / "owner-fixture.pub.b64").read_text(encoding="utf-8").strip())
    keys = {"owner-fixture": public_key_from_raw(raw)}
    envelope = SignedEnvelope.model_validate_json((FIXTURES / f"{name}.envelope.json").read_bytes())
    assert envelope.envelope_version == 1
    assert envelope.doc_version in KNOWN_SIGNED_VERSIONS[model.__name__]
    if model is Mandate:
        with pytest.raises(SignatureError, match="obsol"):
            open_envelope(envelope, model, keys)
    else:
        assert isinstance(open_envelope(envelope, model, keys).document, model)
    assert verify_archived_envelope(envelope, keys).doc_version == envelope.doc_version


# --- publications -----------------------------------------------------------------------------------------------------


def test_an_exact_release_has_one_local_time_and_a_null_window() -> None:
    r = cs.exact("US_CPI", date(2027, 1, 12), time(8, 30))
    assert r.window_start_utc == r.window_end_utc == datetime(2027, 1, 12, 13, 30, tzinfo=UTC)
    with pytest.raises(ValidationError, match="EXACT"):
        cs.exact("US_CPI", date(2027, 1, 12), time(8, 30), local_end=time(9, 0))
    with pytest.raises(ValidationError, match="EXACT"):
        cs.exact("US_CPI", date(2027, 1, 12), time(8, 30), window_end_utc=datetime(2027, 1, 12, 14, tzinfo=UTC))


def test_a_range_release_has_two_ordered_local_times_and_an_open_window() -> None:
    start, end = datetime(2027, 1, 21, 13, 45, tzinfo=UTC), datetime(2027, 1, 21, 14, 45, tzinfo=UTC)
    r = cs.exact(
        "ECB_DECISION", date(2027, 1, 21), time(14, 45), time_precision="RANGE", local_end=time(15, 45),
        window_start_utc=start, window_end_utc=end,
    )  # fmt: skip
    assert r.time_precision == "RANGE"
    with pytest.raises(ValidationError, match="RANGE"):
        cs.exact("ECB_DECISION", date(2027, 1, 21), time(14, 45), time_precision="RANGE")
    with pytest.raises(ValidationError, match="RANGE"):
        cs.exact(
            "ECB_DECISION", date(2027, 1, 21), time(15, 45), time_precision="RANGE", local_end=time(14, 45),
            window_start_utc=start, window_end_utc=end,
        )  # fmt: skip


def test_a_day_release_has_no_time_and_spans_one_local_civil_day() -> None:
    start = datetime(2027, 3, 29, 22, tzinfo=UTC)
    r = cs.exact(
        "DE_CPI_PRELIMINARY", date(2027, 3, 30), time(0, 0), time_precision="DAY", local_start=None,
        window_start_utc=start, window_end_utc=start + timedelta(hours=24),
    )  # fmt: skip
    assert r.local_start is None and r.local_end is None
    with pytest.raises(ValidationError, match="DAY"):
        cs.exact(
            "DE_CPI_PRELIMINARY", date(2027, 3, 30), time(0, 0), time_precision="DAY", local_start=None,
            window_start_utc=start, window_end_utc=start + timedelta(hours=26),
        )  # fmt: skip
    with pytest.raises(ValidationError, match="DAY"):
        cs.exact(
            "DE_CPI_PRELIMINARY", date(2027, 3, 30), time(9, 0), time_precision="DAY",
            window_start_utc=start, window_end_utc=start + timedelta(hours=24),
        )  # fmt: skip


def test_a_window_cannot_end_before_it_starts() -> None:
    with pytest.raises(ValidationError):
        cs.exact(
            "ECB_DECISION", date(2027, 1, 21), time(14, 45), time_precision="RANGE", local_end=time(15, 45),
            window_start_utc=datetime(2027, 1, 21, 14, 45, tzinfo=UTC),
            window_end_utc=datetime(2027, 1, 21, 13, 45, tzinfo=UTC),
        )  # fmt: skip


@pytest.mark.parametrize(
    "over",
    [{"producer": "FED"}, {"region": "EA"}, {"currency": "EUR"}, {"importance": "NONE"}],
    ids=["producer", "region", "currency", "importance"],
)
def test_a_release_is_coherent_with_its_category(over: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        cs.exact("US_CPI", date(2027, 1, 12), time(8, 30), **over)


def test_the_closed_category_list_matches_the_adr_table() -> None:
    assert set(CALENDAR_CATEGORY_SCOPE) == set(cs.IMPORTANCE_V1)
    assert UNSCHEDULED_STATEMENTS not in CALENDAR_CATEGORY_SCOPE


# --- liste ------------------------------------------------------------------------------------------------------------


def test_a_covered_list_without_any_release_is_valid() -> None:
    assert cs.release_list([]).releases == ()


def test_the_list_is_external_untrusted_and_never_xm() -> None:
    model = cs.release_list()
    assert model.data_origin is DataOrigin.EXTERNAL_HISTORICAL and model.untrusted is True
    for origin in (o for o in DataOrigin if o is not DataOrigin.EXTERNAL_HISTORICAL):  # XM et simulée
        with pytest.raises(ValidationError):
            cs.release_list(data_origin=origin)
    with pytest.raises(ValidationError):
        cs.release_list(untrusted=False)


def test_a_list_lasts_one_quarter_at_most() -> None:
    assert timedelta(days=93) == MAX_RELEASE_LIST_VALIDITY
    with pytest.raises(ValidationError, match="93"):
        cs.release_list([], valid_until=cs.VALID_FROM + timedelta(days=94))
    with pytest.raises(ValidationError):
        cs.release_list([], valid_until=cs.VALID_FROM)


def test_release_keys_are_unique() -> None:
    one = cs.exact("US_CPI", date(2027, 1, 12), time(8, 30), key="bls.cpi.x")
    two = cs.exact("US_CPI", date(2027, 2, 12), time(8, 30), key="bls.cpi.x")
    with pytest.raises(ValidationError, match="unique"):
        cs.release_list([one, two])


def test_every_release_lies_within_the_validity() -> None:
    with pytest.raises(ValidationError, match="validité"):
        cs.release_list([cs.exact("US_CPI", date(2027, 4, 12), time(8, 30))])


def test_every_release_currency_is_declared() -> None:
    with pytest.raises(ValidationError, match="devise"):
        cs.release_list(currencies=("USD",))


def test_every_release_producer_has_a_source_with_the_same_time_zone() -> None:
    with pytest.raises(ValidationError, match="source"):
        cs.release_list(sources=(cs.source("EUROSTAT"),))
    with pytest.raises(ValidationError, match="fuseau"):
        cs.release_list(sources=(cs.source("BLS", time_zone="America/Chicago"), cs.source("EUROSTAT")))


def test_a_release_cannot_sit_in_a_residual_risk_category() -> None:
    with pytest.raises(ValidationError, match="RESIDUAL_RISK"):
        cs.release_list(residual=("US_CPI",))


def test_coverage_names_every_category_exactly_once() -> None:
    full = cs.coverage()
    with pytest.raises(ValidationError, match="couverture"):
        cs.release_list(coverage=tuple(full[1:]))
    with pytest.raises(ValidationError, match="couverture"):
        cs.release_list(coverage=(*full, full[0]))


def test_unscheduled_statements_are_always_a_residual_risk() -> None:
    patched = [
        CategoryCoverage(category=c.category, status="COVERED") if c.category == UNSCHEDULED_STATEMENTS else c
        for c in cs.coverage()
    ]
    with pytest.raises(ValidationError, match=UNSCHEDULED_STATEMENTS):
        cs.release_list(coverage=tuple(patched))


def test_private_publishers_are_never_labelled_official_and_public_ones_never_publisher() -> None:
    with pytest.raises(ValidationError, match="PUBLISHER_SCHEDULE"):
        cs.source("ISM", source_kind="OFFICIAL_SCHEDULE")
    with pytest.raises(ValidationError, match="OFFICIAL_SCHEDULE"):
        cs.source("BLS", source_kind="PUBLISHER_SCHEDULE")


def test_a_source_states_its_rights_and_appears_once() -> None:
    with pytest.raises(ValidationError):
        cs.source("BLS", rights_note="")
    with pytest.raises(ValidationError, match="source"):
        cs.release_list(sources=(cs.source("BLS"), cs.source("BLS"), cs.source("EUROSTAT")))


# --- vérification signée ----------------------------------------------------------------------------------------------


def test_the_owner_signs_the_verification_and_the_gate_cannot() -> None:
    doc = verification()
    assert open_envelope(seal(doc, OWNER, "owner-2027", cs.NOW), CalendarVerification, KEYS).document == doc
    with pytest.raises(ValidationError, match="owner-"):
        seal(doc, GATE, "gate-2027", cs.NOW)


def test_a_tampered_verification_is_refused() -> None:
    env = seal(verification(), OWNER, "owner-2027", cs.NOW)
    payload = {**env.payload, "list_sha256": "ef" * 32}
    forged = SignedEnvelope.model_validate({**env.model_dump(mode="python"), "payload": payload})
    with pytest.raises(SignatureError):
        open_envelope(forged, CalendarVerification, KEYS)


def test_the_verification_carries_the_fixed_statement_and_sorted_unique_producers() -> None:
    with pytest.raises(ValidationError):
        verification(statement="Vérifié.")
    for bad in ((), ("EUROSTAT", "BLS"), ("BLS", "BLS")):
        with pytest.raises(ValidationError):
            verification(producers_checked=bad)


def test_signing_or_verifying_refuses_a_future_or_stale_verification() -> None:
    assert timedelta(hours=24) == MAX_CALENDAR_VERIFICATION_AGE
    check_applicable(verification(), cs.NOW)
    check_applicable(verification(verified_at=cs.NOW - timedelta(hours=24)), cs.NOW)
    with pytest.raises(DocumentRefusedError, match="avenir"):
        check_applicable(verification(verified_at=cs.NOW + timedelta(seconds=1)), cs.NOW)
    with pytest.raises(DocumentRefusedError, match="24"):
        check_applicable(verification(verified_at=cs.NOW - timedelta(hours=24, seconds=1)), cs.NOW)
