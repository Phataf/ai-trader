"""Application FastAPI de lecture (jalon 4.2) : routes ``GET`` seulement, sous ``/api/v1/``.

Sécurité, en plus du rôle ``tia_ui`` en lecture seule :

- **aucune route d'écriture** : toute méthode autre que ``GET`` ou ``HEAD`` est refusée avant le routage (405), sur
  tout chemin ; un test énumère les routes ;
- **hôte contrôlé** : l'en-tête ``Host`` doit nommer l'adresse de boucle locale (ou l'adresse explicitement autorisée
  au lancement), ce qui ferme les attaques par rebond DNS ;
- **aucune origine étrangère** : une requête portant une ``Origin`` hors de la liste locale, ou marquée
  ``Sec-Fetch-Site: cross-site``, est refusée (403) ; l'API n'émet **aucun en-tête CORS** ;
- en-têtes : ``Cache-Control: no-store`` (aucun cache, ni navigateur ni service worker), ``nosniff``,
  ``no-referrer``, ``Content-Security-Policy: default-src 'none'; frame-ancestors 'none'``,
  ``Cross-Origin-Resource-Policy: same-origin`` ;
- **erreurs sans détail** : un code fixe (``ErrorResponse``), jamais le texte d'une exception ; le journal ne garde
  que la classe de l'erreur ;
- ni documentation interactive ni schéma OpenAPI servis : les schémas sont exportés hors ligne (``schemas/api/``).

Jalon 1.9 : la route d'exploitation ``/api/v1/ops/health`` (``OpsHealthReport``) n'est servie que si un ``OpsHealth``
est fourni ; elle obéit aux mêmes règles (lecture seule, hôte local, aucune origine étrangère).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from typing import Final

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from traderia.api.ops import OpsHealth
from traderia.api.schemas import (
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
from traderia.api.views import Assembler
from traderia.core.contracts import OpsHealthReport
from traderia.observability.logging import get_logger

log = get_logger("traderia.api")

API_PREFIX: Final = "/api/v1"
READ_METHODS: Final = frozenset({"GET", "HEAD"})
LOOPBACK_HOSTS: Final = frozenset({"127.0.0.1", "localhost", "::1"})
# Origines de l'interface en local : serveur de développement Vite et prévisualisation du build.
DEFAULT_ALLOWED_ORIGINS: Final = frozenset(
    {
        "http://127.0.0.1:5173",
        "http://localhost:5173",
        "http://127.0.0.1:4173",
        "http://localhost:4173",
    }
)
SECURITY_HEADERS: Final = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; frame-ancestors 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
}


def _error(code: str, status: int) -> JSONResponse:
    return JSONResponse({"error": code}, status_code=status, headers=SECURITY_HEADERS)


def _hostname(host_header: str) -> str:
    """Nom d'hôte sans le port ; ``[::1]:8765`` devient ``::1``."""
    host = host_header.strip().lower()
    if host.startswith("["):
        return host[1 : host.find("]")] if "]" in host else ""
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def create_app(
    assembler: Assembler,
    *,
    allowed_hosts: Iterable[str] = LOOPBACK_HOSTS,
    allowed_origins: Iterable[str] = DEFAULT_ALLOWED_ORIGINS,
    ops: OpsHealth | None = None,
) -> FastAPI:
    hosts = frozenset(h.lower() for h in allowed_hosts)
    origins = frozenset(allowed_origins)
    app = FastAPI(
        title="traderia — API de lecture",
        version="4.2",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if _hostname(request.headers.get("host", "")) not in hosts:
            log.warning("api_refused", reason="host")
            return _error("bad_request", 400)
        if request.method not in READ_METHODS:
            log.warning("api_refused", reason="method", method=request.method[:10])
            return _error("method_not_allowed", 405)
        origin = request.headers.get("origin")
        if (origin is not None and origin not in origins) or request.headers.get("sec-fetch-site") == "cross-site":
            log.warning("api_refused", reason="origin")
            return _error("forbidden_origin", 403)
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 405:
            return _error("method_not_allowed", 405)
        if exc.status_code == 404:
            return _error("not_found", 404)
        return _error("bad_request", 400)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _exc: RequestValidationError) -> JSONResponse:
        return _error("bad_request", 400)

    @app.exception_handler(Exception)
    async def internal_error(_request: Request, exc: Exception) -> JSONResponse:
        log.error("api_internal_error", error=type(exc).__name__)  # jamais le message : il peut citer des valeurs
        return _error("internal", 500)

    @app.get(f"{API_PREFIX}/environment", response_model=EnvironmentResponse)
    def environment() -> EnvironmentResponse:
        return assembler.environment()

    @app.get(f"{API_PREFIX}/services", response_model=ServicesResponse)
    def services() -> ServicesResponse:
        return assembler.services()

    @app.get(f"{API_PREFIX}/integrity", response_model=IntegrityResponse)
    def integrity() -> IntegrityResponse:
        return assembler.integrity()

    @app.get(f"{API_PREFIX}/accounts", response_model=AccountsResponse)
    def accounts() -> AccountsResponse:
        return assembler.accounts()

    @app.get(f"{API_PREFIX}/account-units", response_model=AccountUnitsResponse)
    def account_units() -> AccountUnitsResponse:
        return assembler.account_units()

    @app.get(f"{API_PREFIX}/mandates", response_model=MandatesResponse)
    def mandates() -> MandatesResponse:
        return assembler.mandates()

    @app.get(f"{API_PREFIX}/risk", response_model=RiskResponse)
    def risk() -> RiskResponse:
        return assembler.risk()

    @app.get(f"{API_PREFIX}/simulations", response_model=SimulationsResponse)
    def simulations() -> SimulationsResponse:
        return assembler.simulations()

    @app.get(f"{API_PREFIX}/observation", response_model=ObservationResponse)
    def observation() -> ObservationResponse:
        return assembler.observation()

    @app.get(f"{API_PREFIX}/simulation-chain", response_model=SimulationChainResponse)
    def simulation_chain() -> SimulationChainResponse:
        return assembler.simulation_chain()

    @app.get(f"{API_PREFIX}/exploratory-results", response_model=ExploratoryResultsResponse)
    def exploratory_results() -> ExploratoryResultsResponse:
        return assembler.exploratory_results()

    @app.get(f"{API_PREFIX}/incidents", response_model=IncidentsResponse)
    def incidents() -> IncidentsResponse:
        return assembler.incidents()

    @app.get(f"{API_PREFIX}/service-sessions", response_model=ServiceSessionsResponse)
    def service_sessions() -> ServiceSessionsResponse:
        return assembler.service_sessions()

    if ops is not None:
        health = ops

        @app.get(f"{API_PREFIX}/ops/health", response_model=OpsHealthReport)
        def ops_health() -> OpsHealthReport:
            return health.health()

    return app


__all__ = ["API_PREFIX", "DEFAULT_ALLOWED_ORIGINS", "LOOPBACK_HOSTS", "READ_METHODS", "SECURITY_HEADERS", "create_app"]
