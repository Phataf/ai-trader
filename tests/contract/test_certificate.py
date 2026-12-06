"""C7 : certificat lié à l'artefact exact ; le statut déclaré par l'émetteur ne compte pas."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from tests.factories import NOW, certificate, strategy
from traderia.core.contracts import Approach, DataOrigin, SizingBase, SizingRules, StrategyHorizon, ValidationStatus

SIZING = SizingRules()


def test_certificate_requires_forward_xm_data_sample_and_significance() -> None:
    assert certificate().decision == "PASSED"
    with pytest.raises(ValidationError, match="prospectives XM"):
        certificate(data_origins=(DataOrigin.EXTERNAL_HISTORICAL,))
    with pytest.raises(ValidationError, match="150"):
        certificate(n_trades=120)
    with pytest.raises(ValidationError, match="non établi"):
        certificate(p_value_holm=Decimal("0.08"))
    with pytest.raises(ValidationError, match="non établi"):
        certificate(edge_lower_bound_r=Decimal("-0.01"))
    with pytest.raises(ValidationError):
        certificate(alpha=Decimal("0.10"))
    assert certificate(decision="FAILED", p_value_holm=Decimal("0.4")).decision == "FAILED"


def test_passed_certificate_must_beat_the_random_control() -> None:
    with pytest.raises(ValidationError, match="témoin"):
        certificate(random_control_mean_net_r=None)
    with pytest.raises(ValidationError, match="témoin"):
        certificate(random_control_mean_net_r=Decimal("0.30"))


def test_certificate_validity_and_dates() -> None:
    with pytest.raises(ValidationError, match="90 jours"):
        certificate(expires_at=NOW + timedelta(days=91))
    with pytest.raises(ValidationError, match="précède l'émission"):
        certificate(window_end=NOW + timedelta(days=1), expires_at=NOW + timedelta(days=10))
    with pytest.raises(ValidationError, match="Holm"):
        certificate(p_value_holm=Decimal("0.001"))


def test_certificate_covers_only_the_exact_artifact_scope_and_risk() -> None:
    cert = certificate()
    ref = strategy()
    at = NOW + timedelta(days=1)
    assert cert.covers(ref, "XAUUSD", Decimal("0.10"), at, sizing=SIZING)
    assert not cert.covers(strategy(artifact_sha256="b" * 64), "XAUUSD", Decimal("0.10"), at, sizing=SIZING)
    assert not cert.covers(strategy(config_sha256="b" * 64), "XAUUSD", Decimal("0.10"), at, sizing=SIZING)
    assert not cert.covers(strategy(strategy_version="1.0.1"), "XAUUSD", Decimal("0.10"), at, sizing=SIZING)
    assert not cert.covers(strategy(horizon=StrategyHorizon.SWING), "XAUUSD", Decimal("0.10"), at, sizing=SIZING)
    assert not cert.covers(strategy(Approach.AGENT), "XAUUSD", Decimal("0.10"), at, sizing=SIZING)
    assert not cert.covers(ref, "EURUSD", Decimal("0.10"), at, sizing=SIZING)
    assert not cert.covers(ref, "XAUUSD", Decimal("0.20"), at, sizing=SIZING)
    assert not cert.covers(ref, "XAUUSD", Decimal("0.10"), NOW + timedelta(days=30), sizing=SIZING)
    assert not certificate(decision="FAILED", p_value_holm=Decimal("0.4")).covers(
        ref, "XAUUSD", Decimal("0.1"), at, sizing=SIZING
    )


def test_declared_status_does_not_matter() -> None:
    cert = certificate()
    at = NOW + timedelta(days=1)
    claims = strategy(declared_status=ValidationStatus.OFFENSIVE_QUALIFIED, artifact_sha256="9" * 64)
    assert not cert.covers(claims, "XAUUSD", Decimal("0.05"), at, sizing=SIZING)
    modest = strategy(declared_status=ValidationStatus.DRAFT)
    assert cert.covers(modest, "XAUUSD", Decimal("0.05"), at, sizing=SIZING)


def test_acceptance_tests_never_qualify() -> None:
    with pytest.raises(ValidationError, match="recette"):
        certificate(approach=Approach.ACCEPTANCE_TEST)


def test_certificate_covers_only_the_qualified_sizing_rules() -> None:
    cert = certificate(max_cap_multiple=Decimal("2"))
    at = NOW + timedelta(days=1)
    risk = Decimal("0.10")
    assert cert.covers(strategy(), "XAUUSD", risk, at, sizing=SizingRules(cap_multiple=Decimal("2")))
    assert not cert.covers(strategy(), "XAUUSD", risk, at, sizing=SizingRules(cap_multiple=Decimal("3")))
    other_base = SizingRules(base=next(b for b in SizingBase if b is not SizingBase.CAPPED_CAPITAL))
    assert not cert.covers(strategy(), "XAUUSD", risk, at, sizing=other_base)
