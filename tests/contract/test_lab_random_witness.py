"""ADR 0047 : déclaration structurée du témoin aléatoire dans ``ExperimentSpec`` (critère R7).

- ``RandomWitnessDeclaration``, contrat figé, en version 1 ; ``ExperimentSpec`` passe en version 2.
- ``ExperimentSpec.random_witness`` est facultatif et **omis de toute forme sérialisée quand il vaut ``None``** : une
  spécification sans témoin garde, octet pour octet, ses empreintes d'avant l'ADR. Les valeurs épinglées ci-dessous ont
  été calculées sur ``main`` (``d9e9e4d``) avant le changement.
- Présent, le champ entre dans ``spec_sha256`` ; il n'existe que pour un ``STRATEGY_BACKTEST``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from traderia.core import contracts
from traderia.core.contracts import FROZEN_V1
from traderia.core.contracts.lab import ExperimentSpec, RandomWitnessDeclaration
from traderia.lab.registry import spec_digest
from traderia.lab.registry.canonical import unsigned_canonical_json

# Spécification de référence, sans témoin structuré : toutes ses valeurs sont écrites ici, en dur.
REFERENCE: dict[str, Any] = {
    "experiment_id": UUID("01900000-0000-7000-8000-0000000000a7"),
    "registered_at": datetime(2026, 12, 6, 12, 0, tzinfo=UTC),
    "registered_by": "LAB_AGENT",
    "title": "Cassure d'ouverture sur l'or",
    "kind": "STRATEGY_BACKTEST",
    "hypothesis": "La cassure du range d'ouverture de Londres a un gain net positif après coûts.",
    "hypothesis_origin": "REPLICATION",
    "family": "orb-2026",
    "purpose": "EXPLORATORY",
    "primary_test": {
        "metric": "mean-r",
        "statistic": "mean-r-t-test",
        "alternative": "GREATER",
        "alpha": 0.1,
        "correction": "BENJAMINI_HOCHBERG",
    },
    "metrics": ("mean-r", "win-rate", "max-drawdown-r"),
    "strategy_id": "xau-orb-london",
    "strategy_version": "1.0.0",
    "data_origins": ("EXTERNAL_HISTORICAL",),
    "datasets": (
        {
            "dataset_id": "ext-m1-metals-fx",
            "version": "1.0.0",
            "content_sha256": "a" * 64,
            "data_origin": "EXTERNAL_HISTORICAL",
            "price_source": "ext-public-feed",
            "symbols": ("XAUUSD", "EURUSD"),
        },
    ),
    "split": {
        "holdout_id": "ext-m1-2026-test",
        "holdout_symbols": ("XAUUSD",),
        "start": datetime(2025, 11, 1, 12, 0, tzinfo=UTC),
        "train_end": datetime(2026, 5, 20, 12, 0, tzinfo=UTC),
        "validation_end": datetime(2026, 8, 28, 12, 0, tzinfo=UTC),
        "end": datetime(2026, 11, 6, 12, 0, tzinfo=UTC),
        "embargo_trading_days": 2,
    },
    "sample_description": "Toutes les séances de Londres de la période, coûts de base et majorés.",
    "min_sample": 150,
    "min_sample_unit": "TRADES",
    "success_criteria": "Gain net > 0 après coûts majorés, sur deux sous-périodes sur trois.",
    "failure_criteria": "Gain net <= 0 après coûts de base.",
    "futility_rule": "Après 100 trades, borne haute à 90 % sous zéro.",
    "cost_assumptions": "spread horaire observé, glissement 0,05, commission nulle",
    "cost_stress": {},
    "seed": 20261206,
}

# Calculées sur main (d9e9e4d), avant l'ADR 0047.
PINNED_SPEC_SHA256 = "f101841d8361b002df815e04bd4dd848a16c3870e3218325450500546c8335b3"
PINNED_PAYLOAD_SHA256 = "d240070307766bb6e76807c2fce2b1c7c4d7ef73e95647c129b19ad6925e6427"
PINNED_JSON_SHA256 = "9c0228a6eb9280ccadd44d7db2a36e46162317df00e90b382293b65cefdad29c"
PINNED_KEYS = frozenset(
    {
        "claim",
        "compute_budget_seconds",
        "cost_assumptions",
        "cost_stress",
        "data_origins",
        "datasets",
        "experiment_id",
        "failure_criteria",
        "family",
        "futility_rule",
        "hypothesis",
        "hypothesis_origin",
        "kind",
        "knowledge_ids",
        "metrics",
        "min_sample",
        "min_sample_unit",
        "model_budget_usd",
        "model_refs",
        "parent_experiment_id",
        "primary_test",
        "purpose",
        "registered_at",
        "registered_by",
        "sample_description",
        "seed",
        "spec_sha256",
        "split",
        "strategy_id",
        "strategy_version",
        "success_criteria",
        "title",
    }
)

WITNESS: dict[str, Any] = {
    "timeframe": "M15",
    "lookback": 20,
    "probability": "0.05",
    "stop_ranges": "2",
    "target_ranges": "2",
}


def registered(**changes: Any) -> ExperimentSpec:
    spec = ExperimentSpec.model_validate({**REFERENCE, **changes})
    return spec.model_copy(update={"spec_sha256": spec_digest(spec)})


# --- empreintes épinglées : rien ne bouge sans témoin structuré -------------------------------------------------------


def test_a_spec_without_a_witness_keeps_its_pinned_spec_sha256() -> None:
    assert registered().spec_sha256 == PINNED_SPEC_SHA256


def test_a_spec_without_a_witness_keeps_its_exact_registry_payload() -> None:
    payload = unsigned_canonical_json(registered())  # texte exact écrit dans lab.experiments.payload
    assert hashlib.sha256(payload).hexdigest() == PINNED_PAYLOAD_SHA256
    assert b"random_witness" not in payload


def test_no_serialised_form_carries_an_absent_witness() -> None:
    spec = registered()
    assert spec.random_witness is None
    assert set(spec.model_dump(mode="python")) == PINNED_KEYS
    assert set(spec.model_dump(mode="json")) == PINNED_KEYS
    as_json = spec.model_dump_json()
    assert set(json.loads(as_json)) == PINNED_KEYS
    assert hashlib.sha256(as_json.encode("utf-8")).hexdigest() == PINNED_JSON_SHA256


def test_an_old_payload_without_the_key_reads_back_with_no_witness() -> None:
    payload = unsigned_canonical_json(registered()).decode("utf-8")
    spec = ExperimentSpec.model_validate_json(payload)
    assert spec.random_witness is None
    assert spec_digest(spec) == PINNED_SPEC_SHA256


# --- témoin présent : scellé par spec_sha256 --------------------------------------------------------------------------


def test_a_declared_witness_enters_the_digest_and_the_canonical_form() -> None:
    spec = registered(random_witness=WITNESS)
    assert spec.random_witness == RandomWitnessDeclaration.model_validate(WITNESS)
    assert spec.spec_sha256 != PINNED_SPEC_SHA256
    assert spec.spec_sha256 == spec_digest(spec)
    document = json.loads(unsigned_canonical_json(spec))
    assert document["random_witness"] == {
        "lookback": 20,
        "probability": "0.05",
        "stop_ranges": "2",
        "target_ranges": "2",
        "timeframe": "M15",
    }
    assert registered(random_witness={**WITNESS, "lookback": 21}).spec_sha256 != spec.spec_sha256


def test_a_declared_witness_survives_a_json_round_trip() -> None:
    spec = registered(random_witness={**WITNESS, "target_ranges": None})
    again = ExperimentSpec.model_validate_json(spec.model_dump_json())
    assert again == spec
    assert again.random_witness is not None and again.random_witness.target_ranges is None
    assert spec_digest(again) == spec.spec_sha256


# --- contrat RandomWitnessDeclaration ---------------------------------------------------------------------------------


def test_a_valid_declaration() -> None:
    declaration = RandomWitnessDeclaration.model_validate(WITNESS)
    assert declaration.probability == Decimal("0.05")
    assert declaration.stop_ranges == Decimal(2)
    assert RandomWitnessDeclaration.model_validate({**WITNESS, "probability": "1"}).probability == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"timeframe": "M30"},
        {"lookback": 0},
        {"lookback": True},
        {"lookback": "20"},
        {"probability": "0"},
        {"probability": "1.01"},
        {"probability": "NaN"},
        {"stop_ranges": "0"},
        {"stop_ranges": "-1"},
        {"target_ranges": "0"},
        {"seed": 7},
    ],
    ids=lambda c: next(iter(c)) + "=" + str(next(iter(c.values()))),
)
def test_a_declaration_outside_its_rules_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RandomWitnessDeclaration.model_validate({**WITNESS, **changes})


def test_every_field_is_required_and_the_declaration_is_immutable() -> None:
    for key in WITNESS:
        with pytest.raises(ValidationError):
            RandomWitnessDeclaration.model_validate({k: v for k, v in WITNESS.items() if k != key})
    declaration = RandomWitnessDeclaration.model_validate(WITNESS)
    with pytest.raises(ValidationError):
        declaration.lookback = 5  # type: ignore[misc]


@pytest.mark.parametrize("kind", ["EVENT_STUDY", "REGIME", "OTHER"])
def test_the_witness_belongs_to_a_strategy_backtest_only(kind: str) -> None:
    assert ExperimentSpec.model_validate({**REFERENCE, "kind": kind}).random_witness is None
    with pytest.raises(ValidationError, match="STRATEGY_BACKTEST"):
        ExperimentSpec.model_validate({**REFERENCE, "kind": kind, "random_witness": WITNESS})


# --- versions et schémas ----------------------------------------------------------------------------------------------


def test_versions_and_frozen_list() -> None:
    assert ExperimentSpec.CONTRACT_VERSION == 2
    assert RandomWitnessDeclaration.CONTRACT_VERSION == 1
    assert RandomWitnessDeclaration in FROZEN_V1
    assert "RandomWitnessDeclaration" in contracts.__all__


def test_the_schema_offers_the_optional_field() -> None:
    schema = ExperimentSpec.model_json_schema(mode="validation")
    assert "random_witness" in schema["properties"]
    assert "random_witness" not in schema.get("required", [])
