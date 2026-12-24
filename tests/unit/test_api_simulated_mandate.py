"""Comptes d'un mandat de session : listés à part, sur une base de simulation seulement.

1. Base ``SIMULATION`` : « sim-s01 » à « sim-s99 » sont listés à part, jamais parmi les comptes de démo ; tout autre
   compte écarté est compté, pour ne pas se lire comme « aucun compte ».
2. Toute autre base, ou un type non lu : rien ne change.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.factories import mandate
from tests.unit.test_api_governance import _mandate, _registered, mandates
from tests.unit.test_api_read import NOW, FakeRepository, assembler
from tests.unit.test_api_simulated_sessions import SIGNER, Journal, end_facts, facts, read_journal
from traderia.api import read as r
from traderia.api.schemas import Availability, MandateRiskView, MandateView
from traderia.control.registry import mandate_registry
from traderia.core.contracts import Mandate
from traderia.core.signing import canonical_json, seal, sha256_hex
from traderia.core.simulated_sessions import ENDED, STARTED, STOP_REQUESTED, EndKind

OPERATIONAL = r.EnvironmentRow("OPERATIONAL", NOW - timedelta(days=3))


def session_mandate(now: datetime) -> Mandate:
    return mandate(
        mandate_id="sim-s01",
        account_refs=("sim-s01",),
        issued_at=now - timedelta(days=2),
        valid_from=now - timedelta(days=1),
        valid_until=now + timedelta(days=7),
    )


def sealed_body(document: Mandate, at: datetime) -> dict[str, Any]:
    """Le corps que ``DocumentRegistry.register`` écrit pour un mandat réellement signé. Le contrôle qui admet un
    compte de session à l'enregistrement arrive avec le service simulé : ici, le corps est écrit directement."""
    owner = Ed25519PrivateKey.generate()
    envelope = seal(document, owner, "owner-2026", at - timedelta(hours=1))
    return {
        "kind": "document_registered",
        "doc_type": "Mandate",
        "doc_id": document.mandate_id,
        "version": document.version,
        "envelope_sha256": sha256_hex(canonical_json(envelope)),
        "content_sha256": sha256_hex(canonical_json(document)),
        "received_at": at.isoformat(),
        "effective_at": at.isoformat(),
        "immediate": True,
        "envelope": envelope.model_dump(mode="json"),
    }


def test_the_sealed_body_has_the_fields_the_register_writes(tmp_path: Path) -> None:
    owner = Ed25519PrivateKey.generate()
    xm = mandate()
    registry = mandate_registry(tmp_path / "mandates.jsonl")
    registry.register(
        seal(xm, owner, "owner-2026", xm.valid_from), {"owner-2026": owner.public_key()}, now=xm.valid_from
    )
    written = (tmp_path / "mandates.jsonl").read_text(encoding="utf-8")
    for key in sealed_body(session_mandate(NOW), NOW):
        assert f'"{key}"' in written


def test_a_sealed_session_mandate_is_read_with_its_account() -> None:
    body = sealed_body(session_mandate(NOW), NOW - timedelta(hours=1))
    (view,) = assembler(FakeRepository(chain_streams=[mandates(body)])).mandates().mandates
    assert (view.mode, view.status.value) == ("DEMO", "IN_FORCE")
    assert view.simulated_account_refs == ("sim-s01",)


def session_events() -> tuple[tuple[str, dict[str, Any]], ...]:
    """Les trois événements d'une session finie, tels que le service les écrit dans le journal d'audit."""
    return (
        (STARTED, facts(key_id=SIGNER, guardian="NOT_ASKED")),
        (STOP_REQUESTED, facts(positions=[])),
        (ENDED, end_facts()),
    )


def test_the_events_written_for_postgresql_are_read_as_one_session(tmp_path: Path) -> None:
    journal = Journal(tmp_path / "audit.jsonl")
    for action, payload in session_events():
        journal.write(action, payload)
    response = read_journal(journal)
    assert response.availability is Availability.AVAILABLE
    assert [(s.account_ref, s.end_kind) for s in response.sessions] == [("sim-s01", EndKind.ORDINARY)]
    assert response.sessions[0].stop_requested_at is not None


def _simulation_account(account: str) -> dict[str, Any]:
    return _mandate(mandate_id="sim-s01", account=account)


def _views(payload: dict[str, Any], **repo: Any) -> tuple[MandateView, MandateRiskView | None]:
    api = assembler(FakeRepository(chain_streams=[mandates(_registered(payload))], **repo))
    (view,) = api.mandates().mandates
    risk = api.risk().mandates
    return view, risk[0] if risk else None


@pytest.mark.parametrize("account", ["sim-s01", "sim-s09", "sim-s10", "sim-s99"])
def test_a_session_account_is_listed_apart_on_a_simulation_base(account: str) -> None:
    view, risk = _views(_simulation_account(account))
    assert risk is not None
    for shown in (view, risk):
        assert shown.account_refs == ()
        assert shown.simulated_account_refs == (account,)
        assert shown.withheld_account_refs == 0
    assert view.mode == "DEMO"


@pytest.mark.parametrize("account", ["sim-s00", "sim-s100", "sim-s1", "sim-key-a", "autre-compte"])
def test_another_account_is_counted_not_listed_on_a_simulation_base(account: str) -> None:
    view, risk = _views(_simulation_account(account))
    assert risk is not None
    for shown in (view, risk):
        assert (shown.account_refs, shown.simulated_account_refs) == ((), ())
        assert shown.withheld_account_refs == 1
    assert account not in view.model_dump_json()


def test_a_real_mandate_on_a_simulation_base_shows_no_account_and_says_one_is_hidden() -> None:
    real = _mandate(mandate_id="m-real", mode="REAL", account="sim-s01")
    real["loss_budget"] = {"total_usd": "50"}
    view, _ = _views(real)
    assert (view.account_refs, view.simulated_account_refs, view.withheld_account_refs) == ((), (), 1)


def test_an_xm_account_on_a_simulation_base_stays_among_the_xm_accounts() -> None:
    view, _ = _views(_mandate())
    assert (view.account_refs, view.simulated_account_refs, view.withheld_account_refs) == (("xm-demo-a",), (), 0)


@pytest.mark.parametrize("env", [OPERATIONAL, None], ids=["operational", "undeclared"])
@pytest.mark.parametrize(("account", "listed"), [("sim-s01", ()), ("xm-demo-a", ("xm-demo-a",))], ids=["session", "xm"])
def test_nothing_changes_outside_simulation(
    env: r.EnvironmentRow | None, account: str, listed: tuple[str, ...]
) -> None:
    view, _ = _views(_simulation_account(account), env=env)
    assert (view.account_refs, view.simulated_account_refs, view.withheld_account_refs) == (listed, (), 0)
