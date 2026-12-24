"""Écran « Incidents » du MVP, phase 1 : tests rouges, écrits avant le code.

Route ``GET /api/v1/incidents`` : blocages durables, refus du Risk Engine et du Compliance Engine, journal d'audit,
chaque section avec sa propre disponibilité. L'arrêt d'urgence et les arrêts de la boucle ne sont pas recopiés : l'écran
lit ``/risk`` et ``/observation``, qui les servent déjà.

Jamais servis : la charge (``payload``) d'un événement d'audit et ses empreintes de chaîne ; le texte libre du motif
d'un blocage durable et le ``detail`` libre d'une règle refusée (ils pourraient citer un montant). En phase 1, aucun
lecteur n'est branché : ``NOT_DEPLOYED`` et des listes vides. ``XM_REAL`` ne passe pas.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from tests.unit.test_api_app import FORBIDDEN_TEXT, client
from traderia.api import schemas
from traderia.api.app import API_PREFIX
from traderia.api.schemas import RESPONSE_MODELS, ResponseMeta

pytestmark = pytest.mark.unit

ROUTE = f"{API_PREFIX}/incidents"
BODY_FIELDS = {
    "meta",
    "blocks_availability",
    "blocks",
    "refusals_availability",
    "refusals",
    "unrecorded_refusals",
    "lost_intents",
    "audit_availability",
    "audit",
}
BLOCK_FIELDS = {"account_ref", "kind", "posed_at", "first_seq", "last_seq", "provenance"}
REFUSAL_FIELDS = {"decided_at", "engine", "intent_id", "failed_rules", "provenance"}
AUDIT_FIELDS = {"seq", "occurred_at", "actor", "category", "action", "subject_id", "provenance"}
NEVER_IN_AUDIT = {"payload", "prev_hash", "hash", "event_id"}


def sample_block() -> dict[str, Any]:
    return {
        "account_ref": "xm-demo-a",
        "kind": "EVIDENCE_MISSING",
        "posed_at": "2026-12-08T07:00:00Z",
        "first_seq": 12,
        "last_seq": 14,
        "provenance": {"origin": "SIMULATED", "basis": "OWN"},
    }


def sample_refusal() -> dict[str, Any]:
    return {
        "decided_at": "2026-12-08T07:00:01Z",
        "engine": "COMPLIANCE",
        "intent_id": "01890a5d-ac96-774b-bcce-b302099a8057",
        "failed_rules": [{"rule_id": "news-blackout"}],
        "provenance": {"origin": "SIMULATED", "basis": "INTENT"},
    }


def sample_audit() -> dict[str, Any]:
    return {
        "seq": 7,
        "occurred_at": "2026-12-08T07:00:02Z",
        "actor": "control",
        "category": "KILL_SWITCH",
        "action": "kill_switch.engaged",
        "subject_id": None,
        "provenance": {"origin": "UNKNOWN", "basis": "UNKNOWN"},
    }


def _model(name: str) -> type[BaseModel]:
    model = getattr(schemas, name, None)
    assert isinstance(model, type), f"modèle absent : {name}"
    assert issubclass(model, BaseModel)
    return model


def _body() -> dict[str, Any]:
    response = client().get(ROUTE)
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, dict)
    return body


def test_the_route_serves_three_not_deployed_sections_and_empty_lists() -> None:
    body = _body()
    assert set(body) == BODY_FIELDS
    assert ResponseMeta.model_validate(body["meta"]).read_only is True
    for section in ("blocks", "refusals", "audit"):
        assert body[f"{section}_availability"] == "NOT_DEPLOYED"
        assert body[section] == []


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_the_route_refuses_every_write(method: str) -> None:
    response = client().request(method, ROUTE)
    assert response.status_code == 405
    assert response.json() == {"error": "method_not_allowed"}


def test_the_route_leaks_no_forbidden_text() -> None:
    text = client().get(ROUTE).text
    for forbidden in FORBIDDEN_TEXT:
        assert forbidden not in text


def test_the_response_model_is_exported_with_the_others() -> None:
    assert _model("IncidentsResponse") in RESPONSE_MODELS


def test_each_item_validates_with_exactly_the_fixed_fields() -> None:
    assert set(_model("DurableBlockView").model_validate(sample_block()).model_dump(mode="json")) == BLOCK_FIELDS
    assert set(_model("RefusalView").model_validate(sample_refusal()).model_dump(mode="json")) == REFUSAL_FIELDS
    assert set(_model("AuditEntryView").model_validate(sample_audit()).model_dump(mode="json")) == AUDIT_FIELDS


def test_the_audit_view_never_carries_the_payload_nor_the_chain_hashes() -> None:
    assert set(_model("AuditEntryView").model_fields) & NEVER_IN_AUDIT == set()
    audit = sample_audit()
    audit["payload"] = {"balance": "100.00"}
    with pytest.raises(ValidationError):
        _model("AuditEntryView").model_validate(audit)


def test_the_durable_block_view_never_carries_the_free_text_reason() -> None:
    assert "reason" not in _model("DurableBlockView").model_fields
    block = sample_block()
    block["reason"] = "perte"
    with pytest.raises(ValidationError):
        _model("DurableBlockView").model_validate(block)


@pytest.mark.parametrize("kind", ["EVIDENCE_MISSING", "LOSS_LOCK"])
def test_the_two_block_kinds_pass(kind: str) -> None:
    block = sample_block()
    block["kind"] = kind
    assert _model("DurableBlockView").model_validate(block).model_dump(mode="json")["kind"] == kind


def test_another_block_kind_is_refused() -> None:
    block = sample_block()
    block["kind"] = "LIFTED"
    with pytest.raises(ValidationError):
        _model("DurableBlockView").model_validate(block)


@pytest.mark.parametrize("engine", ["RISK", "COMPLIANCE"])
def test_a_refusal_names_its_engine(engine: str) -> None:
    refusal = sample_refusal()
    refusal["engine"] = engine
    assert _model("RefusalView").model_validate(refusal).model_dump(mode="json")["engine"] == engine


def test_a_refusal_never_carries_the_free_text_detail() -> None:
    refusal = sample_refusal()
    refusal["failed_rules"] = [{"rule_id": "news-blackout", "detail": "perte 12.00"}]
    with pytest.raises(ValidationError):
        _model("RefusalView").model_validate(refusal)


def test_a_refusal_cites_at_least_one_rule() -> None:
    refusal = sample_refusal()
    refusal["failed_rules"] = []
    with pytest.raises(ValidationError):
        _model("RefusalView").model_validate(refusal)


@pytest.mark.parametrize(
    ("factory", "name"),
    [(sample_block, "DurableBlockView"), (sample_refusal, "RefusalView"), (sample_audit, "AuditEntryView")],
)
def test_xm_real_never_passes(factory: Any, name: str) -> None:
    item = factory()
    item["provenance"] = {"origin": "XM_REAL", "basis": "OWN"}
    with pytest.raises(ValidationError):
        _model(name).model_validate(item)


def test_a_full_response_validates() -> None:
    meta = client().get(ROUTE).json()["meta"]
    body = {
        "meta": meta,
        "blocks_availability": "AVAILABLE",
        "blocks": [sample_block()],
        "refusals_availability": "AVAILABLE",
        "refusals": [sample_refusal()],
        "audit_availability": "UNAVAILABLE",
        "audit": [],
    }
    dumped = _model("IncidentsResponse").model_validate(body).model_dump(mode="json")
    assert dumped["blocks"][0]["kind"] == "EVIDENCE_MISSING"
    assert dumped["audit_availability"] == "UNAVAILABLE"
