"""Contrats d'exploitation du jalon 1.9 : ``ServiceHealth`` et ``OpsHealthReport``. Tests d'abord.

Liste fermée des services, états fermés, absence = UNKNOWN, aucun texte libre, aucune provenance de marché, horloge
« non qualifiée » par défaut (D3).
"""

from __future__ import annotations

import json
import typing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from pydantic import ValidationError

from traderia.core.contracts import DRAFT_V0, FROZEN_V1, ClockCheck, OpsHealthReport, ServiceHealth, ServiceState
from traderia.core.contracts.ops import OPS_SERVICES
from traderia.storage.db.roles import ALL_SERVICE_ROLES

pytestmark = pytest.mark.contract

ROOT = Path(__file__).resolve().parents[2]
AT = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)


def health(service: str, state: ServiceState = ServiceState.OK, beat: datetime | None = AT) -> ServiceHealth:
    return ServiceHealth(service=service, state=state, last_beat_utc=beat)


def all_unknown() -> tuple[ServiceHealth, ...]:
    return tuple(health(s, ServiceState.UNKNOWN, None) for s in OPS_SERVICES)


def test_closed_lists() -> None:
    assert {s.value for s in ServiceState} == {"STARTING", "OK", "DEGRADED", "STOPPED", "UNKNOWN"}
    assert {c.value for c in ClockCheck} == {"UNQUALIFIED", "ACTIVE"}


def test_service_list_is_every_service_role_but_the_read_only_ui() -> None:
    assert set(OPS_SERVICES) == set(ALL_SERVICE_ROLES) - {"tia_ui"}
    assert list(OPS_SERVICES) == sorted(set(OPS_SERVICES))


def test_unknown_service_is_refused() -> None:
    with pytest.raises(ValidationError):
        health("tia_ui")
    with pytest.raises(ValidationError):
        health("tia_nobody")


@pytest.mark.parametrize("state", [s for s in ServiceState if s is not ServiceState.UNKNOWN])
def test_a_known_state_requires_a_beat(state: ServiceState) -> None:
    assert health("tia_exec", state, AT).last_beat_utc == AT
    with pytest.raises(ValidationError, match="UNKNOWN"):
        health("tia_exec", state, None)


def test_unknown_state_carries_no_beat() -> None:
    assert health("tia_exec", ServiceState.UNKNOWN, None).last_beat_utc is None
    with pytest.raises(ValidationError, match="UNKNOWN"):
        health("tia_exec", ServiceState.UNKNOWN, AT)


def test_optional_fields_wait_for_the_migration() -> None:
    h = health("tia_ops")
    assert h.state_since_utc is None and h.instance_id is None
    later = ServiceHealth(
        service="tia_ops",
        state=ServiceState.OK,
        last_beat_utc=AT,
        state_since_utc=AT - timedelta(minutes=5),
        instance_id=UUID("01938a4e-0000-7000-8000-000000000001"),
    )
    assert later.instance_id is not None


def test_naive_time_is_refused() -> None:
    with pytest.raises(ValidationError):
        health("tia_exec", ServiceState.OK, datetime(2026, 12, 16, 13, 0))  # noqa: DTZ001 - cas refusé exprès


def test_no_free_text_and_no_market_provenance() -> None:
    for model in (ServiceHealth, OpsHealthReport):
        hints = typing.get_type_hints(model, include_extras=True)
        assert "data_origin" not in model.model_fields
        assert "detail" not in model.model_fields
        for name, hint in hints.items():
            if name == "service":
                continue
            assert hint is not str, f"{model.__name__}.{name} : texte libre"
    with pytest.raises(ValidationError):
        ServiceHealth.model_validate({"service": "tia_exec", "state": "OK", "last_beat_utc": AT, "detail": "x"})


def test_report_has_one_entry_per_service_in_order() -> None:
    report = OpsHealthReport(
        generated_at_utc=AT, degraded_after_seconds=30, stopped_after_seconds=60, services=all_unknown()
    )
    assert [h.service for h in report.services] == list(OPS_SERVICES)
    with pytest.raises(ValidationError, match="service"):
        OpsHealthReport(
            generated_at_utc=AT, degraded_after_seconds=30, stopped_after_seconds=60, services=all_unknown()[1:]
        )
    with pytest.raises(ValidationError, match="service"):
        OpsHealthReport(
            generated_at_utc=AT,
            degraded_after_seconds=30,
            stopped_after_seconds=60,
            services=tuple(reversed(all_unknown())),
        )
    twice = (*all_unknown(), all_unknown()[0])
    with pytest.raises(ValidationError, match="service"):
        OpsHealthReport(generated_at_utc=AT, degraded_after_seconds=30, stopped_after_seconds=60, services=twice)


def test_clock_check_is_unqualified_by_default() -> None:
    report = OpsHealthReport(
        generated_at_utc=AT, degraded_after_seconds=30, stopped_after_seconds=60, services=all_unknown()
    )
    assert report.clock_check is ClockCheck.UNQUALIFIED
    assert OpsHealthReport.model_fields["clock_check"].default is ClockCheck.UNQUALIFIED


@pytest.mark.parametrize(("degraded", "stopped"), [(0, 60), (30, 30), (60, 30), (-1, 60), (30, 0)])
def test_thresholds_are_positive_and_ordered(degraded: int, stopped: int) -> None:
    with pytest.raises(ValidationError):
        OpsHealthReport(
            generated_at_utc=AT, degraded_after_seconds=degraded, stopped_after_seconds=stopped, services=all_unknown()
        )


def test_contracts_are_drafts_with_version_one_and_exported() -> None:
    assert ServiceHealth in DRAFT_V0 and OpsHealthReport in DRAFT_V0
    assert ServiceHealth not in FROZEN_V1 and OpsHealthReport not in FROZEN_V1
    assert ServiceHealth.CONTRACT_VERSION == 1 and OpsHealthReport.CONTRACT_VERSION == 1
    for model in (ServiceHealth, OpsHealthReport):
        exported = json.loads((ROOT / "schemas" / f"{model.__name__}.schema.json").read_text(encoding="utf-8"))
        assert exported == model.model_json_schema(mode="validation")


def test_docstring_states_why_there_is_no_data_origin() -> None:
    assert ServiceHealth.__doc__ is not None and "data_origin" in ServiceHealth.__doc__
