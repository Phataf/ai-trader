"""Conservation automatique des échecs de tests (anomalie « échec intermittent » du jalon 1.1).

Chaque échec (préparation, exécution ou nettoyage) écrit un fichier JSON dans ``test-artifacts/failures/`` (ou
``$TRADERIA_TEST_ARTIFACTS``) : nom du test, trace, graine et exemple Hypothesis, environnement, processus, chaîne
d'exceptions (verrous de fichier, ``PermissionError`` et code Windows), sorties capturées. Tout le texte passe par
le filtre de rédaction des journaux : aucun secret, même factice, n'est conservé en clair. La CI publie ce répertoire
en artefact quand un job échoue.
"""

from __future__ import annotations

import json
import os
import platform
import re
import sys
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from traderia.observability.logging import scrub_text

_REPRODUCE = re.compile(r"@(?:reproduce_failure|seed)\([^)]*\)")
_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")
_CI_KEYS = ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT", "GITHUB_JOB", "GITHUB_SHA", "RUNNER_OS", "PYTEST_XDIST_WORKER")


def artifacts_dir(config: pytest.Config) -> Path:
    configured = os.environ.get("TRADERIA_TEST_ARTIFACTS")
    return Path(configured) if configured else Path(config.rootpath) / "test-artifacts" / "failures"


def exception_chain(excinfo: pytest.ExceptionInfo[BaseException] | None) -> list[dict[str, Any]]:
    chain: list[dict[str, Any]] = []
    current: BaseException | None = excinfo.value if excinfo is not None else None
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        chain.append(
            {
                "type": f"{type(current).__module__}.{type(current).__qualname__}",
                "message": scrub_text(str(current))[:2000],
                "errno": getattr(current, "errno", None),
                "winerror": getattr(current, "winerror", None),
                "filename": scrub_text(str(getattr(current, "filename", "") or "")) or None,
            }
        )
        current = current.__cause__ or current.__context__
    return chain


def environment(config: pytest.Config) -> dict[str, Any]:
    return {
        "platform": platform.platform(),
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "cpu_count": os.cpu_count(),
        "pid": os.getpid(),
        "ppid": os.getppid(),
        "argv": [scrub_text(a) for a in sys.argv],
        "hypothesis_seed_option": config.getoption("hypothesis_seed", default=None),
        "ci": {key: os.environ[key] for key in _CI_KEYS if key in os.environ},
    }


def record_failure(
    item: pytest.Item, report: pytest.TestReport, excinfo: pytest.ExceptionInfo[BaseException] | None
) -> Path:
    longrepr = scrub_text(str(report.longrepr))
    payload = {
        "nodeid": report.nodeid,
        "phase": report.when,
        "outcome": report.outcome,
        "duration_seconds": round(report.duration, 3),
        "recorded_at": datetime.now(UTC).isoformat(),
        "markers": sorted(m.name for m in item.iter_markers()),
        "hypothesis_reproduction": _REPRODUCE.findall(longrepr),
        "exceptions": exception_chain(excinfo),
        "traceback": longrepr[-20000:],
        "captured": {name: scrub_text(content)[-10000:] for name, content in report.sections},
        "environment": environment(item.config),
    }
    directory = artifacts_dir(item.config)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = directory / f"{stamp}-{os.getpid()}-{_SAFE.sub('_', report.nodeid)[-120:]}.json"
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return path


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[None]) -> Generator[None, Any]:
    """Crochet pytest : importé par ``tests/conftest.py``, ou chargé par ``-p tests.failure_capture``."""
    outcome = yield
    report: pytest.TestReport = outcome.get_result()
    if report.failed and not hasattr(report, "wasxfail"):
        record_failure(item, report, call.excinfo)
