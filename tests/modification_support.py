"""AC1-18 pour les tests qui ne portent pas sur cette règle : journal lisible, aucune modification antérieure de la
position. Les tests de la règle elle-même sont dans ``tests/unit/test_mt5_modification_interval.py``."""

from __future__ import annotations

from datetime import timedelta

from traderia.mt5.modifications import Modifications


def no_previous_modification() -> Modifications:
    return Modifications(interval=timedelta(seconds=10), last_stop_move=lambda account_ref, ticket, excluding: None)
