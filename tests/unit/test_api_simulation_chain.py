"""Écran « Simulation » du MVP, phase 1 : tests rouges, écrits avant le code.

Route ``GET /api/v1/simulation-chain`` : une chaîne par intention (intention, décision du Risk Engine, décision du
Compliance Engine, commande signée, exécution) et les positions simulées. En phase 1, aucun lecteur n'est branché : la
route rend ``NOT_DEPLOYED`` et des listes vides, sans base, sans fichier, sans appel MT5. Les modèles sont pourtant
figés dès maintenant, et testés sur un échantillon synthétique ``SIMULATED``.

Provenance de chaque bloc : ``{origin, basis}``. ``OWN`` quand le contrat porte son ``data_origin`` (intention,
exécution, position) ; ``INTENT`` pour les décisions et la commande, qui en héritent par ``intent_id`` ; ``UNKNOWN``
quand rien ne permet de la dire, jamais supposée. ``XM_REAL`` ne passe pas : le réel reste verrouillé (règle 7).

La commande ne montre que « signée » et ses heures : ni signature, ni clé, ni identité de compte, ni commentaire
d'ordre. L'exécution dit seulement si le courtier a rendu un ticket (``broker_ticket_present``), jamais sa valeur ;
l'étiquette « transaction exécutée sur XM (démo) » de l'écran en dépend. Références synthétiques, aucune connexion,
aucune base.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from tests.unit.test_api_app import FORBIDDEN_TEXT, client
from traderia.api import schemas
from traderia.api.app import API_PREFIX
from traderia.api.schemas import RESPONSE_MODELS, ResponseMeta

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
MODULE_FILE = ROOT / "src" / "traderia" / "api" / "mvp_screens.py"
ROUTE = f"{API_PREFIX}/simulation-chain"

BODY_FIELDS = {"meta", "availability", "chains", "positions", "lost_sessions"}
CHAIN_FIELDS = {"intent", "risk", "compliance", "command", "execution"}
PROVENANCE_FIELDS = {"origin", "basis"}
INTENT_FIELDS = {"intent_id", "created_at", "symbol", "side", "order_type", "strategy_id", "provenance"}
RISK_FIELDS = {
    "decided_at",
    "status",
    "volume_lots",
    "failed_rules",
    "risk_amount",
    "margin_required",
    "ledger_equity_before",
    "provenance",
}
COMPLIANCE_FIELDS = {"decided_at", "status", "not_before", "failed_rules", "provenance"}
COMMAND_FIELDS = {"created_at", "expires_at", "signed", "provenance"}
EXECUTION_FIELDS = {
    "reported_at",
    "status",
    "broker_retcode",
    "fill_price",
    "filled_volume_lots",
    "slippage_points",
    "broker_ticket_present",
    "provenance",
}
POSITION_FIELDS = {
    "trade_id",
    "symbol",
    "side",
    "status",
    "opened_at",
    "closed_at",
    "volume_lots",
    "entry_price",
    "exit_price",
    "r_multiple",
    "net_profit",
    "provenance",
}
RULE_FIELDS = {"rule_id"}
VIEW_ORIGINS = {"SIMULATED", "EXTERNAL_HISTORICAL", "XM_DEMO", "UNKNOWN"}
BASES = {"OWN", "INTENT", "UNKNOWN"}
# Une clé de ticket finit par « ticket » : seul le booléen ``broker_ticket_present`` passe, jamais la valeur.
NEVER_SERVED_KEYS = re.compile(
    r"signature|key_id|login|server|comment|magic|ticket$|account|password|secret|vault|coffre|payload", re.IGNORECASE
)

INTENT_ID = "01890a5d-ac96-774b-bcce-b302099a8057"
OWN_SIMULATED = {"origin": "SIMULATED", "basis": "OWN"}
INTENT_SIMULATED = {"origin": "SIMULATED", "basis": "INTENT"}


def sample_chain() -> dict[str, Any]:
    """Une chaîne complète, synthétique, ``SIMULATED`` : réduite par le risque, autorisée, signée, exécutée."""
    return {
        "intent": {
            "intent_id": INTENT_ID,
            "created_at": "2026-12-08T07:00:00Z",
            "symbol": "EURUSD",
            "side": "BUY",
            "order_type": "MARKET",
            "strategy_id": "breakout-h1",
            "provenance": OWN_SIMULATED,
        },
        "risk": {
            "decided_at": "2026-12-08T07:00:01Z",
            "status": "APPROVED",
            "volume_lots": "0.01",
            "failed_rules": [],
            "risk_amount": "1.00",
            "margin_required": "3.31",
            "ledger_equity_before": "100.00",
            "provenance": INTENT_SIMULATED,
        },
        "compliance": {
            "decided_at": "2026-12-08T07:00:02Z",
            "status": "ALLOWED",
            "not_before": None,
            "failed_rules": [],
            "provenance": INTENT_SIMULATED,
        },
        "command": {
            "created_at": "2026-12-08T07:00:03Z",
            "expires_at": "2026-12-08T07:05:03Z",
            "signed": True,
            "provenance": INTENT_SIMULATED,
        },
        "execution": {
            "reported_at": "2026-12-08T07:00:04Z",
            "status": "FILLED",
            "broker_retcode": 10009,
            "fill_price": "1.08412",
            "filled_volume_lots": "0.01",
            "slippage_points": 2,
            "broker_ticket_present": True,
            "provenance": OWN_SIMULATED,
        },
    }


def sample_refused_chain() -> dict[str, Any]:
    """Une chaîne arrêtée au Risk Engine : motif cité, ni conformité, ni commande, ni exécution."""
    chain = sample_chain()
    chain["risk"] = {
        "decided_at": "2026-12-08T07:00:01Z",
        "status": "REJECTED",
        "volume_lots": None,
        "failed_rules": [{"rule_id": "max-open-risk"}],
        "risk_amount": None,
        "margin_required": None,
        "ledger_equity_before": None,
        "provenance": INTENT_SIMULATED,
    }
    chain["compliance"] = None
    chain["command"] = None
    chain["execution"] = None
    return chain


def sample_position() -> dict[str, Any]:
    return {
        "trade_id": "01890a5d-ac96-774b-bcce-b302099a8058",
        "symbol": "EURUSD",
        "side": "BUY",
        "status": "OPEN",
        "opened_at": "2026-12-08T07:00:04Z",
        "closed_at": None,
        "volume_lots": "0.01",
        "entry_price": "1.08412",
        "exit_price": None,
        "r_multiple": None,
        "net_profit": None,
        "provenance": OWN_SIMULATED,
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


def _keys(node: Any) -> list[str]:
    if isinstance(node, dict):
        return [*node.keys(), *(k for value in node.values() for k in _keys(value))]
    if isinstance(node, list):
        return [k for value in node for k in _keys(value)]
    return []


# --- Route : phase 1, rien de branché ------------------------------------------------------------------------------


def test_the_route_serves_not_deployed_and_empty_lists() -> None:
    body = _body()
    assert set(body) == BODY_FIELDS
    assert ResponseMeta.model_validate(body["meta"]).read_only is True
    assert body["availability"] == "NOT_DEPLOYED"
    assert body["chains"] == []
    assert body["positions"] == []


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
    assert _model("SimulationChainResponse") in RESPONSE_MODELS


# --- Modèles figés --------------------------------------------------------------------------------------------------


def test_a_full_chain_validates_with_exactly_the_fixed_fields() -> None:
    chain = _model("SimulationChainView").model_validate(sample_chain()).model_dump(mode="json")
    assert set(chain) == CHAIN_FIELDS
    assert set(chain["intent"]) == INTENT_FIELDS
    assert set(chain["risk"]) == RISK_FIELDS
    assert set(chain["compliance"]) == COMPLIANCE_FIELDS
    assert set(chain["command"]) == COMMAND_FIELDS
    assert set(chain["execution"]) == EXECUTION_FIELDS
    for block in chain.values():
        assert set(block["provenance"]) == PROVENANCE_FIELDS


def test_a_refused_chain_keeps_its_motive_and_stops_there() -> None:
    chain = _model("SimulationChainView").model_validate(sample_refused_chain()).model_dump(mode="json")
    assert chain["risk"]["status"] == "REJECTED"
    assert chain["risk"]["failed_rules"] == [{"rule_id": "max-open-risk"}]
    assert set(chain["risk"]["failed_rules"][0]) == RULE_FIELDS
    assert chain["compliance"] is None
    assert chain["command"] is None
    assert chain["execution"] is None


def test_a_motive_is_its_rule_and_never_the_free_text_detail() -> None:
    """Le motif d'un refus est la règle citée ; le texte libre ``detail`` du contrat n'est jamais servi (il pourrait
    citer un montant), comme le veut la garde des schémas de ``test_api_app.py``."""
    chain = sample_refused_chain()
    chain["risk"]["failed_rules"] = [{"rule_id": "max-open-risk", "detail": "risque 1.23 > 1.00"}]
    with pytest.raises(ValidationError):
        _model("SimulationChainView").model_validate(chain)


def test_a_position_validates_with_exactly_the_fixed_fields() -> None:
    position = _model("SimulatedPositionView").model_validate(sample_position()).model_dump(mode="json")
    assert set(position) == POSITION_FIELDS


def test_a_full_response_validates_and_names_no_secret_field() -> None:
    meta = client().get(ROUTE).json()["meta"]
    body = {"meta": meta, "availability": "AVAILABLE", "chains": [sample_chain()], "positions": [sample_position()]}
    dumped = _model("SimulationChainResponse").model_validate(body).model_dump(mode="json")
    for key in _keys(dumped):
        assert not NEVER_SERVED_KEYS.search(key), key


@pytest.mark.parametrize("key", ["order_ticket", "deal_ticket", "position_ticket"])
def test_the_execution_serves_no_ticket_value(key: str) -> None:
    chain = sample_chain()
    chain["execution"][key] = 123456
    with pytest.raises(ValidationError):
        _model("SimulationChainView").model_validate(chain)


@pytest.mark.parametrize("value", [123456, "123456", None])
def test_the_ticket_presence_is_a_strict_boolean(value: object) -> None:
    chain = sample_chain()
    chain["execution"]["broker_ticket_present"] = value
    with pytest.raises(ValidationError):
        _model("SimulationChainView").model_validate(chain)


def test_the_command_shows_only_signed_and_its_times() -> None:
    fields = set(_model("CommandStepView").model_fields)
    assert fields == COMMAND_FIELDS


@pytest.mark.parametrize("name", ["SimulationChainView", "SimulatedPositionView"])
def test_unknown_fields_are_refused(name: str) -> None:
    data = sample_chain() if name == "SimulationChainView" else sample_position()
    data["extra"] = "x"
    with pytest.raises(ValidationError):
        _model(name).model_validate(data)


def test_the_amounts_may_be_unread() -> None:
    chain = sample_chain()
    for field in ("risk_amount", "margin_required", "ledger_equity_before"):
        chain["risk"][field] = None
    dumped = _model("SimulationChainView").model_validate(chain).model_dump(mode="json")
    assert dumped["risk"]["risk_amount"] is None
    assert dumped["risk"]["ledger_equity_before"] is None


# --- Provenance -----------------------------------------------------------------------------------------------------


def test_the_provenance_vocabulary_is_closed() -> None:
    assert {member.value for member in _model_enum("ViewOrigin")} == VIEW_ORIGINS
    assert {member.value for member in _model_enum("ProvenanceBasis")} == BASES


def _model_enum(name: str) -> Any:
    enum = getattr(schemas, name, None)
    assert enum is not None, f"énumération absente : {name}"
    return enum


@pytest.mark.parametrize("block", ["intent", "risk", "compliance", "command", "execution"])
def test_xm_real_never_passes_in_any_block(block: str) -> None:
    chain = sample_chain()
    chain[block]["provenance"] = {"origin": "XM_REAL", "basis": "OWN"}
    with pytest.raises(ValidationError):
        _model("SimulationChainView").model_validate(chain)


def test_xm_real_never_passes_in_a_position() -> None:
    position = sample_position()
    position["provenance"] = {"origin": "XM_REAL", "basis": "OWN"}
    with pytest.raises(ValidationError):
        _model("SimulatedPositionView").model_validate(position)


@pytest.mark.parametrize(
    ("origin", "basis", "valid"),
    [
        ("SIMULATED", "OWN", True),
        ("XM_DEMO", "INTENT", True),
        ("EXTERNAL_HISTORICAL", "OWN", True),
        ("UNKNOWN", "UNKNOWN", True),
        ("UNKNOWN", "OWN", False),
        ("SIMULATED", "UNKNOWN", False),
    ],
)
def test_an_unknown_origin_goes_with_an_unknown_basis_and_only_then(origin: str, basis: str, valid: bool) -> None:
    model = _model("ProvenanceView")
    if valid:
        assert model.model_validate({"origin": origin, "basis": basis}).model_dump(mode="json") == {
            "origin": origin,
            "basis": basis,
        }
    else:
        with pytest.raises(ValidationError):
            model.model_validate({"origin": origin, "basis": basis})


# --- Le module de la phase 1 ne lit rien ----------------------------------------------------------------------------

ALLOWED_IMPORTS = frozenset({"__future__", "typing", "traderia.api.schemas"})
FORBIDDEN_NAMES = frozenset(
    {"open", "exec", "eval", "compile", "__import__", "getattr", "globals", "environ", "getenv"}
)


def _imported_modules(tree: ast.AST) -> list[str]:
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            found.append("." * node.level + (node.module or ""))
    return found


def test_the_phase_one_module_imports_only_the_schemas() -> None:
    tree = ast.parse(MODULE_FILE.read_text(encoding="utf-8"), filename=str(MODULE_FILE))
    assert [name for name in _imported_modules(tree) if name not in ALLOWED_IMPORTS] == []
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert (names | attributes) & FORBIDDEN_NAMES == set()
