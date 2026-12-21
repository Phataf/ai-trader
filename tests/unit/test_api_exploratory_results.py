"""Écran « Résultats exploratoires » du MVP, phase 1 : tests rouges, écrits avant le code.

Route ``GET /api/v1/exploratory-results`` : une ligne par résultat du laboratoire, avec sa profondeur en jours de
bourse, son nombre de trades et sa provenance. Chaque ligne porte la mention « non admissible », sans condition :
aucun champ du dépôt ne dit qu'un résultat serait admissible, et l'écran n'en calcule aucun. Une note fixe en donne le
motif (porte statistique, ADR 0009).

En phase 1, aucun lecteur n'est branché : ``NOT_DEPLOYED`` et une liste vide. ``XM_REAL`` ne passe pas. Une valeur
inconnue reste nulle, jamais zéro.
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

ROUTE = f"{API_PREFIX}/exploratory-results"
BODY_FIELDS = {"meta", "availability", "results", "note"}
RESULT_FIELDS = {
    "result_id",
    "experiment_id",
    "completed_at",
    "status",
    "decision",
    "n_observations",
    "n_unit",
    "trade_count",
    "depth_trading_days",
    "data_origins",
    "provenance",
    "admissibility",
}
NOTE = "Résultat exploratoire : ni mesure XM, ni preuve pour la porte statistique (ADR 0009)."


def sample_result() -> dict[str, Any]:
    return {
        "result_id": "01890a5d-ac96-774b-bcce-b302099a8060",
        "experiment_id": "01890a5d-ac96-774b-bcce-b302099a8061",
        "completed_at": "2026-12-08T07:00:00Z",
        "status": "COMPLETED",
        "decision": "INCONCLUSIVE",
        "n_observations": 42,
        "n_unit": "TRADES",
        "trade_count": 42,
        "depth_trading_days": 120,
        "data_origins": ["EXTERNAL_HISTORICAL", "SIMULATED"],
        "provenance": {"origin": "SIMULATED", "basis": "OWN"},
        "admissibility": "NOT_ADMISSIBLE",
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


def test_the_route_serves_not_deployed_an_empty_list_and_the_fixed_note() -> None:
    body = _body()
    assert set(body) == BODY_FIELDS
    assert ResponseMeta.model_validate(body["meta"]).read_only is True
    assert body["availability"] == "NOT_DEPLOYED"
    assert body["results"] == []
    assert body["note"] == NOTE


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
    assert _model("ExploratoryResultsResponse") in RESPONSE_MODELS


def test_a_result_validates_with_exactly_the_fixed_fields() -> None:
    dumped = _model("ExploratoryResultView").model_validate(sample_result()).model_dump(mode="json")
    assert set(dumped) == RESULT_FIELDS
    assert dumped["admissibility"] == "NOT_ADMISSIBLE"


@pytest.mark.parametrize("value", ["ADMISSIBLE", "UNKNOWN", None])
def test_no_result_can_be_anything_but_not_admissible(value: str | None) -> None:
    result = sample_result()
    result["admissibility"] = value
    with pytest.raises(ValidationError):
        _model("ExploratoryResultView").model_validate(result)


def test_another_note_is_refused() -> None:
    meta = client().get(ROUTE).json()["meta"]
    body = {"meta": meta, "availability": "AVAILABLE", "results": [sample_result()], "note": "Admissible."}
    with pytest.raises(ValidationError):
        _model("ExploratoryResultsResponse").model_validate(body)


def test_unknown_depth_and_trade_count_stay_null() -> None:
    result = sample_result()
    result["n_unit"] = "OBSERVATIONS"
    result["trade_count"] = None
    result["depth_trading_days"] = None
    dumped = _model("ExploratoryResultView").model_validate(result).model_dump(mode="json")
    assert dumped["trade_count"] is None
    assert dumped["depth_trading_days"] is None


@pytest.mark.parametrize("field", ["n_observations", "trade_count", "depth_trading_days"])
def test_counts_are_never_negative(field: str) -> None:
    result = sample_result()
    result[field] = -1
    with pytest.raises(ValidationError):
        _model("ExploratoryResultView").model_validate(result)


def test_xm_real_never_passes_among_the_origins() -> None:
    result = sample_result()
    result["data_origins"] = ["XM_REAL"]
    with pytest.raises(ValidationError):
        _model("ExploratoryResultView").model_validate(result)


def test_xm_real_never_passes_as_the_provenance() -> None:
    result = sample_result()
    result["provenance"] = {"origin": "XM_REAL", "basis": "OWN"}
    with pytest.raises(ValidationError):
        _model("ExploratoryResultView").model_validate(result)


def test_a_result_names_at_least_one_origin() -> None:
    result = sample_result()
    result["data_origins"] = []
    with pytest.raises(ValidationError):
        _model("ExploratoryResultView").model_validate(result)


def test_unknown_fields_are_refused() -> None:
    result = sample_result()
    result["admissible"] = True
    with pytest.raises(ValidationError):
        _model("ExploratoryResultView").model_validate(result)
