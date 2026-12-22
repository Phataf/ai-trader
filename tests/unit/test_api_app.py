"""API de lecture (jalon 4.2) : refus d'accès et non-divulgation, sans réseau (client ASGI en mémoire).

Routes ``GET`` seulement ; toute autre méthode refusée sur tout chemin ; hôte de boucle locale seulement ; aucune
origine étrangère ; aucun en-tête CORS ; aucun cache ; aucune erreur ni aucun journal ne cite un numéro de compte, un
serveur ou un secret.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import BaseModel

from tests.unit.test_api_read import NOW, FakeRepository, _snapshot, assembler
from traderia.api import read as r
from traderia.api.app import API_PREFIX, SECURITY_HEADERS, create_app
from traderia.api.schemas import (
    RESPONSE_MODELS,
    AccountsResponse,
    AccountUnitsResponse,
    EnvironmentResponse,
    ExploratoryResultsResponse,
    IncidentsResponse,
    IntegrityResponse,
    MandatesResponse,
    ObservationResponse,
    RiskResponse,
    ServiceSessionsResponse,
    ServicesResponse,
    SimulationChainResponse,
    SimulationsResponse,
)
from traderia.observability.logging import configure_logging

pytestmark = pytest.mark.unit

BASE = "http://127.0.0.1:8765"
ROUTES = (
    "environment",
    "services",
    "integrity",
    "accounts",
    "mandates",
    "risk",
    "simulations",
    "observation",
    "simulation-chain",
    "exploratory-results",
    "incidents",
    "account-units",
    "service-sessions",
)
FORBIDDEN_TEXT = ("87654321", "Broker-Demo", "hunter2-secret", '"login"', '"server"', '"password"', '"leverage"')


def client(repo: FakeRepository | None = None, **kwargs: Any) -> TestClient:
    return TestClient(
        create_app(assembler(repo or FakeRepository()), **kwargs), base_url=BASE, raise_server_exceptions=False
    )


@pytest.fixture
def logs() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    configure_logging(stream=stream, service="test-api", level="DEBUG")
    yield stream


def test_every_route_is_a_read_under_the_versioned_prefix() -> None:
    app = create_app(assembler(FakeRepository()))
    routes = [route for route in app.routes if isinstance(route, APIRoute)]
    assert {route.path for route in routes} == {f"{API_PREFIX}/{name}" for name in ROUTES}
    for route in routes:
        assert route.methods is not None
        assert route.methods <= {"GET", "HEAD"}, route.path


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE"])
@pytest.mark.parametrize("path", [*(f"{API_PREFIX}/{name}" for name in ROUTES), "/api/v1/orders", "/anything"])
def test_mutating_methods_are_refused_everywhere(method: str, path: str) -> None:
    response = client().request(method, path)
    assert response.status_code == 405
    assert response.json() == {"error": "method_not_allowed"}


def test_no_docs_no_openapi_no_other_path() -> None:
    c = client()
    for path in ("/docs", "/redoc", "/openapi.json", "/api/v1", "/api/v2/services", "/"):
        response = c.get(path)
        assert response.status_code == 404
        assert response.json() == {"error": "not_found"}


@pytest.mark.parametrize("name", ROUTES)
def test_security_headers_and_no_cors_on_success(name: str) -> None:
    response = client().get(f"{API_PREFIX}/{name}", headers={"Origin": "http://127.0.0.1:5173"})
    assert response.status_code == 200
    for header, value in SECURITY_HEADERS.items():
        assert response.headers[header] == value
    assert not [h for h in response.headers if h.lower().startswith("access-control-")]
    assert response.json()["meta"]["read_only"] is True


def test_security_headers_on_refusals_too() -> None:
    c = client()
    for response in (
        c.delete(f"{API_PREFIX}/services"),
        c.get("/nope"),
        c.get(f"{API_PREFIX}/services", headers={"Origin": "https://evil.example"}),
    ):
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert not [h for h in response.headers if h.lower().startswith("access-control-")]


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Origin": "http://127.0.0.1:9999"},
        {"Origin": "null"},
        {"Sec-Fetch-Site": "cross-site"},
    ],
)
def test_foreign_origins_are_refused(headers: dict[str, str]) -> None:
    response = client().get(f"{API_PREFIX}/services", headers=headers)
    assert response.status_code == 403
    assert response.json() == {"error": "forbidden_origin"}


@pytest.mark.parametrize("host", ["evil.example", "192.168.1.20:8765", "127.0.0.1.evil.example", ""])
def test_foreign_host_headers_are_refused(host: str) -> None:
    response = client().get(f"{API_PREFIX}/services", headers={"Host": host})
    assert response.status_code == 400


@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:8765", "[::1]:8765"])
def test_loopback_host_headers_are_accepted(host: str) -> None:
    assert client().get(f"{API_PREFIX}/services", headers={"Host": host}).status_code == 200


def test_unexpected_error_leaks_nothing(logs: io.StringIO) -> None:
    secret = RuntimeError("password=hunter2-secret login 87654321 server Broker-Demo 7")
    response = client(FakeRepository(env=secret)).get(f"{API_PREFIX}/services")
    assert response.status_code == 500
    assert response.json() == {"error": "internal"}
    for text in (response.text, logs.getvalue()):
        for forbidden in FORBIDDEN_TEXT:
            assert forbidden not in text
    assert "api_internal_error" in logs.getvalue()


def test_database_error_text_never_reaches_response_or_log(logs: io.StringIO) -> None:
    failing = r.ReadUnavailableError("OperationalError", "28P01")
    repo = FakeRepository(env=failing, service_rows=failing, snapshots=failing, queue_rows=failing)
    c = client(repo)
    for name in ROUTES:
        response = c.get(f"{API_PREFIX}/{name}")
        assert response.status_code == 200
        assert response.json()["meta"]["database"] == "UNAVAILABLE"
    assert "28P01" in logs.getvalue()  # le code SQLSTATE seul, pour le diagnostic


def test_responses_never_contain_account_number_server_or_secret() -> None:
    repo = FakeRepository(
        service_rows=[r.ServiceRow("tia_exec", "running", NOW, 1)],
        snapshots=[_snapshot("xm-demo-a"), _snapshot("xm-demo-b", balance=None)],
        clocks=[r.ClockRow("xm-demo-a", NOW, 7200)],
    )
    c = client(repo)
    for name in ROUTES:
        text = c.get(f"{API_PREFIX}/{name}").text
        for forbidden in FORBIDDEN_TEXT:
            assert forbidden not in text, (name, forbidden)


def _property_names(schema: Any) -> Iterator[str]:
    if isinstance(schema, dict):
        for key, value in schema.items():
            if key == "properties" and isinstance(value, dict):
                yield from value
            yield from _property_names(value)
    elif isinstance(schema, list):
        for item in schema:
            yield from _property_names(item)


def test_no_response_schema_has_a_field_for_an_account_number_server_or_secret() -> None:
    forbidden = {"login", "server", "password", "secret", "token", "secret_ref", "terminal_path", "detail", "body_json"}
    for model in RESPONSE_MODELS:
        names = set(_property_names(model.model_json_schema(mode="serialization")))
        assert not names & forbidden, (model.__name__, names & forbidden)


def test_amounts_travel_as_exact_decimal_strings() -> None:
    body = client(FakeRepository(snapshots=[_snapshot("xm-demo-a")])).get(f"{API_PREFIX}/accounts").json()
    snapshot = body["accounts"][0]["snapshot"]
    assert snapshot["balance"] == "100.00"
    assert isinstance(snapshot["equity"], str)
    assert json.dumps(body).count('"balance": "100.00"') == 1


# --- schémas publiés (schemas/api/, générés par scripts/export_schemas.py) ---------------------------------------

SCHEMAS = Path(__file__).resolve().parents[2] / "schemas" / "api"


@pytest.mark.parametrize("model", RESPONSE_MODELS, ids=lambda m: m.__name__)
def test_published_api_schemas_are_fresh(model: type[BaseModel]) -> None:
    path = SCHEMAS / f"{model.__name__}.schema.json"
    assert path.exists(), f"schéma manquant : lancez python scripts/export_schemas.py ({path.name})"
    published = json.loads(path.read_text(encoding="utf-8"))
    assert published == model.model_json_schema(mode="serialization"), "schéma périmé : relancez export_schemas.py"


def test_no_stale_api_schema_survives() -> None:
    expected = {f"{m.__name__}.schema.json" for m in RESPONSE_MODELS}
    assert {p.name for p in SCHEMAS.glob("*.schema.json")} == expected


@pytest.mark.parametrize(
    ("name", "model"),
    [
        ("environment", "EnvironmentResponse"),
        ("services", "ServicesResponse"),
        ("integrity", "IntegrityResponse"),
        ("accounts", "AccountsResponse"),
        ("mandates", "MandatesResponse"),
        ("risk", "RiskResponse"),
        ("simulations", "SimulationsResponse"),
        ("observation", "ObservationResponse"),
        ("simulation-chain", "SimulationChainResponse"),
        ("exploratory-results", "ExploratoryResultsResponse"),
        ("incidents", "IncidentsResponse"),
        ("account-units", "AccountUnitsResponse"),
        ("service-sessions", "ServiceSessionsResponse"),
    ],
)
def test_responses_carry_exactly_the_published_fields(name: str, model: str) -> None:
    """Chaque champ du schéma est présent dans la réponse (aucun champ omis, donc aucun « absent » lu comme zéro)."""
    schema = json.loads((SCHEMAS / f"{model}.schema.json").read_text(encoding="utf-8"))
    body = client(FakeRepository(snapshots=[_snapshot("xm-demo-a")])).get(f"{API_PREFIX}/{name}").json()
    assert set(body) == set(schema["required"]) == set(schema["properties"])


def test_ui_stub_sample_matches_the_real_response_models() -> None:
    """Les réponses factices de l'API servies au contrôle navigateur (ui/scripts/api-sample.json) respectent les
    modèles réels : le contrôle du mode opérationnel ne teste pas une forme inventée. Provenance SIMULATED seulement."""
    sample_path = Path(__file__).resolve().parents[2] / "ui" / "scripts" / "api-sample.json"
    sample = json.loads(sample_path.read_text(encoding="utf-8"))
    models: dict[str, type[BaseModel]] = {
        "environment": EnvironmentResponse,
        "services": ServicesResponse,
        "integrity": IntegrityResponse,
        "accounts": AccountsResponse,
        "mandates": MandatesResponse,
        "risk": RiskResponse,
        "simulations": SimulationsResponse,
        "observation": ObservationResponse,
        "simulation-chain": SimulationChainResponse,
        "exploratory-results": ExploratoryResultsResponse,
        "incidents": IncidentsResponse,
        "account-units": AccountUnitsResponse,
        "service-sessions": ServiceSessionsResponse,
    }
    assert set(sample) - {"_comment"} == set(models)
    for name, model in models.items():
        model.model_validate(sample[name])
    text = sample_path.read_text(encoding="utf-8")
    origins = set(re.findall(r'"(?:expected_)?data_origin": (null|"[A-Z_]+")', text))
    assert origins <= {"null", '"SIMULATED"'}, origins
    assert not any(word in text for word in FORBIDDEN_TEXT)
