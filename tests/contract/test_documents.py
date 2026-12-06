"""C6 et ADR 0026 : mandat (versions, expiration, resserrement), réarmement, déverrouillage du réel refusé."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.factories import NOW, mandate
from traderia.core import safety
from traderia.core.contracts import (
    REAL_UNLOCK_ACKNOWLEDGEMENT,
    AssetClass,
    CycleKind,
    FinancialCycle,
    GuardianRules,
    HoldingRules,
    KillSwitchLevel,
    ProfitOption,
    ProfitTargets,
    RealUnlockDocument,
    RearmDocument,
    RiskLimits,
    mandate_change_is_tightening,
)
from traderia.core.safety import RealTradingLockedError, ensure_real_trading_unlocked

# --- mandat --------------------------------------------------------------------------------------------------


def test_every_mandate_expires_within_366_days() -> None:
    with pytest.raises(ValidationError):
        mandate(valid_until=None)
    with pytest.raises(ValidationError, match="366"):
        mandate(valid_until=NOW + timedelta(days=367))
    with pytest.raises(ValidationError, match="suivre"):
        mandate(valid_until=NOW)


def test_version_chain_is_explicit() -> None:
    with pytest.raises(ValidationError, match="version 1"):
        mandate(version=2)
    with pytest.raises(ValidationError, match="précédente"):
        mandate(version=3, supersedes_version=1)
    assert mandate(version=2, supersedes_version=1).supersedes_version == 1
    with pytest.raises(ValidationError, match="version 1"):
        mandate(supersedes_version=1)


def test_wait_next_period_needs_a_periodic_cycle() -> None:
    wait = ProfitTargets(on_target=ProfitOption.WAIT_NEXT_PERIOD)
    with pytest.raises(ValidationError, match="période suivante"):
        mandate(targets=wait)
    assert mandate(targets=wait, cycle=FinancialCycle(kind=CycleKind.MONTHLY)).targets.on_target is wait.on_target


def v2(**over: Any) -> Any:
    return mandate(version=2, supersedes_version=1, **over)


def test_pure_tightening_applies_immediately() -> None:
    old = mandate(
        limits=RiskLimits(risk_per_trade=Decimal("0.05")), allowed_asset_classes=(AssetClass.METAL, AssetClass.FX_MAJOR)
    )
    tighter = v2(limits=RiskLimits(risk_per_trade=Decimal("0.02")), allowed_asset_classes=(AssetClass.METAL,))
    assert mandate_change_is_tightening(old, tighter)


@pytest.mark.parametrize(
    "over",
    [
        {"limits": RiskLimits(risk_per_trade=Decimal("0.03"))},
        {"limits": RiskLimits(risk_per_trade=Decimal("0.02"), max_positions=3)},
        {"limits": RiskLimits(risk_per_trade=Decimal("0.02"), capital_floor=Decimal("5"))},
        {"allowed_asset_classes": (AssetClass.METAL, AssetClass.CRYPTO)},
        {"account_refs": ("xm-demo-a", "xm-demo-b")},
        {"holding": HoldingRules(weekend_positions_allowed=True)},
        {"holding": HoldingRules(min_holding_seconds=30)},
        {"valid_until": NOW + timedelta(days=120)},
        {"cycle": FinancialCycle(kind=CycleKind.WEEKLY)},
        {"guardian": GuardianRules(on_heartbeat_stale="CLOSE_ALL")},
    ],
    ids=lambda o: next(iter(o)),
)
def test_anything_else_is_a_risk_increase_with_24h_delay(over: dict[str, Any]) -> None:
    assert not mandate_change_is_tightening(mandate(), v2(**over))


def test_unchanged_mandate_counts_as_tightening_and_other_mandate_never() -> None:
    assert mandate_change_is_tightening(mandate(), v2())
    assert not mandate_change_is_tightening(mandate(), mandate(mandate_id="other-demo"))


# --- réarmement ----------------------------------------------------------------------------------------------


def rearm(**over: Any) -> RearmDocument:
    base: dict[str, Any] = dict(
        document_id=uuid4(),
        issued_at=NOW,
        valid_until=NOW + timedelta(hours=2),
        account_refs=("xm-demo-a",),
        lock_command_id=uuid4(),
        lock_level=KillSwitchLevel.CLOSE_ALL_AND_LOCK,
        reason="incident analysé",
    )
    base.update(over)
    return RearmDocument.model_validate(base)


def test_rearm_targets_a_specific_lock_and_expires_within_24h() -> None:
    assert rearm().lock_level is KillSwitchLevel.CLOSE_ALL_AND_LOCK
    with pytest.raises(ValidationError, match="24 heures"):
        rearm(valid_until=NOW + timedelta(hours=25))
    with pytest.raises(ValidationError, match="arrêt effectif"):
        rearm(lock_level=KillSwitchLevel.NONE)


# --- déverrouillage du réel ----------------------------------------------------------------------------------


def unlock(**over: Any) -> RealUnlockDocument:
    base: dict[str, Any] = dict(
        document_id=uuid4(),
        issued_at=NOW,
        account_ref="xm-real-test",
        expected_login=1,
        expected_server="Fictitious-Server",
        valid_from=NOW,
        valid_until=NOW + timedelta(days=30),
        mandate_id="m1-real",
        mandate_version=1,
        acknowledgement=REAL_UNLOCK_ACKNOWLEDGEMENT,
    )
    base.update(over)
    return RealUnlockDocument.model_validate(base)


def test_real_unlock_window_is_at_most_30_days_and_needs_the_owner_acknowledgement() -> None:
    assert unlock().valid_until - unlock().valid_from == timedelta(days=30)
    with pytest.raises(ValidationError, match="30 jours"):
        unlock(valid_until=NOW + timedelta(days=31))
    with pytest.raises(ValidationError):
        unlock(acknowledgement="ok")
    with pytest.raises(ValidationError):
        unlock(account_ref="xm-demo-a")


def test_real_trading_is_locked_by_code_whatever_the_documents() -> None:
    assert safety.REAL_TRADING_AVAILABLE is False
    unlock()  # un document bien formé ne change rien
    with pytest.raises(RealTradingLockedError):
        ensure_real_trading_unlocked()


def test_no_real_configuration_or_unlock_document_exists_in_the_repository() -> None:
    root = Path(__file__).resolve().parents[2]
    real_dir = root / "config" / "real"
    assert sorted(p.name for p in real_dir.iterdir()) == ["README.md"]
    suspicious = [p for p in root.joinpath("config").rglob("*") if "unlock" in p.name.lower()]
    assert suspicious == []


def test_signed_documents_refuse_inverted_or_premature_windows() -> None:
    with pytest.raises(ValidationError, match="valid_until doit suivre issued_at"):
        rearm(valid_until=NOW)
    with pytest.raises(ValidationError, match="valid_until doit suivre valid_from"):
        unlock(valid_until=NOW)
    with pytest.raises(ValidationError, match="après l'émission"):
        unlock(issued_at=NOW + timedelta(hours=1))
