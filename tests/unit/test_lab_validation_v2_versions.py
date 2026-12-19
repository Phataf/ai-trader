"""Versions des seuils après N13-bis (demandes de Principal du 2026-12-16, 14:44:52Z) : la règle d'empreinte qui
ignore les champs absents laisse intacte l'empreinte épinglée de la version 1, et une expérience datée avant
l'adoption de la version 2 est jugée en version 1, de façon visible.

Limite connue (``docs/lab/validation.md``) : ``registered_at`` est fourni par l'appelant ; une date antidatée choisit
une version plus ancienne. Ce test rend cet effet visible, il ne le corrige pas : la correction est l'horodatage par
la base à l'enregistrement (incrément 7)."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import yaml

from traderia.core.signing import canonical_json
from traderia.lab.validation import load_validation_config
from traderia.lab.validation.config import DEFAULT_PATH, PINNED_SHA256, version_sha256

V1_DIGEST = "5b52c9e3ba42267dc9bea693eab4a0e518dfd799ffa33c559e5f7cdd675b9080"
V2_ADOPTED = datetime(2026, 12, 17, tzinfo=UTC)


def test_the_new_digest_rule_leaves_the_v1_digest_unchanged() -> None:
    raw = yaml.safe_load(DEFAULT_PATH.read_text(encoding="utf-8"))["versions"]["1"]
    thresholds = load_validation_config().versions["1"].thresholds
    hashed = thresholds.model_dump(mode="json", exclude_none=True)
    # Ce qui entre dans l'empreinte est exactement ce que la version 1 déclare : aucun champ ajouté par la version 2.
    assert set(hashed) == set(raw)
    assert set(hashed["random_baseline"]) == {"min_margin"}
    assert hashlib.sha256(canonical_json(hashed)).hexdigest() == V1_DIGEST
    assert version_sha256(thresholds) == PINNED_SHA256["1"] == V1_DIGEST


def test_a_registration_dated_before_v2_is_judged_with_v1() -> None:
    config = load_validation_config()
    before = config.for_registration(V2_ADOPTED - timedelta(seconds=1))
    assert (before.version, before.sha256) == ("1", V1_DIGEST)
    assert before.thresholds.protocol_v2 is False
    assert before.thresholds.random_baseline.seeds is None  # pas de distribution du témoin : l'échappée est visible
    after = config.for_registration(V2_ADOPTED)
    assert (after.version, after.thresholds.protocol_v2) == ("2", True)
