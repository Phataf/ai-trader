"""Contrats du protocole 2 entre le connecteur et le gardien (ADR 0051), côté Python.

Les exemples de ``tests/fixtures/guardian_protocol_2/`` sont transcrits de la source MQL5, jamais produits par un
terminal : chaque contrat doit les lire tels quels et, relu puis écrit, rendre les mêmes champs dans le même ordre.
La forme de ``since_utc`` n'est fixée par aucun test ici : elle reste à l'arbitrage du propriétaire.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from traderia.core.contracts import GuardianConfig, GuardianStatus, Heartbeat, LockFile, Mandate, guardian
from traderia.core.contracts.guardian import PROTOCOL_VERSION, GuardianRules

pytestmark = pytest.mark.contract

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "guardian_protocol_2"
FLAGS = (
    "terminal_connected",
    "terminal_trade_allowed",
    "mql_trade_allowed",
    "account_trade_allowed",
    "account_trade_expert",
)


def fixture(name: str) -> dict[str, Any]:
    loaded = json.loads((FIXTURES / f"{name}.json").read_text(encoding="ascii"))
    assert isinstance(loaded, dict)
    return loaded


def refused(model: type[Any], document: dict[str, Any]) -> bool:
    try:
        model.model_validate(document)
    except ValidationError:
        return True
    return False


def test_the_protocol_moves_to_two_and_four_contracts_follow() -> None:
    assert PROTOCOL_VERSION == 2
    assert (GuardianStatus.CONTRACT_VERSION, Heartbeat.CONTRACT_VERSION, GuardianConfig.CONTRACT_VERSION) == (2, 2, 2)
    assert Mandate.CONTRACT_VERSION == 2  # le champ imbriqué ``guardian`` change la forme canonique signée
    assert LockFile.CONTRACT_VERSION == 1  # le verrou garde sa première forme (``protocol`` 1)


@pytest.mark.parametrize(
    ("model", "name"),
    [
        (GuardianStatus, "status_valid"),
        (GuardianStatus, "status_cannot_close"),
        (GuardianStatus, "status_other_magic"),
        (GuardianStatus, "status_other_version"),
        (GuardianConfig, "config_valid"),
        (GuardianConfig, "config_no_version"),
        (GuardianConfig, "config_other_version"),
        (Heartbeat, "heartbeat_with_lock_seen"),
        (Heartbeat, "heartbeat_without_lock_seen"),
        (Heartbeat, "heartbeat_with_fraction"),
        (LockFile, "lock_guardian"),
    ],
)
def test_each_example_is_read_and_written_with_the_same_fields_in_the_same_order(model: type[Any], name: str) -> None:
    document = fixture(name)
    written = model.model_validate(document).model_dump_json()
    assert written == json.dumps(document, separators=(",", ":"), ensure_ascii=True)


def test_the_status_adds_its_three_fields_between_the_configuration_and_the_events() -> None:
    names = list(GuardianStatus.model_fields)
    assert names[-5:] == ["config_sha256", "can_close", "trade_flags", "guardian_magic", "events"]
    flags = GuardianStatus.model_validate(fixture("status_valid")).trade_flags
    assert list(type(flags).model_fields) == list(FLAGS)


@pytest.mark.parametrize("field", ["can_close", "trade_flags", "guardian_magic"])
def test_each_new_status_field_is_required(field: str) -> None:
    document = fixture("status_valid")
    del document[field]
    assert refused(GuardianStatus, document)


@pytest.mark.parametrize("magic", [0, -1])
def test_the_guardian_magic_is_at_least_one(magic: int) -> None:
    assert refused(GuardianStatus, fixture("status_valid") | {"guardian_magic": magic})


def test_the_trade_flags_are_five_booleans_and_nothing_else() -> None:
    document = fixture("status_valid")
    assert refused(GuardianStatus, document | {"trade_flags": {**document["trade_flags"], "account_login": 1}})
    short = {key: value for key, value in document["trade_flags"].items() if key != "mql_trade_allowed"}
    assert refused(GuardianStatus, document | {"trade_flags": short})
    assert refused(GuardianStatus, document | {"trade_flags": {**document["trade_flags"], "mql_trade_allowed": "yes"}})


@pytest.mark.parametrize("flag", FLAGS)
def test_can_close_is_the_and_of_the_five_flags_and_any_inconsistency_is_refused(flag: str) -> None:
    document = fixture("status_valid")
    assert refused(
        GuardianStatus, document | {"trade_flags": {**document["trade_flags"], flag: False}}
    )  # can_close vrai
    off = fixture("status_cannot_close")
    assert off["can_close"] is False
    assert refused(GuardianStatus, off | {"can_close": True})  # un indicateur est faux


def test_a_status_of_protocol_one_is_not_read_as_protocol_two() -> None:
    assert refused(GuardianStatus, fixture("status_valid") | {"protocol": 1})
    assert refused(Heartbeat, fixture("heartbeat_without_lock_seen") | {"protocol": 1})
    assert refused(GuardianConfig, fixture("config_valid") | {"protocol": 1})


def test_a_lock_keeps_protocol_one_and_refuses_two() -> None:
    assert LockFile.model_validate(fixture("lock_guardian")).protocol == 1
    assert refused(LockFile, fixture("lock_guardian") | {"protocol": 2})


def test_the_heartbeat_must_say_which_lock_it_saw_even_when_it_saw_none() -> None:
    document = fixture("heartbeat_without_lock_seen")
    del document["lock_seen"]
    assert refused(Heartbeat, document)
    assert Heartbeat.model_validate(fixture("heartbeat_without_lock_seen")).lock_seen is None


def test_the_named_lock_is_two_texts_kept_as_written() -> None:
    seen = Heartbeat.model_validate(fixture("heartbeat_with_fraction")).lock_seen
    assert seen == guardian.LockSeen(origin="OWNER_CLI", since_utc="2026-12-21T12:00:00.123456Z")
    assert isinstance(seen.since_utc, str)  # comparé comme du texte, jamais relu en date


@pytest.mark.parametrize("origin", ["", "x" * 41])
def test_the_named_lock_origin_is_one_to_forty_characters(origin: str) -> None:
    document = fixture("heartbeat_with_lock_seen")
    assert refused(Heartbeat, document | {"lock_seen": {**document["lock_seen"], "origin": origin}})


def test_the_named_lock_has_exactly_two_fields() -> None:
    document = fixture("heartbeat_with_lock_seen")
    assert refused(Heartbeat, document | {"lock_seen": {"origin": "OWNER_CLI"}})
    assert refused(Heartbeat, document | {"lock_seen": {**document["lock_seen"], "level": "NONE"}})


def test_the_rules_carry_the_qualified_version_as_their_last_field_and_null_by_default() -> None:
    assert list(GuardianRules.model_fields)[-1] == "qualified_ea_version"
    assert GuardianRules().qualified_ea_version is None
    assert GuardianRules.CONTRACT_VERSION == 2
    assert GuardianRules(qualified_ea_version="0.3.0").qualified_ea_version == "0.3.0"


@pytest.mark.parametrize("text", ["", "x" * 17])
def test_the_qualified_version_is_one_to_sixteen_characters(text: str) -> None:
    with pytest.raises(ValidationError):
        GuardianRules(qualified_ea_version=text)


def test_a_mandate_without_the_new_field_in_its_rules_is_written_with_it_null() -> None:
    """La forme validée porte le champ, même nul : un mandat signé avant l'ADR ne repasse plus la vérification."""
    rules = json.loads(GuardianRules().model_dump_json())
    assert rules["qualified_ea_version"] is None
    assert list(rules)[-1] == "qualified_ea_version"
