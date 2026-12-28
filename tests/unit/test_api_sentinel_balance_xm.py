"""Solde sentinelle sur la situation réelle : base ``OPERATIONAL``, photographie ``XM_DEMO``.

Essai de garde : il complète ``test_api_sentinel_balance.py``, qui joue les mêmes cas sur une base ``SIMULATION``.
Ici l'étiquette est écrite en clair et le fichier est dans la liste fermée (ADR 0034 §5), car elle est la provenance
en cause. Les montants sont inventés, les objets restent en mémoire et ne sont jamais présentés comme une mesure.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Final

import pytest

from tests.unit.test_api_read import NOW, FakeRepository
from tests.unit.test_api_sentinel_balance import (
    BALANCE,
    EQUITY,
    SentinelInMessageError,
    all_logs,
    assert_no_amount,
    client,
    snapshot,
)
from traderia.api import read as r
from traderia.api.app import API_PREFIX
from traderia.observability.logging import configure_logging

pytestmark = pytest.mark.unit

OPERATIONAL: Final = r.EnvironmentRow("OPERATIONAL", NOW - timedelta(days=3))


def xm_snapshot(*, age: timedelta) -> r.SnapshotRow:
    return replace(snapshot(age=age), data_origin="XM_DEMO")


@pytest.fixture
def structured() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    configure_logging(stream=stream, service="test-sentinel", level="DEBUG")
    yield stream


@pytest.mark.parametrize("age", [timedelta(seconds=20), timedelta(hours=2)], ids=["fresh", "stale"])
def test_xm_base_shows_the_balance_and_never_logs_it(
    age: timedelta, structured: io.StringIO, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    repo = FakeRepository(env=OPERATIONAL, snapshots=[xm_snapshot(age=age)])
    response = client(repo).get(f"{API_PREFIX}/accounts")
    assert response.status_code == 200
    body = response.text
    assert str(BALANCE) in body and str(EQUITY) in body  # la sentinelle a bien traversé la lecture
    assert '"OPERATIONAL"' in body and '"XM_DEMO"' in body  # la situation visée a bien été jouée
    assert_no_amount(all_logs(structured, caplog))


def test_xm_base_unexpected_error_citing_the_balance_logs_its_class_only(
    structured: io.StringIO, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    class Exploding(FakeRepository):
        def latest_snapshots(self) -> list[r.SnapshotRow]:
            raise SentinelInMessageError(f"balance={BALANCE} equity={EQUITY}")

    response = client(Exploding(env=OPERATIONAL)).get(f"{API_PREFIX}/accounts")
    assert response.status_code == 500
    logs = all_logs(structured, caplog)
    assert "SentinelInMessageError" in logs  # l'incident reste visible, par sa classe
    assert_no_amount(logs)
    assert_no_amount(response.text)
