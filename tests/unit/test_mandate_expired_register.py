"""Mandate expired: the register keeps counting the open positions, every entry stays refused (owner's decision).

The decision applies where the register's facts are produced. ``RegisterFacts.mandate`` is the last signed mandate of
the account, even expired (``DocumentRegistry.last_signed``), flagged by ``mandate_expired``; ``ControlFacts.mandate``
stays the mandate in force only, so the entry judge is unchanged. ``register_mandate`` is the one place that reads
``last_signed`` for the register: before the first mandate takes effect it gives nothing (``MANDATE_MISSING``), and a
tampered registry fails closed, never with ``None``.
"""

from __future__ import annotations

import ast
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from structlog.testing import capture_logs

from tests.control_service_support import A, World, entry_intent, judge_of, keeper_of, refresher_of, signed
from tests.factories import NOW, mandate
from tests.pg_support import Streams
from traderia.control.registry import mandate_registry
from traderia.control.risk.rules import RULE_MANDATE_IN_FORCE
from traderia.control_service.mandate_facts import RegisterMandate, register_mandate
from traderia.control_service.outcomes import Judged, NotJudgedCode, NotRefreshed, Refreshed, RefreshResult
from traderia.control_service.refresh import RegisterRefresher
from traderia.core.contracts import Mandate, RiskDecisionStatus
from traderia.core.signing import seal
from traderia.storage.chained_log import ChainIntegrityError

pytestmark = pytest.mark.unit

OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key()}
ID = "m1-demo"
SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"


def register(registry: Any, doc: Mandate, now: Any = NOW) -> Any:
    return registry.register(seal(doc, OWNER, "owner-2026", NOW - timedelta(hours=1)), KEYS, now=now)


# --- the facts: last signed mandate, even expired ---------------------------------------------------------------------


def test_after_expiry_the_register_mandate_is_the_last_signed_one_marked_expired(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, mandate(valid_until=NOW + timedelta(days=3)))
    found = register_mandate(reg, ID, NOW + timedelta(days=4))
    assert found is not None
    assert found.mandate.version == 1
    assert found.expired is True
    assert reg.active(ID, NOW + timedelta(days=4)) is None  # the entry path still sees no mandate


def test_while_in_force_the_register_mandate_is_the_active_one_not_expired(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    register(reg, mandate(valid_until=NOW + timedelta(days=3)))
    at = NOW + timedelta(days=1)
    active = reg.active(ID, at)
    assert active is not None
    assert register_mandate(reg, ID, at) == RegisterMandate(mandate=active, expired=False)


def test_nothing_before_the_first_mandate_takes_effect(streams: Streams) -> None:
    reg = mandate_registry(streams("registry-m"))
    assert register_mandate(reg, ID, NOW) is None
    register(reg, mandate(valid_from=NOW + timedelta(days=2)))
    assert register_mandate(reg, ID, NOW + timedelta(days=1)) is None


def test_a_tampered_registry_fails_closed_never_none(tmp_path: Path) -> None:
    path = tmp_path / "m.jsonl"
    reg = mandate_registry(path)
    register(reg, mandate(valid_until=NOW + timedelta(days=3)))
    path.write_text(path.read_text(encoding="utf-8").replace('"version":1', '"version":7'), encoding="utf-8")
    with pytest.raises(ChainIntegrityError):
        register_mandate(reg, ID, NOW + timedelta(days=4))


# --- the register keeps counting, the judge refuses -------------------------------------------------------------------


def expired_world() -> World:
    world = World(mandate=signed(valid_until=NOW - timedelta(minutes=1)))
    world.over["mandate_expired"] = True
    return world


def held_after_a_position(world: World, refresher: RegisterRefresher) -> RefreshResult:
    """A first state written, then a position of the mandate opens and the next state is published 5 s later."""
    assert isinstance(refresher.refresh(A), Refreshed)
    world.open()
    world.clock.advance(5)
    return refresher.refresh(A)


def test_an_expired_mandate_keeps_the_register_and_says_so() -> None:
    world = expired_world()
    refresher = refresher_of(world, keeper_of(world))
    with capture_logs() as logs:
        result = held_after_a_position(world, refresher)
    assert isinstance(result, Refreshed), result
    assert result.mandate_expired is True
    assert len(world.store.states) == 2, "the register state is written before and after the position opens"
    entries = [e for e in logs if e["event"] == "register_refresh_expired_mandate"]
    assert len(entries) == 2
    for entry in entries:
        assert entry["log_level"] == "warning"
        assert set(entry) == {"event", "log_level", "mandate_id"}
        assert entry["mandate_id"] == world.mandate.mandate_id


def test_a_mandate_in_force_is_not_reported_expired() -> None:
    world = World()
    with capture_logs() as logs:
        result = held_after_a_position(world, refresher_of(world, keeper_of(world)))
    assert isinstance(result, Refreshed) and result.mandate_expired is False
    assert not [e for e in logs if e["event"] == "register_refresh_expired_mandate"]


def test_with_the_register_kept_every_entry_is_still_refused() -> None:
    world = expired_world()
    keeper = keeper_of(world)
    assert isinstance(held_after_a_position(world, refresher_of(world, keeper)), Refreshed)
    judged = judge_of(world, keeper).judge(entry_intent(world))
    assert isinstance(judged, Judged), judged
    assert judged.risk.status is RiskDecisionStatus.REJECTED
    [check] = [c for c in judged.risk.checks if c.rule_id == RULE_MANDATE_IN_FORCE]
    assert check.passed is False


def test_no_mandate_at_all_still_stops_the_refresh() -> None:
    world = World()
    world.over["mandate"] = None
    result = refresher_of(world, keeper_of(world)).refresh(A)
    assert isinstance(result, NotRefreshed)
    assert result.code is NotJudgedCode.MANDATE_MISSING


# --- where last_signed is read ----------------------------------------------------------------------------------------


def test_the_judge_never_reads_the_register_mandate() -> None:
    tree = ast.parse((SRC / "control_service" / "judge.py").read_text(encoding="utf-8"))
    imported = {node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)} | {
        alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names
    }
    assert "traderia.control_service.mandate_facts" not in imported
    assert "mandate_expired" not in (SRC / "control_service" / "judge.py").read_text(encoding="utf-8")
