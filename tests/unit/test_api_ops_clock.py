"""API d'exploitation du jalon 1.9 : un battement daté du futur signale une horloge douteuse. Tests d'abord.

Au-delà de 60 s dans le futur, le service est UNKNOWN (``test_api_ops.py``) et un avertissement est journalisé, sans
valeur sensible : le nom du compte de service et l'avance en secondes seulement, jamais l'instant lu.
"""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from datetime import timedelta

import pytest

from tests.unit.test_api_read import NOW
from traderia.api import read as r
from traderia.api.ops import HeartbeatSettings, derive_health
from traderia.observability.logging import configure_logging

pytestmark = pytest.mark.unit


@pytest.fixture
def logs() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    configure_logging(stream=stream, service="test-ops", level="DEBUG")
    yield stream


def events(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def beat(service: str, offset_seconds: float) -> r.ServiceRow:
    return r.ServiceRow(
        service=service, status="running", heartbeat_at=NOW + timedelta(seconds=offset_seconds), version=1
    )


def test_future_beat_is_logged_as_a_warning_without_the_instant(logs: io.StringIO) -> None:
    row = beat("tia_exec", 125)
    derive_health((row,), NOW, HeartbeatSettings())
    warnings = [e for e in events(logs) if e.get("event") == "ops_heartbeat_in_future"]
    assert len(warnings) == 1
    (warning,) = warnings
    assert warning["level"] == "warning"
    assert warning["service"] == "tia_exec"
    assert warning["ahead_seconds"] == 125
    text = logs.getvalue()
    assert row.heartbeat_at.isoformat() not in text and str(row.heartbeat_at.year) + "-12-08T10:02" not in text


@pytest.mark.parametrize("offset", [-3600, -5, 0, 30, 60])
def test_no_warning_for_past_or_tolerated_beats(logs: io.StringIO, offset: float) -> None:
    derive_health((beat("tia_ops", offset),), NOW, HeartbeatSettings())
    assert not [e for e in events(logs) if e.get("event") == "ops_heartbeat_in_future"]


def test_one_warning_per_service_in_the_future(logs: io.StringIO) -> None:
    derive_health((beat("tia_exec", 90), beat("tia_ops", 400), beat("tia_lab", 1)), NOW, HeartbeatSettings())
    warned = sorted(str(e["service"]) for e in events(logs) if e.get("event") == "ops_heartbeat_in_future")
    assert warned == ["tia_exec", "tia_ops"]
