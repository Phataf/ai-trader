"""Configuration commune des tests.

- Réseau coupé par défaut, sauf la boucle locale : pytest-socket bloque ``connect`` ; le garde complémentaire ci-dessous
  bloque la résolution de noms, ``connect_ex`` et ``sendto`` hors de la boucle locale.
- Les tests marqués demo exigent --demo-account=xm-demo-... et Windows ; ils ne tournent jamais en CI.
- Aucun test ne peut viser un compte réel.
- Tout échec est conservé en JSON expurgé dans test-artifacts/failures/ (tests/failure_capture.py).
- TRADERIA_TEST_PG_REQUIRED=1 (CI) : un test d'intégration ignoré, ou aucun test d'intégration exécuté, fait
  échouer la session ; le contrôle PostgreSQL ne peut pas passer en silence sans base.
- La configuration des journaux est rendue après chaque test : sinon le suivant écrit dans un flux déjà fermé, et le
  résultat dépend de la sélection des tests.
- TRADERIA_TEST_PG_LOCAL=1 : seule façon d'employer la base du poste, sur créneau accordé (tests/pg_support.py).
- Une seule session PostgreSQL à la fois par serveur, tous worktrees confondus : la seconde s'arrête avant son premier
  test, code de sortie 1.
"""

from __future__ import annotations

import ipaddress
import os
import socket
import sys
from collections.abc import Callable, Iterator
from typing import Any, Final

import pytest
import structlog

from tests.failure_capture import pytest_runtest_makereport  # noqa: F401 - conservation des échecs
from tests.pg_support import (  # noqa: F401 - base PostgreSQL jetable, flux fichier ou PostgreSQL
    ServerBusyError,
    claim_server,
    pg_db,
    release_server,
    streams,
)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--demo-account", default=None, help="account_ref du compte de DÉMO (VPS uniquement)")


def pytest_configure(config: pytest.Config) -> None:
    demo = config.getoption("--demo-account")
    if demo is not None and not str(demo).startswith("xm-demo-"):
        raise pytest.UsageError("les tests en direct ne visent qu'un compte de démo (xm-demo-...)")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    demo = config.getoption("--demo-account")
    for item in items:
        if "demo" in item.keywords and not demo:
            item.add_marker(pytest.mark.skip(reason="test en démo : --demo-account requis (VPS uniquement)"))
        if ("windows" in item.keywords or "demo" in item.keywords) and sys.platform != "win32":
            item.add_marker(pytest.mark.skip(reason="Windows uniquement"))


@pytest.fixture(autouse=True)
def _logging_left_as_found() -> Iterator[None]:
    before = structlog.get_config() if structlog.is_configured() else None
    yield
    structlog.contextvars.clear_contextvars()
    structlog.reset_defaults()
    if before is not None:
        structlog.configure(**before)


# --- garde réseau complémentaire --------------------------------------------------------------------------------------
# pytest-socket, avec --allow-hosts, ne bloque que ``socket.connect`` hors de la boucle locale. Ce garde ferme le
# reste : résolution d'un nom (getaddrinfo, gethostbyname, gethostbyname_ex, gethostbyaddr), ``connect_ex`` et envoi
# sans connexion (sendto) hors de la boucle locale. « localhost », 127.0.0.0/8 et ::1 restent résolus et joignables
# (PostgreSQL en CI, gardien local). Mêmes échappatoires que pytest-socket (son marqueur, sa fixture et son option qui
# rouvrent le réseau) ; aucun test ni la CI ne s'en sert (tests/unit/test_models_no_network.py).

LOOPBACK_NAMES: Final = frozenset({"localhost", "localhost.", "ip6-localhost"})


class NetworkGuardError(RuntimeError):
    """Accès réseau hors de la boucle locale pendant un test. ``RuntimeError`` : il traverse les ``except OSError``."""

    def __init__(self, action: str, target: object) -> None:
        super().__init__(f"accès réseau refusé pendant les tests : {action} vers {target!r} (boucle locale seulement)")


def is_loopback(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    if host.lower() in LOOPBACK_NAMES:
        return True
    try:
        address = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    mapped = address.ipv4_mapped if isinstance(address, ipaddress.IPv6Address) else None
    return address.is_loopback or (mapped is not None and mapped.is_loopback)


def _is_address(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    try:
        ipaddress.ip_address(str(host).split("%", 1)[0])
    except ValueError:
        return False
    return isinstance(host, str)


def _destination_allowed(sock: socket.socket, address: object) -> bool:
    if sock.family not in (socket.AF_INET, socket.AF_INET6):
        return True  # socket Unix (--allow-unix-socket) ou famille sans réseau
    return isinstance(address, tuple) and len(address) > 0 and is_loopback(address[0])


def _loopback_only(action: str, original: Callable[..., Any]) -> Callable[..., Any]:
    def guarded(host: object, *args: Any, **kwargs: Any) -> Any:
        # une adresse littérale se lit sans DNS (``connect`` la refuse ensuite hors de la boucle locale), sauf la
        # résolution inverse ; None : adresse locale de getaddrinfo
        literal = action != "gethostbyaddr" and (_is_address(host) or (host is None and action == "getaddrinfo"))
        if not (is_loopback(host) or literal):
            raise NetworkGuardError(action, host)
        return original(host, *args, **kwargs)

    return guarded


@pytest.fixture(autouse=True)
def _network_guard(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if (
        request.node.get_closest_marker("enable_socket") is not None
        or "socket_enabled" in request.fixturenames
        or request.config.getoption("--force-enable-socket")
    ):
        return
    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "gethostbyaddr"):
        monkeypatch.setattr(socket, name, _loopback_only(name, getattr(socket, name)))
    true_connect_ex = socket.socket.connect_ex
    true_sendto = socket.socket.sendto

    def connect_ex(sock: socket.socket, address: Any) -> int:
        if not _destination_allowed(sock, address):
            raise NetworkGuardError("connect_ex", address)
        return true_connect_ex(sock, address)

    def sendto(sock: socket.socket, data: Any, *args: Any) -> int:
        if not _destination_allowed(sock, args[-1] if args else None):
            raise NetworkGuardError("sendto", args[-1] if args else None)
        return true_sendto(sock, data, *args)

    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket.socket, "sendto", sendto)


def pytest_collection_finish(session: pytest.Session) -> None:
    """Après la sélection finale (``-m``, ``-k``) : un test d'intégration retenu prend le serveur, ou tout s'arrête."""
    if session.config.option.collectonly or not any("integration" in item.keywords for item in session.items):
        return
    session.config.add_cleanup(release_server)
    try:
        claim_server()
    except ServerBusyError as busy:
        pytest.exit(str(busy), returncode=pytest.ExitCode.TESTS_FAILED)


_PG_REQUIRED = os.environ.get("TRADERIA_TEST_PG_REQUIRED") == "1"
_integration = {"passed": 0, "skipped": 0}


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    if not _PG_REQUIRED or "integration" not in report.keywords:
        return
    if report.skipped:
        _integration["skipped"] += 1
    elif report.when == "call" and report.passed:
        _integration["passed"] += 1


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if not _PG_REQUIRED or session.config.option.collectonly:
        return
    if _integration["skipped"] or not _integration["passed"]:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
        reporter = session.config.pluginmanager.get_plugin("terminalreporter")
        if reporter is not None:
            reporter.write_line(
                "ÉCHEC : PostgreSQL exigé (TRADERIA_TEST_PG_REQUIRED=1) mais "
                f"{_integration['skipped']} test(s) d'intégration ignoré(s), {_integration['passed']} réussi(s)",
                red=True,
            )
