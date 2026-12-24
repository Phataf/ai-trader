"""Routes de consultation ``/api/v1/mandates`` et ``/api/v1/risk`` (arbitrage de la coordination du 2026-12-18).

Sources déjà accordées à ``tia_ui`` (migration 0012), sans migration : la vue ``tia.document_registry_redacted``
(flux ``control.mandates`` et ``control.global-budgets``), ``tia.loss_budget_journal`` (flux ``control.loss-budget``)
et ``tia.kill_switch_states``. Règles prouvées ici :

- un corps retenu par la vue est « non démontré », jamais reconstitué ; tant que le flux n'est pas vérifié, aucun
  mandat n'est « en vigueur » ;
- un mandat réel n'est jamais affiché comme en vigueur ; un mandat expiré est affiché expiré ;
- les brouillons et les incidents n'ont aucune source : ils sont « non déployés », jamais une liste vide inventée ;
- toute consommation non lue est ``None``, jamais zéro ; une consommation n'est lue que sur un journal vérifié.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.unit.test_api_read import NOW, UNAVAILABLE, FakeRepository, assembler
from traderia.api import read as r
from traderia.api.app import API_PREFIX, create_app
from traderia.api.schemas import Availability, ChainState, DocumentStatus
from traderia.core.signing import canonical_value
from traderia.storage.chained_log import GENESIS, record_hash

pytestmark = pytest.mark.unit

SIGNATURE = "A" * 86 + "=="
MANDATES = "control.mandates"
BUDGETS = "control.global-budgets"
LOSS = "control.loss-budget"


def _mandate(
    version: int = 1,
    *,
    mandate_id: str = "m1-demo",
    mode: str = "DEMO",
    valid_from: datetime = NOW - timedelta(days=10),
    valid_until: datetime = NOW + timedelta(days=80),
    account: str = "xm-demo-a",
    risk: str = "0.02",
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "mandate_id": mandate_id,
        "version": version,
        "supersedes_version": None if version == 1 else version - 1,
        "issued_at": (valid_from - timedelta(days=1)).isoformat(),
        "mode": mode,
        "account_refs": [account],
        "valid_from": valid_from.isoformat(),
        "valid_until": valid_until.isoformat(),
        "limits": {"risk_per_trade": risk, "max_positions": 2, "max_trades_per_day": 10, "capital_floor": "10"},
        "loss_budget": {"total_usd": "100"},
        "allowed_asset_classes": ["FX_MAJOR", "METAL"],
        "allowed_approaches": ["DETERMINISTIC"],
        "allowed_strategies": ["xau-orb"],
    }
    return body


def _budget(version: int = 1, *, total: str = "300", valid_from: datetime = NOW - timedelta(days=5)) -> dict[str, Any]:
    return {
        "budget_id": "global-real",
        "version": version,
        "supersedes_version": None if version == 1 else version - 1,
        "issued_at": (valid_from - timedelta(days=1)).isoformat(),
        "valid_from": valid_from.isoformat(),
        "total_usd": total,
    }


def _registered(
    payload: Mapping[str, Any],
    *,
    doc_type: str = "Mandate",
    effective_at: datetime = NOW - timedelta(days=9),
    received_at: datetime | None = None,
) -> dict[str, Any]:
    """Corps d'un enregistrement du registre, comme ``DocumentRegistry.register`` l'écrit (signature non vérifiée
    par l'API : le registre l'a vérifiée à l'enregistrement, la chaîne prouve que rien n'a changé depuis)."""
    doc_id = str(payload.get("mandate_id") or payload.get("budget_id"))
    canonical = canonical_value(payload)
    envelope = {
        "envelope_version": 1,
        "doc_type": doc_type,
        "doc_version": 1,
        "algorithm": "ed25519",
        "key_id": "owner-2026",
        "signed_at": (effective_at - timedelta(hours=2)).isoformat(),
        "payload": canonical,
        "signature": SIGNATURE,
    }
    return {
        "kind": "document_registered",
        "doc_type": doc_type,
        "doc_id": doc_id,
        "version": int(payload["version"]),
        "envelope_sha256": "e" * 64,
        "content_sha256": "c" * 64,
        "received_at": (received_at or effective_at).isoformat(),
        "effective_at": effective_at.isoformat(),
        "immediate": True,
        "envelope": envelope,
    }


def _stream(
    table: r.ChainTable, stream: str, bodies: Sequence[Mapping[str, Any] | None], *, broken: bool = False
) -> r.ChainStream:
    """Flux chaîné valide ; ``None`` : corps retenu par la vue (son empreinte reste celle du corps d'origine)."""
    rows: list[r.ChainRow] = []
    prev = GENESIS
    for seq, body in enumerate(bodies):
        original = body if body is not None else {"kind": "withheld", "n": seq}
        digest = record_hash(seq, prev, original)
        text = None if body is None else json.dumps(body)
        rows.append(r.ChainRow(seq, prev, digest, text, NOW - timedelta(minutes=len(bodies) - seq)))
        prev = digest
    if broken and rows:
        rows[-1] = replace(rows[-1], body_json=json.dumps({"kind": "edited"}))
    return r.ChainStream(table, stream, len(rows), tuple(rows), rows[-1].recorded_at if rows else None)


def mandates(*bodies: Mapping[str, Any] | None, broken: bool = False) -> r.ChainStream:
    return _stream("document_registry", MANDATES, bodies, broken=broken)


def _consumption(mandate_id: str, consumed: str, open_risk: str = "0") -> dict[str, Any]:
    return {
        "kind": "consumption",
        "budget_id": "global-real",
        "at": (NOW - timedelta(hours=1)).isoformat(),
        "consumption": {
            "mandate_id": mandate_id,
            "account_ref": "xm-real-a",
            "loss_budget_consumed": consumed,
            "open_risk": open_risk,
            "active": True,
        },
    }


# --- /mandates ------------------------------------------------------------------------------------------------------


def test_a_demo_mandate_in_force_is_shown_with_its_signed_limits_and_source() -> None:
    response = assembler(FakeRepository(chain_streams=[mandates(_registered(_mandate()))])).mandates()
    assert response.availability is Availability.AVAILABLE
    assert response.chain_state is ChainState.VERIFIED
    assert response.source.name == "tia.document_registry_redacted"
    assert response.source.data_origin is None  # document du propriétaire : aucune provenance de marché
    (view,) = response.mandates
    assert (view.mandate_id, view.version, view.mode, view.status) == ("m1-demo", 1, "DEMO", DocumentStatus.IN_FORCE)
    assert view.account_refs == ("xm-demo-a",)
    assert view.limits.risk_per_trade == "0.02"
    assert view.limits.max_positions == 2
    assert view.limits.capital_floor == "10"
    assert view.loss_budget_total_usd == "100"
    assert view.allowed_strategies == ("xau-orb",)
    assert view.key_id == "owner-2026"


def test_an_expired_mandate_is_shown_expired_never_in_force() -> None:
    old = _mandate(valid_from=NOW - timedelta(days=100), valid_until=NOW - timedelta(days=1))
    response = assembler(FakeRepository(chain_streams=[mandates(_registered(old))])).mandates()
    (view,) = response.mandates
    assert view.status is DocumentStatus.EXPIRED


def test_a_mandate_before_its_validity_is_not_yet_valid() -> None:
    later = _mandate(valid_from=NOW + timedelta(days=3), valid_until=NOW + timedelta(days=60))
    response = assembler(FakeRepository(chain_streams=[mandates(_registered(later))])).mandates()
    (view,) = response.mandates
    assert view.status is DocumentStatus.NOT_STARTED


def test_a_registered_version_awaiting_its_effect_is_pending_and_the_previous_one_stays_in_force() -> None:
    stream = mandates(
        _registered(_mandate(1)),
        _registered(_mandate(2, risk="0.03"), effective_at=NOW + timedelta(hours=20), received_at=NOW),
    )
    response = assembler(FakeRepository(chain_streams=[stream])).mandates()
    by_version = {v.version: v for v in response.mandates}
    assert by_version[1].status is DocumentStatus.IN_FORCE
    assert by_version[2].status is DocumentStatus.PENDING
    assert by_version[2].effective_at == NOW + timedelta(hours=20)


def test_a_real_mandate_is_never_shown_in_force_and_shows_no_account() -> None:
    real = _mandate(mandate_id="m-real", mode="REAL", account="xm-real-a")
    real["loss_budget"] = {"total_usd": "50"}
    response = assembler(FakeRepository(chain_streams=[mandates(_registered(real))])).mandates()
    (view,) = response.mandates
    assert view.mode == "REAL"
    assert view.status is DocumentStatus.REAL_LOCKED
    assert view.account_refs == ()


def test_a_withheld_body_is_not_demonstrated_never_reconstituted() -> None:
    stream = mandates(_registered(_mandate()), None)
    response = assembler(FakeRepository(chain_streams=[stream])).mandates()
    assert response.chain_state is ChainState.WITHHELD
    assert response.availability is Availability.UNKNOWN
    assert response.withheld_records == 1
    (view,) = response.mandates  # seul le corps lisible est montré ; le corps retenu n'est pas deviné
    assert view.status is DocumentStatus.UNPROVEN  # le corps retenu peut être une version plus récente


def test_a_broken_registry_shows_nothing_in_force() -> None:
    response = assembler(FakeRepository(chain_streams=[mandates(_registered(_mandate()), broken=True)])).mandates()
    assert response.chain_state is ChainState.BROKEN
    assert response.availability is Availability.UNKNOWN
    assert all(v.status is not DocumentStatus.IN_FORCE for v in response.mandates)


def test_an_unreadable_body_is_counted_and_blocks_in_force() -> None:
    stream = mandates(_registered(_mandate()), {"kind": "document_registered", "doc_type": "Mandate", "doc_id": "x"})
    response = assembler(FakeRepository(chain_streams=[stream])).mandates()
    assert response.chain_state is ChainState.VERIFIED
    assert response.unreadable_records == 1
    assert response.availability is Availability.UNKNOWN
    assert all(v.status is not DocumentStatus.IN_FORCE for v in response.mandates)


def test_a_registry_too_long_to_verify_is_not_demonstrated() -> None:
    long_stream = r.ChainStream("document_registry", MANDATES, 50_000, None, NOW)
    response = assembler(FakeRepository(chain_streams=[long_stream])).mandates()
    assert response.chain_state is ChainState.TOO_LONG
    assert response.availability is Availability.UNKNOWN
    assert response.mandates == ()


def test_no_registered_mandate_is_not_deployed_and_a_failed_read_is_unavailable() -> None:
    empty = assembler(FakeRepository()).mandates()
    assert empty.availability is Availability.NOT_DEPLOYED
    assert empty.mandates == ()
    assert empty.chain_state is None
    failed = assembler(FakeRepository(chain_streams=UNAVAILABLE)).mandates()
    assert failed.availability is Availability.UNAVAILABLE
    assert failed.mandates == ()


def test_drafts_have_no_operational_source() -> None:
    response = assembler(FakeRepository(chain_streams=[mandates(_registered(_mandate()))])).mandates()
    assert response.drafts_availability is Availability.NOT_DEPLOYED


def test_budget_documents_never_appear_as_mandates() -> None:
    budgets = _stream("document_registry", BUDGETS, [_registered(_budget(), doc_type="GlobalLossBudget")])
    response = assembler(FakeRepository(chain_streams=[budgets])).mandates()
    assert response.mandates == ()
    assert response.availability is Availability.NOT_DEPLOYED


# --- /risk ----------------------------------------------------------------------------------------------------------


def test_risk_shows_the_limits_of_mandates_in_force_and_never_a_usage_it_did_not_read() -> None:
    stream = mandates(
        _registered(_mandate()),
        _registered(_mandate(mandate_id="m-old", valid_from=NOW - timedelta(days=99), valid_until=NOW)),
    )
    response = assembler(FakeRepository(chain_streams=[stream])).risk()
    assert response.mandates_availability is Availability.AVAILABLE
    (mandate,) = response.mandates  # seul le mandat en vigueur porte des limites applicables
    assert mandate.mandate_id == "m1-demo"
    by_limit = {u.limit: u for u in mandate.limits}
    assert by_limit["risk_per_trade"].max == "0.02"
    assert by_limit["max_positions"].max == "2"
    assert by_limit["loss_budget_total_usd"].max == "100"
    for usage in mandate.limits:
        assert usage.used is None  # positions et trades ne sont pas accordés à tia_ui : « non lue », jamais 0
        assert usage.used_availability is Availability.NOT_DEPLOYED
    assert response.incidents_availability is Availability.NOT_DEPLOYED


def test_risk_never_lists_a_real_or_not_demonstrated_mandate() -> None:
    real = _mandate(mandate_id="m-real", mode="REAL", account="xm-real-a")
    withheld = assembler(FakeRepository(chain_streams=[mandates(_registered(_mandate()), None)])).risk()
    assert withheld.mandates == ()
    assert withheld.mandates_availability is Availability.UNKNOWN
    with_real = assembler(FakeRepository(chain_streams=[mandates(_registered(real))])).risk()
    assert with_real.mandates == ()


def test_risk_reads_the_kill_switch_state_without_any_command() -> None:
    kill = r.KillSwitchRow("PAUSE_ENTRIES", NOW - timedelta(hours=1), NOW - timedelta(hours=1))
    control = r.ServiceRow("tia_control", "running", NOW, 1)
    response = assembler(FakeRepository(kill=kill, service_rows=[control])).risk()
    assert response.kill_switch.level == "PAUSE_ENTRIES"
    assert response.kill_switch.availability is Availability.AVAILABLE


def test_global_budget_consumption_is_read_only_on_a_verified_journal() -> None:
    budgets = _stream("document_registry", BUDGETS, [_registered(_budget(), doc_type="GlobalLossBudget")])
    journal = _stream(
        "loss_budget_journal",
        LOSS,
        [_consumption("m-real", "20"), _consumption("m-real", "35", "5"), _consumption("m-real-2", "10")],
    )
    response = assembler(FakeRepository(chain_streams=[budgets, journal])).risk()
    budget = response.global_budget
    assert budget.availability is Availability.AVAILABLE
    assert (budget.budget_id, budget.version, budget.status) == ("global-real", 1, DocumentStatus.IN_FORCE)
    assert budget.total_usd == "300"
    assert budget.consumed_availability is Availability.AVAILABLE
    assert Decimal(budget.consumed_usd or "nan") == Decimal("45")  # dernière consommation de chaque mandat
    assert Decimal(budget.open_risk_usd or "nan") == Decimal("5")
    assert budget.exhausted_at is None
    assert budget.consumption_source.name == "tia.loss_budget_journal"


@pytest.mark.parametrize("journal", ["absent", "broken", "withheld"])
def test_global_budget_consumption_not_read_is_none_never_zero(journal: str) -> None:
    budgets = _stream("document_registry", BUDGETS, [_registered(_budget(), doc_type="GlobalLossBudget")])
    streams = [budgets]
    if journal == "broken":
        streams.append(_stream("loss_budget_journal", LOSS, [_consumption("m-real", "20")], broken=True))
    if journal == "withheld":
        streams.append(_stream("loss_budget_journal", LOSS, [_consumption("m-real", "20"), None]))
    budget = assembler(FakeRepository(chain_streams=streams)).risk().global_budget
    assert budget.total_usd == "300"
    assert budget.consumed_usd is None
    assert budget.open_risk_usd is None
    expected = Availability.NOT_DEPLOYED if journal == "absent" else Availability.UNKNOWN
    assert budget.consumed_availability is expected


def test_a_reached_ceiling_shows_its_latch() -> None:
    budgets = _stream("document_registry", BUDGETS, [_registered(_budget(total="30"), doc_type="GlobalLossBudget")])
    latch_at = NOW - timedelta(minutes=30)
    journal = _stream(
        "loss_budget_journal",
        LOSS,
        [
            _consumption("m-real", "30"),
            {"kind": "latch", "budget_id": "global-real", "budget_version": 1, "at": latch_at.isoformat()},
        ],
    )
    budget = assembler(FakeRepository(chain_streams=[budgets, journal])).risk().global_budget
    assert budget.exhausted_at == latch_at


def test_no_global_budget_is_not_deployed_and_a_failed_read_is_unavailable() -> None:
    none = assembler(FakeRepository()).risk().global_budget
    assert none.availability is Availability.NOT_DEPLOYED
    assert (none.total_usd, none.consumed_usd) == (None, None)
    failed = assembler(FakeRepository(chain_streams=UNAVAILABLE)).risk()
    assert failed.global_budget.availability is Availability.UNAVAILABLE
    assert failed.mandates_availability is Availability.UNAVAILABLE
    assert failed.global_budget.consumed_usd is None


# --- routes ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["mandates", "risk"])
def test_new_routes_are_reads_with_the_envelope_and_refuse_writes(name: str) -> None:
    client = TestClient(create_app(assembler(FakeRepository())), base_url="http://127.0.0.1:8765")
    response = client.get(f"{API_PREFIX}/{name}")
    assert response.status_code == 200
    body = response.json()
    assert body["meta"]["read_only"] is True
    assert body["meta"]["api_version"] == "v1"
    assert response.headers["Cache-Control"] == "no-store"
    assert client.post(f"{API_PREFIX}/{name}").status_code == 405
