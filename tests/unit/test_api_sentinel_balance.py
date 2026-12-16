"""Affichage du solde du MVP 1 : aucun montant n'entre dans les journaux de la lecture (test à solde sentinelle).

Des montants sentinelles, choisis pour n'apparaître nulle part ailleurs, traversent le chemin de lecture de l'écran
(dépôt, ``Assembler``, route ``GET /api/v1/accounts``) dans une base ``SIMULATION``, sur des photographies
``SIMULATED`` : l'étiquette des données réelles reste confinée à sa liste fermée (ADR 0034 §5). Le chemin de lecture
est le même quelle que soit la provenance.
Le test vérifie que la réponse les montre (preuve qu'ils sont bien passés), puis qu'aucun journal ne les contient :
ni le journal structuré au niveau DEBUG, ni le journal standard de Python (Starlette, httpx, uvicorn). Il couvre la
lecture réussie, la photographie périmée, la base injoignable et une erreur inattendue dont le message cite le solde.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Final

import pytest
from fastapi.testclient import TestClient

from tests.unit.test_api_read import NOW, FakeRepository, assembler
from traderia.api import read as r
from traderia.api.accounts import DeclaredAccounts
from traderia.api.app import API_PREFIX, create_app
from traderia.api.schemas import Availability
from traderia.observability.logging import configure_logging

pytestmark = pytest.mark.unit

BASE: Final = "http://127.0.0.1:8765"
BALANCE: Final = Decimal("731946.58")
EQUITY: Final = Decimal("731947.92")
MARGIN: Final = Decimal("4182.63")
FREE_MARGIN: Final = Decimal("727765.29")
SENTINELS: Final = tuple(str(v) for v in (BALANCE, EQUITY, MARGIN, FREE_MARGIN))
# Parties entières aussi : un montant reformaté (flottant, arrondi, séparateurs) reste repéré.
FRAGMENTS: Final = (*SENTINELS, "731946", "731947", "4182", "727765")
SIMULATION: Final = r.EnvironmentRow("SIMULATION", NOW - timedelta(days=3))


def snapshot(*, age: timedelta = timedelta(seconds=20)) -> r.SnapshotRow:
    return r.SnapshotRow(
        account_ref="xm-demo-a",
        captured_at=NOW - age,
        data_origin="SIMULATED",
        balance=BALANCE,
        equity=EQUITY,
        margin=MARGIN,
        free_margin=FREE_MARGIN,
        currency="USD",
        margin_mode="RETAIL_HEDGING",
        terminal_connected=True,
        trade_allowed=True,
        open_positions=0,
        server_time=NOW - age,
    )


def declared() -> DeclaredAccounts:
    return DeclaredAccounts(Availability.AVAILABLE, ())


def client(repo: FakeRepository) -> TestClient:
    return TestClient(create_app(assembler(repo, declared)), base_url=BASE, raise_server_exceptions=False)


@pytest.fixture
def structured() -> Iterator[io.StringIO]:
    stream = io.StringIO()
    configure_logging(stream=stream, service="test-sentinel", level="DEBUG")
    yield stream


def assert_no_amount(text: str) -> None:
    leaked = [fragment for fragment in FRAGMENTS if fragment in text]
    assert leaked == [], f"montant présent dans les journaux : {len(leaked)} fragment(s)"


def all_logs(structured: io.StringIO, caplog: pytest.LogCaptureFixture) -> str:
    return structured.getvalue() + "\n" + "\n".join(record.getMessage() for record in caplog.records) + caplog.text


def test_balance_reaches_the_screen_and_never_the_logs(
    structured: io.StringIO, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    response = client(FakeRepository(env=SIMULATION, snapshots=[snapshot()])).get(f"{API_PREFIX}/accounts")
    assert response.status_code == 200
    body = response.text
    assert str(BALANCE) in body and str(EQUITY) in body  # la sentinelle a bien traversé la lecture
    assert '"SIMULATED"' in body
    assert_no_amount(all_logs(structured, caplog))


def test_stale_snapshot_keeps_amounts_out_of_the_logs(
    structured: io.StringIO, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    stale = snapshot(age=timedelta(hours=2))
    response = client(FakeRepository(env=SIMULATION, snapshots=[stale])).get(f"{API_PREFIX}/accounts")
    assert response.status_code == 200
    assert str(BALANCE) in response.text  # dernier solde montré, marqué périmé
    assert_no_amount(all_logs(structured, caplog))


def test_unreachable_database_logs_its_class_only(structured: io.StringIO, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    failing = r.ReadUnavailableError("OperationalError", "08006")
    response = client(FakeRepository(env=SIMULATION, snapshots=failing)).get(f"{API_PREFIX}/accounts")
    assert response.status_code == 200
    logs = all_logs(structured, caplog)
    assert "api_read_unavailable" in logs
    assert_no_amount(logs)
    assert_no_amount(response.text)


class SentinelInMessageError(RuntimeError):
    """Erreur inattendue dont le message cite le solde : le message ne doit jamais être journalisé."""


def test_unexpected_error_citing_the_balance_logs_its_class_only(
    structured: io.StringIO, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    class Exploding(FakeRepository):
        def latest_snapshots(self) -> list[r.SnapshotRow]:
            raise SentinelInMessageError(f"balance={BALANCE} equity={EQUITY}")

    repo = replace(Exploding(), env=SIMULATION)
    response = client(repo).get(f"{API_PREFIX}/accounts")
    assert response.status_code == 500
    logs = all_logs(structured, caplog)
    assert "SentinelInMessageError" in logs  # l'incident reste visible, par sa classe
    assert_no_amount(logs)
    assert_no_amount(response.text)
