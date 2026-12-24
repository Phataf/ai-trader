"""Mandat de session et événements de session écrits en base comme le service les écrit, lus par l'API sous ``tia_ui``.

Une base jetable de type ``SIMULATION`` : la vue du registre laisse passer le mandat « sim-s01 », l'API le montre avec
son compte, lit la session dans le journal d'audit, et ne dit rien de l'arrêt d'urgence, qui n'est pas en base.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.factories import NOW
from tests.pg_support import PgTestDatabase
from tests.unit.test_api_simulated_mandate import sealed_body, session_events, session_mandate
from traderia.api.accounts import DeclaredAccounts
from traderia.api.app import API_PREFIX, create_app
from traderia.api.read import PgReadRepository
from traderia.api.schemas import Availability
from traderia.api.views import Assembler
from traderia.core.ports import FixedClock
from traderia.storage.audit import AuditLog
from traderia.storage.db import roles as r
from traderia.storage.db.streams import PgChainedStream

pytestmark = pytest.mark.integration


@pytest.fixture
def base(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as database:
        yield database


def write_as_the_service(base: PgTestDatabase) -> None:
    control = base.as_role("tia_control")
    body = sealed_body(session_mandate(NOW), NOW - timedelta(hours=1))
    PgChainedStream(control, "document_registry", "control.mandates").append(lambda _: body)
    clock = FixedClock(NOW)
    audit = AuditLog(PgChainedStream(control, "audit_events", "services.audit"), clock, actor="control")
    for action, payload in session_events():
        audit.record("SYSTEM", action, subject_id="sim-s01", payload=payload)
        clock.advance(60)


def read(client: TestClient, route: str) -> Any:
    response = client.get(f"{API_PREFIX}/{route}")
    assert response.status_code == 200
    return response.json()


def test_a_session_and_its_mandate_are_read_under_tia_ui(base: PgTestDatabase) -> None:
    write_as_the_service(base)
    api = Assembler(
        PgReadRepository(base.as_role(r.UI_ROLE)),
        FixedClock(NOW + timedelta(hours=1)),
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
    )
    client = TestClient(create_app(api), base_url="http://127.0.0.1:8766")

    mandates = read(client, "mandates")
    assert (mandates["availability"], mandates["chain_state"], mandates["withheld_records"]) == (
        "AVAILABLE",
        "VERIFIED",
        0,
    )
    (view,) = mandates["mandates"]
    assert (view["mandate_id"], view["mode"], view["status"]) == ("sim-s01", "DEMO", "IN_FORCE")
    assert (view["account_refs"], view["simulated_account_refs"], view["withheld_account_refs"]) == ([], ["sim-s01"], 0)

    risk = read(client, "risk")
    assert risk["mandates"][0]["simulated_account_refs"] == ["sim-s01"]
    assert (risk["meta"]["environment"], risk["kill_switch"]["availability"]) == ("SIMULATION", "NOT_DEPLOYED")

    sessions = read(client, "service-sessions")
    assert sessions["availability"] == "AVAILABLE"
    assert [(s["account_ref"], s["end_kind"]) for s in sessions["sessions"]] == [("sim-s01", "ORDINARY")]

    chains = {c["stream"]: c["state"] for c in read(client, "integrity")["chains"]}
    assert chains["control.mandates"] == chains["services.audit"] == "VERIFIED"
