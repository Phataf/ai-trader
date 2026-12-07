"""Validation statistique du laboratoire (jalon 2.4) : fenêtres chronologiques, statistiques, contrôle séquentiel,
walk-forward et décision. Bibliothèque standard seule, vérifiée contre des références publiées (décision du
propriétaire du 2026-12-07) ; référence : ``docs/lab/validation.md``.
"""

from __future__ import annotations

from .errors import SealedSegmentOverlapError, ValidationRuleError
from .splits import (
    MAX_EMBARGO_TRADING_DAYS,
    TRADING_DAY_HYPOTHESIS,
    HoldingPeriod,
    Purged,
    Segment,
    SplitSegments,
    Subperiod,
    TradingCalendar,
    WalkForwardMode,
    WalkForwardScheme,
    WalkForwardWindow,
    day_end,
    day_start,
    declared_subperiods,
    purge,
    split_segments,
    walk_forward,
    walk_forward_for_split,
    yearly_subperiods,
)

__all__ = [
    "MAX_EMBARGO_TRADING_DAYS",
    "TRADING_DAY_HYPOTHESIS",
    "HoldingPeriod",
    "Purged",
    "SealedSegmentOverlapError",
    "Segment",
    "SplitSegments",
    "Subperiod",
    "TradingCalendar",
    "ValidationRuleError",
    "WalkForwardMode",
    "WalkForwardScheme",
    "WalkForwardWindow",
    "day_end",
    "day_start",
    "declared_subperiods",
    "purge",
    "split_segments",
    "walk_forward",
    "walk_forward_for_split",
    "yearly_subperiods",
]
