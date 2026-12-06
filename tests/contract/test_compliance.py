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
