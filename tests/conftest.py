"""Configuration commune des tests.

- Réseau coupé par défaut (pytest-socket), sauf la boucle locale.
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

import os
import sys
from collections.abc import Iterator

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
