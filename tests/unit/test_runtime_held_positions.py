"""Heure d'ouverture de chaque position, convertie à part (``traderia.runtime.held_positions``)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from structlog.testing import capture_logs

from tests.unit.test_control_positions_snapshot_read import position
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer
from traderia.runtime.held_positions import HeldPositions

pytestmark = pytest.mark.unit

A = "xm-demo-a"
OPENED = datetime(2027, 1, 4, 10, 0, tzinfo=UTC)
RAW = int(OPENED.timestamp()) * 1000


def test_a_raw_hour_outside_any_calendar_is_refused_for_that_position_only() -> None:
    held = HeldPositions(TimestampNormalizer(A, TimestampConvention.UTC), account_ref=A)
    read = held.of([replace(position(1), open_time_msc=2**62), replace(position(2), open_time_msc=RAW)])
    assert [(item.position_ticket, item.opened_at) for item in read] == [(1, None), (2, OPENED)]


def test_a_refused_position_that_is_gone_does_not_end_the_doubt() -> None:
    """L'arrêt demandé la ferme pendant le doute : personne n'a retrouvé d'heure."""
    held = HeldPositions(TimestampNormalizer(A, TimestampConvention.SERVER_LOCAL), account_ref=A)
    held.of([replace(position(1), open_time_msc=RAW)])
    with capture_logs() as logs:
        held.of([])
        held._normalizer = TimestampNormalizer(A, TimestampConvention.UTC)
        held.of([replace(position(2), open_time_msc=RAW)])  # une autre, dont l'heure n'a jamais été refusée
    assert logs == []


def test_each_hour_that_comes_back_is_told_by_its_ticket() -> None:
    held = HeldPositions(TimestampNormalizer(A, TimestampConvention.UTC), account_ref=A)
    lost, known = replace(position(1), open_time_msc=2**62), replace(position(2), open_time_msc=RAW)
    held.of([lost, replace(known, open_time_msc=2**62)])
    with capture_logs() as logs:
        held.of([lost, known])
    assert [(log["event"], log["position_tickets"]) for log in logs] == [("held_positions.opening_hour_back", [2])]


def test_a_refusal_is_told_when_it_starts_and_when_it_ends() -> None:
    doubtful, known = (
        TimestampNormalizer(A, TimestampConvention.SERVER_LOCAL),
        TimestampNormalizer(A, TimestampConvention.UTC),
    )
    held = HeldPositions(known, account_ref=A)
    told = []
    for normalizer, tickets in (
        (known, [1]),
        (doubtful, [1]),
        (doubtful, [1]),
        (doubtful, [1, 2]),
        (known, [1, 2]),
        (known, []),
    ):
        held._normalizer = normalizer
        with capture_logs() as logs:
            held.of([replace(position(ticket), open_time_msc=RAW) for ticket in tickets])
        told.append([(log["event"].removeprefix("held_positions."), log.get("position_tickets")) for log in logs])
    assert told == [
        [],
        [("opening_hour_refused", [1])],
        [],
        [("opening_hour_refused", [2])],
        [("opening_hour_back", [1, 2])],
        [],
    ]
