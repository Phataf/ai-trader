"""ADR 0024 : limites hiérarchiques des requêtes ; la configuration livrée est valide et garde les plafonds globaux."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from traderia.core.contracts import RateLimitPolicy, RequestCategory, TokenBucket, TradingMode

CONFIG = Path(__file__).resolve().parents[2] / "config" / "compliance.yaml"


def load() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))["compliance"]
    return data


def test_shipped_configuration_is_valid() -> None:
    policy = RateLimitPolicy.model_validate(load())
    trade = policy.system[RequestCategory.TRADE]
    assert (trade.per_second, trade.burst, trade.per_minute) == (Decimal("1"), 3, 60)
    assert policy.system[RequestCategory.HISTORY].per_second == Decimal("5")
    assert policy.per_symbol[RequestCategory.PRICE_POLL].per_second == Decimal("1")
    assert policy.modification_min_interval_seconds_per_position == 10
    assert policy.inter_account_opposite_positions[TradingMode.REAL] == "reject"


def test_static_shares_never_exceed_the_parent_level() -> None:
    data = load()
    data["max_terminals_per_vps"] = 4  # 4 x 0.33 > 1 requête de trading par seconde
    with pytest.raises(ValidationError, match="somme des parts"):
        RateLimitPolicy.model_validate(data)


def test_child_above_parent_is_refused() -> None:
    data = load()
    data["per_account"]["TRADE"] = {"per_second": "1", "burst": 3, "per_minute": 60}
    with pytest.raises(ValidationError, match=r"per_account.TRADE"):
        RateLimitPolicy.model_validate(data)


def test_every_level_covers_every_category() -> None:
    data = load()
    del data["per_terminal"]["INFO"]
    with pytest.raises(ValidationError, match="chaque catégorie"):
        RateLimitPolicy.model_validate(data)


def test_price_polling_interval_is_enforced_per_symbol() -> None:
    data = load()
    data["per_symbol"]["PRICE_POLL"] = {"per_second": "2", "burst": 1, "per_minute": 60}
    with pytest.raises(ValidationError, match="intervalle minimal"):
        RateLimitPolicy.model_validate(data)


def test_real_opposite_positions_and_forbidden_practices_cannot_be_relaxed() -> None:
    data = load()
    data["inter_account_opposite_positions"]["REAL"] = "warn"
    with pytest.raises(ValidationError, match=r"67.4"):
        RateLimitPolicy.model_validate(data)
    data = load()
    data["forbidden_practices"] = ["martingale"]
    with pytest.raises(ValidationError, match="pratiques interdites"):
        RateLimitPolicy.model_validate(data)


def test_buckets_restart_empty() -> None:
    data = load()
    data["buckets_start_empty_after_restart"] = False
    with pytest.raises(ValidationError):
        RateLimitPolicy.model_validate(data)


def test_token_bucket_per_minute_is_consistent() -> None:
    with pytest.raises(ValidationError):
        TokenBucket(per_second=Decimal("0.5"), burst=1, per_minute=31)
    child = TokenBucket(per_second=Decimal("0.33"), burst=1, per_minute=19)
    assert child.fits_within(TokenBucket(per_second=Decimal("1"), burst=3, per_minute=60), shares=3)


# --- version 2 : ADR 0040 et amendement de l'ADR 0024, une seule montée --------------------------------------------


def v2(**over: Any) -> dict[str, Any]:
    """La configuration livrée, complétée comme le propose le chantier 1 à la coordination."""
    data = load()
    data.pop("policy_version", None)
    data["forbidden_practices"] = sorted({*data["forbidden_practices"], "same_account_hedging"})
    base: dict[str, Any] = {
        "policy_version": 2,
        "sender_shares": {"TRADE": {"guardian": 9, "connector": 9}, "INFO": {"guardian": 0, "connector": 199}},
        "exit_reserves": {"TRADE": {"burst": 0, "per_minute": 6}, "INFO": {"burst": 2, "per_minute": 81}},
    }
    return {**data, **base, **over}


def test_version_2_is_read_and_gives_the_approved_shares() -> None:
    policy = RateLimitPolicy.model_validate(v2())
    assert policy.policy_version == 2
    assert policy.connector_per_minute(RequestCategory.TRADE) == 9
    assert policy.ordinary_per_minute(RequestCategory.TRADE) == 3
    assert policy.ordinary_per_minute(RequestCategory.INFO) == 118
    assert policy.connector_per_minute(RequestCategory.HISTORY) == 99  # le gardien n'y a pas de part


def test_a_version_1_configuration_is_refused_never_completed() -> None:
    old = load()
    old.pop("policy_version", None)
    with pytest.raises(ValidationError):
        RateLimitPolicy.model_validate(old)
    with pytest.raises(ValidationError):
        RateLimitPolicy.model_validate(v2(policy_version=1))


def test_same_account_hedging_is_a_mandatory_forbidden_practice() -> None:
    data = v2()
    data["forbidden_practices"] = [p for p in data["forbidden_practices"] if p != "same_account_hedging"]
    with pytest.raises(ValidationError, match="same_account_hedging"):
        RateLimitPolicy.model_validate(data)


@pytest.mark.parametrize(
    "shares",
    [
        {"TRADE": {"guardian": 10, "connector": 10}, "INFO": {"guardian": 0, "connector": 199}},
        {"TRADE": {"guardian": 9, "connector": 9}, "INFO": {"guardian": 1, "connector": 199}},
        {"TRADE": {"guardian": 9, "connector": 9}},
        {"TRADE": {"guardian": 9}, "INFO": {"guardian": 0, "connector": 199}},
        {"TRADE": {"guardian": 9, "connector": 0}, "INFO": {"guardian": 0, "connector": 199}},
        {"TRADE": {"guardian": -1, "connector": 9}, "INFO": {"guardian": 0, "connector": 199}},
        {
            **{"TRADE": {"guardian": 9, "connector": 9}, "INFO": {"guardian": 0, "connector": 199}},
            "HISTORY": {"guardian": 0, "connector": 99},
        },
    ],
)
def test_the_two_senders_never_share_more_than_the_account(shares: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RateLimitPolicy.model_validate(v2(sender_shares=shares))


@pytest.mark.parametrize(
    "reserves",
    [
        {"TRADE": {"burst": 0, "per_minute": 9}, "INFO": {"burst": 2, "per_minute": 81}},  # tout le total
        {"TRADE": {"burst": 0, "per_minute": 0}, "INFO": {"burst": 2, "per_minute": 81}},  # nulle
        {"TRADE": {"burst": 1, "per_minute": 6}, "INFO": {"burst": 2, "per_minute": 81}},  # toute la rafale
        {"TRADE": {"burst": 0, "per_minute": 6}, "INFO": {"burst": 3, "per_minute": 81}},
        {"TRADE": {"burst": 0, "per_minute": 6}},  # les lectures sans réserve
        {"INFO": {"burst": 2, "per_minute": 81}},  # le trading sans réserve
        {
            "TRADE": {"burst": 0, "per_minute": 6},
            "INFO": {"burst": 2, "per_minute": 81},
            "HISTORY": {"burst": 0, "per_minute": 1},
        },
    ],
)
def test_the_exit_reserve_is_neither_empty_nor_everything(reserves: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        RateLimitPolicy.model_validate(v2(exit_reserves=reserves))


def test_no_ceiling_is_raised() -> None:
    policy = RateLimitPolicy.model_validate(v2())
    assert [policy.per_account[c].per_minute for c in (RequestCategory.TRADE, RequestCategory.INFO)] == [19, 199]
    assert [policy.system[c].per_minute for c in (RequestCategory.TRADE, RequestCategory.INFO)] == [60, 600]
    for category in (RequestCategory.TRADE, RequestCategory.INFO):
        assert policy.ordinary_per_minute(category) < policy.connector_per_minute(category)
        assert policy.connector_per_minute(category) <= policy.per_account[category].per_minute
