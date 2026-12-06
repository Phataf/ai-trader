"""Registres anti-rejeu des mandats et des budgets globaux (jalon 1.1, étape 5 ; ADR 0023 et 0030)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.factories import NOW, mandate
from traderia.config import DocumentRefusedError
from traderia.control.registry import (
    RegistryRefusedError,
    global_budget_registry,
    mandate_registry,
)
from traderia.core.contracts import GlobalLossBudget, Mandate, RiskLimits, SignedEnvelope
from traderia.core.ports import ClockRegressionError
from traderia.core.signing import SignatureError, seal
from traderia.storage.chained_log import ChainIntegrityError

OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key()}
DAY = timedelta(hours=24)


def signed(doc: Mandate | GlobalLossBudget, signed_at_offset: timedelta = timedelta(0)) -> SignedEnvelope:
    return seal(doc, OWNER, "owner-2026", NOW - timedelta(hours=1) + signed_at_offset)


def register(registry: Any, doc: Mandate | GlobalLossBudget, now: Any = NOW, **kw: Any) -> Any:
    return registry.register(signed(doc, **kw), KEYS, now=now)


def v(version: int, **over: Any) -> Mandate:
    base: dict[str, Any] = {"version": version, "supersedes_version": version - 1 if version > 1 else None}
    base.update(over)
    return mandate(**base)


def tighter(version: int) -> Mandate:
    return v(version, limits=RiskLimits(risk_per_trade=Decimal("0.01")))


def looser(version: int) -> Mandate:
    return v(version, limits=RiskLimits(risk_per_trade=Decimal("0.03")))


def test_first_version_waits_for_the_delay_measured_on_service_clock(tmp_path: Path) -> None:
    reg = mandate_registry(tmp_path / "mandates.jsonl")
    entry = register(reg, v(1))
    assert entry.effective_at == NOW + DAY  # reçu à NOW : 24 heures sur l'horloge du service, jamais signed_at
    assert reg.active("m1-demo", NOW + DAY - timedelta(seconds=1)) is None
    active = reg.active("m1-demo", NOW + DAY)
    assert active is not None and active.version == 1


def test_tightening_applies_immediately_increase_after_delay(tmp_path: Path) -> None:
    reg = mandate_registry(tmp_path / "m.jsonl")
    register(reg, v(1))
    t1 = NOW + DAY
    assert register(reg, tighter(2), now=t1).effective_at == t1
    assert reg.active("m1-demo", t1).version == 2  # type: ignore[union-attr]
    entry = register(reg, v(3), now=t1 + timedelta(hours=1))  # retour à 0.02 : hausse
    assert entry.effective_at == t1 + timedelta(hours=1) + DAY
    assert reg.active("m1-demo", t1 + timedelta(hours=2)).version == 2  # type: ignore[union-attr]
    assert reg.active("m1-demo", entry.effective_at).version == 3  # type: ignore[union-attr]


def test_tightening_of_a_pending_increase_is_not_immediate(tmp_path: Path) -> None:
    """v2 (hausse) en attente ; v3 resserre v2 mais reste au-dessus de v1 en vigueur : délai."""
    reg = mandate_registry(tmp_path / "m.jsonl")
    register(reg, v(1, limits=RiskLimits(risk_per_trade=Decimal("0.01"))))
    t1 = NOW + DAY
    register(reg, v(2, limits=RiskLimits(risk_per_trade=Decimal("0.03"))), now=t1)
    entry = register(reg, v(3, limits=RiskLimits(risk_per_trade=Decimal("0.02"))), now=t1 + timedelta(hours=1))
    assert entry.effective_at == t1 + timedelta(hours=1) + DAY


@pytest.mark.parametrize(
    ("second", "reason"),
    [
        (lambda: v(1), "déjà enregistrée"),
        (lambda: v(4), "succède"),
        (lambda: v(2, mandate_id="other-demo"), "version 1"),
    ],
)
def test_replays_old_versions_and_gaps_are_refused(tmp_path: Path, second: Any, reason: str) -> None:
    reg = mandate_registry(tmp_path / "m.jsonl")
    register(reg, v(1))
    register(reg, looser(2), now=NOW + timedelta(hours=1))
    with pytest.raises(RegistryRefusedError, match=reason):
        register(reg, second(), now=NOW + timedelta(hours=2))


def test_same_envelope_twice_is_a_replay(tmp_path: Path) -> None:
    reg = mandate_registry(tmp_path / "m.jsonl")
    envelope = signed(v(1))
    reg.register(envelope, KEYS, now=NOW)
    with pytest.raises(RegistryRefusedError, match="rejeu"):
        reg.register(envelope, KEYS, now=NOW + timedelta(minutes=1))


def test_old_mandate_is_refused_after_restart(tmp_path: Path) -> None:
    path = tmp_path / "m.jsonl"
    register(mandate_registry(path), v(1))
    register(mandate_registry(path), looser(2), now=NOW + timedelta(hours=1))
    restarted = mandate_registry(path)  # redémarrage du service
    with pytest.raises(RegistryRefusedError):
        register(restarted, v(1), now=NOW + timedelta(hours=2), signed_at_offset=timedelta(minutes=5))
    assert restarted.latest("m1-demo").version == 2  # type: ignore[union-attr]


def test_expired_registered_mandate_is_never_active_and_no_fallback(tmp_path: Path) -> None:
    reg = mandate_registry(tmp_path / "m.jsonl")
    register(reg, v(1, valid_until=NOW + timedelta(days=3)))
    assert reg.active("m1-demo", NOW + timedelta(days=2)) is not None
    assert reg.active("m1-demo", NOW + timedelta(days=3)) is None


def test_expired_document_cannot_be_registered(tmp_path: Path) -> None:
    reg = mandate_registry(tmp_path / "m.jsonl")
    with pytest.raises(DocumentRefusedError, match="expiré"):
        register(reg, v(1, valid_until=NOW + timedelta(days=1)), now=NOW + timedelta(days=2))


def test_unsigned_or_foreign_document_is_never_registered(tmp_path: Path) -> None:
    reg = mandate_registry(tmp_path / "m.jsonl")
    foreign = seal(v(1), Ed25519PrivateKey.generate(), "owner-2026", NOW)
    with pytest.raises(SignatureError):
        reg.register(foreign, KEYS, now=NOW)
    assert reg.entries() == []


def test_service_clock_regression_is_refused(tmp_path: Path) -> None:
    reg = mandate_registry(tmp_path / "m.jsonl")
    register(reg, v(1), now=NOW + timedelta(hours=5))
    with pytest.raises(ClockRegressionError):
        register(reg, looser(2), now=NOW)


def test_tampered_registry_fails_closed(tmp_path: Path) -> None:
    path = tmp_path / "m.jsonl"
    reg = mandate_registry(path)
    register(reg, v(1))
    path.write_text(path.read_text(encoding="utf-8").replace('"version":1', '"version":7'), encoding="utf-8")
    with pytest.raises(ChainIntegrityError):
        reg.active("m1-demo", NOW + DAY)


def test_global_budget_decrease_is_immediate_increase_delayed(tmp_path: Path) -> None:
    reg = global_budget_registry(tmp_path / "budgets.jsonl")

    def budget(version: int, total: int) -> GlobalLossBudget:
        return GlobalLossBudget(
            budget_id="owner-real",
            version=version,
            supersedes_version=version - 1 if version > 1 else None,
            issued_at=NOW - timedelta(days=1),
            valid_from=NOW,
            total_usd=Decimal(total),
        )

    register(reg, budget(1, 100))
    t1 = NOW + DAY
    assert register(reg, budget(2, 80), now=t1).effective_at == t1
    entry = register(reg, budget(3, 150), now=t1 + timedelta(hours=1))
    assert entry.effective_at == t1 + timedelta(hours=1) + DAY
    assert reg.active("owner-real", t1 + timedelta(hours=2)).total_usd == 80  # type: ignore[union-attr]
