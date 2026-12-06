"""Configuration commune des tests.

- Réseau coupé par défaut (pytest-socket), sauf la boucle locale.
- Les tests marqués demo exigent --demo-account=xm-demo-... et Windows ; ils ne tournent jamais en CI.
- Aucun test ne peut viser un compte réel.
- Tout échec est conservé en JSON expurgé dans test-artifacts/failures/ (tests/failure_capture.py).
"""

from __future__ import annotations

import sys

import pytest

from tests.failure_capture import pytest_runtest_makereport  # noqa: F401 - conservation des échecs
from tests.pg_support import pg_db, streams  # noqa: F401 - base PostgreSQL jetable, flux fichier ou PostgreSQL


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
