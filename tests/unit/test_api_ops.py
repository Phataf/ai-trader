"""API d'exploitation du jalon 1.9 : ``GET /api/v1/ops/health``, en lecture seule, sans réseau. Tests d'abord.

États fermés dérivés de ``tia.service_states`` sur l'horloge injectée ; un service absent ou illisible est UNKNOWN ;
le texte libre ``detail`` n'est jamais lu ; l'horloge reste « non qualifiée » tant qu'un réglage explicite ne dit pas
le contraire (D3).
"""

from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from tests.unit.test_api_read import NOW, FakeRepository, assembler
from traderia.api import read as r
from traderia.api.app import API_PREFIX, SECURITY_HEADERS, create_app
from traderia.api.ops import (
    DEFAULT_HEARTBEAT_PATH,
    HeartbeatSettings,
    OpsHealth,
    derive_health,
    load_heartbeat_settings,
)
from traderia.config.loading import ConfigError
from traderia.core.contracts import ClockCheck, OpsHealthReport, ServiceState
from traderia.core.contracts.ops import OPS_SERVICES
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
BASE = "http://127.0.0.1:8765"
OPS_PATH = f"{API_PREFIX}/ops/health"


def row(service: str, status: str, age_seconds: float) -> r.ServiceRow:
    return r.ServiceRow(service=service, status=status, heartbeat_at=NOW - timedelta(seconds=age_seconds), version=3)


def by_service(report: OpsHealthReport) -> dict[str, ServiceState]:
    return {h.service: h.state for h in report.services}


# --- réglages ------------------------------------------------------------------------------------------------------


def test_default_settings_keep_the_clock_unqualified() -> None:
    s = HeartbeatSettings()
    assert (s.degraded_after_seconds, s.stopped_after_seconds, s.clock_check) == (30, 60, ClockCheck.UNQUALIFIED)


def test_missing_file_gives_the_defaults(tmp_path: Path) -> None:
    assert load_heartbeat_settings(tmp_path / "absent.yaml") == HeartbeatSettings()


def test_shipped_file_is_the_default_and_unqualified() -> None:
    assert Path("config/ops/heartbeat.yaml") == DEFAULT_HEARTBEAT_PATH
    shipped = load_heartbeat_settings(ROOT / DEFAULT_HEARTBEAT_PATH)
    assert shipped == HeartbeatSettings()
    assert shipped.clock_check is ClockCheck.UNQUALIFIED


def test_active_only_when_the_file_says_so(tmp_path: Path) -> None:
    path = tmp_path / "heartbeat.yaml"
    path.write_text("degraded_after_seconds: 30\nstopped_after_seconds: 60\nclock_check: ACTIVE\n", encoding="utf-8")
    assert load_heartbeat_settings(path).clock_check is ClockCheck.ACTIVE


@pytest.mark.parametrize(
    "content",
    [
        "degraded_after_seconds: 30\nstopped_after_seconds: 60\n",  # clock_check manquant
        "degraded_after_seconds: 30\nstopped_after_seconds: 60\nclock_check: UNQUALIFIED\nextra: 1\n",
        "degraded_after_seconds: true\nstopped_after_seconds: 60\nclock_check: UNQUALIFIED\n",
        "degraded_after_seconds: 30.5\nstopped_after_seconds: 60\nclock_check: UNQUALIFIED\n",
        "degraded_after_seconds: 60\nstopped_after_seconds: 60\nclock_check: UNQUALIFIED\n",
        "degraded_after_seconds: 5\nstopped_after_seconds: 60\nclock_check: UNQUALIFIED\n",
        "degraded_after_seconds: 30\nstopped_after_seconds: 7200\nclock_check: UNQUALIFIED\n",
        "degraded_after_seconds: 30\nstopped_after_seconds: 60\nclock_check: active\n",
        "degraded_after_seconds: 30\nstopped_after_seconds: 60\nclock_check: true\n",
        "- 30\n",
    ],
)
def test_invalid_file_refuses_to_start(tmp_path: Path, content: str) -> None:
    path = tmp_path / "heartbeat.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_heartbeat_settings(path)


def test_no_code_path_sets_active_by_itself() -> None:
    """Seul le fichier de réglages, lu tel quel, peut donner ACTIVE : aucune autre référence dans le code."""
    package = ROOT / "src" / "traderia" / "api" / "ops"
    offenders: list[str] = []
    for source in sorted(package.rglob("*.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "ACTIVE":
                offenders.append(f"{source.name}:{node.lineno}")
            if isinstance(node, ast.Constant) and node.value == "ACTIVE":
                offenders.append(f"{source.name}:{node.lineno}")
    assert offenders == []


# --- dérivation ----------------------------------------------------------------------------------------------------


def test_absent_services_are_unknown_without_beat() -> None:
    report = derive_health((), NOW, HeartbeatSettings())
    assert [h.service for h in report.services] == list(OPS_SERVICES)
    assert all(h.state is ServiceState.UNKNOWN and h.last_beat_utc is None for h in report.services)
    assert report.generated_at_utc == NOW and report.clock_check is ClockCheck.UNQUALIFIED


def test_unreadable_table_makes_every_service_unknown() -> None:
    report = derive_health(None, NOW, HeartbeatSettings())
    assert set(by_service(report).values()) == {ServiceState.UNKNOWN}


@pytest.mark.parametrize(
    ("status", "age", "expected"),
    [
        ("running", 5, ServiceState.OK),
        ("OK", 5, ServiceState.OK),
        ("starting", 5, ServiceState.STARTING),
        ("degraded", 5, ServiceState.DEGRADED),
        ("stopped", 5, ServiceState.STOPPED),
        ("running", 29, ServiceState.OK),
        ("running", 30, ServiceState.DEGRADED),
        ("starting", 45, ServiceState.DEGRADED),
        ("running", 60, ServiceState.STOPPED),
        ("degraded", 3600, ServiceState.STOPPED),
        ("stopped", 45, ServiceState.STOPPED),
        ("bricolé", 5, ServiceState.UNKNOWN),
        ("", 5, ServiceState.UNKNOWN),
        ("running", -30, ServiceState.OK),  # léger décalage d'horloge toléré
        ("running", -61, ServiceState.UNKNOWN),  # battement dans le futur : rien n'est démontré
    ],
)
def test_state_derivation(status: str, age: float, expected: ServiceState) -> None:
    report = derive_health((row("tia_exec", status, age),), NOW, HeartbeatSettings())
    h = next(h for h in report.services if h.service == "tia_exec")
    assert h.state is expected
    assert (h.last_beat_utc is None) is (expected is ServiceState.UNKNOWN)


def test_rows_for_unlisted_roles_are_ignored() -> None:
    report = derive_health((row("tia_ui", "running", 1), row("tia_other", "running", 1)), NOW, HeartbeatSettings())
    assert set(by_service(report)) == set(OPS_SERVICES)
    assert set(by_service(report).values()) == {ServiceState.UNKNOWN}


def test_thresholds_come_from_the_settings() -> None:
    settings = HeartbeatSettings(degraded_after_seconds=120, stopped_after_seconds=600)
    report = derive_health((row("tia_ops", "running", 100),), NOW, settings)
    assert by_service(report)["tia_ops"] is ServiceState.OK
    assert (report.degraded_after_seconds, report.stopped_after_seconds) == (120, 600)


def test_service_reads_through_the_repository_on_the_injected_clock() -> None:
    clock = FixedClock(NOW)
    repo = FakeRepository(service_rows=(row("tia_control", "running", 10),))
    ops = OpsHealth(repo, clock, HeartbeatSettings())
    assert by_service(ops.health())["tia_control"] is ServiceState.OK
    clock.advance(55)
    assert by_service(ops.health())["tia_control"] is ServiceState.STOPPED


def test_read_failure_is_unknown_not_an_error() -> None:
    repo = FakeRepository(service_rows=r.ReadError("unavailable", "08006"))
    report = OpsHealth(repo, FixedClock(NOW), HeartbeatSettings()).health()
    assert set(by_service(report).values()) == {ServiceState.UNKNOWN}


# --- route ---------------------------------------------------------------------------------------------------------


def ops_client(repo: FakeRepository) -> TestClient:
    app = create_app(assembler(repo), ops=OpsHealth(repo, FixedClock(NOW), HeartbeatSettings()))
    return TestClient(app, base_url=BASE, raise_server_exceptions=False)


def test_route_exists_only_when_wired() -> None:
    plain = create_app(assembler(FakeRepository()))
    assert OPS_PATH not in {route.path for route in plain.routes if isinstance(route, APIRoute)}
    wired = create_app(
        assembler(FakeRepository()), ops=OpsHealth(FakeRepository(), FixedClock(NOW), HeartbeatSettings())
    )
    routes = [route for route in wired.routes if isinstance(route, APIRoute)]
    assert OPS_PATH in {route.path for route in routes}
    assert all(route.methods is not None and route.methods <= {"GET", "HEAD"} for route in routes)


def test_get_returns_the_contract_with_security_headers() -> None:
    response = ops_client(FakeRepository(service_rows=(row("tia_exec", "running", 3),))).get(OPS_PATH)
    assert response.status_code == 200
    for name, value in SECURITY_HEADERS.items():
        assert response.headers[name] == value
    assert "access-control-allow-origin" not in response.headers
    report = OpsHealthReport.model_validate(response.json())
    assert by_service(report)["tia_exec"] is ServiceState.OK
    assert report.clock_check is ClockCheck.UNQUALIFIED
    assert "detail" not in response.text


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_writes_are_refused_on_the_ops_route(method: str) -> None:
    response = ops_client(FakeRepository()).request(method, OPS_PATH)
    assert response.status_code == 405


def test_foreign_host_is_refused_on_the_ops_route() -> None:
    response = ops_client(FakeRepository()).get(OPS_PATH, headers={"host": "evil.example"})
    assert response.status_code == 400


def test_read_query_never_selects_detail() -> None:
    source = (ROOT / "src" / "traderia" / "api" / "read.py").read_text(encoding="utf-8")
    assert "SELECT service, status, heartbeat_at, version FROM tia.service_states" in source
    assert "detail" not in source.split("FROM tia.service_states")[0].rsplit("SELECT", 1)[1]
