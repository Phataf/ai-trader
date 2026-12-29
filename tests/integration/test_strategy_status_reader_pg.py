"""Lecteur du statut sur une base jetable : ce que rend vraiment ``tia.read_status_journal`` (migration 0021)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest
from sqlalchemy import text

from tests.integration.test_lab_admission_evidence import KEYS, Base, S
from tests.pg_support import PgTestDatabase
from traderia.storage.db.strategy_status import (
    PgStrategyStatuses,
    StrategyStatusError,
    StrategyStatusLinkLostError,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def base(pg_db: PgTestDatabase) -> Iterator[Base]:
    with pg_db.child() as child:
        yield Base(child)


def reader(base: Base, role: str = "tia_control", limit: timedelta = timedelta(seconds=5)) -> PgStrategyStatuses:
    return PgStrategyStatuses(base.db.as_role(role), time_limit=limit)


def test_the_control_role_reads_the_status_and_sees_the_proof_fall(base: Base) -> None:
    statuses, version = reader(base), (base.strategy.strategy_id, base.strategy.version)
    assert statuses.verified_status(*version, KEYS).status is S.LAB_CANDIDATE
    base.admit()
    admitted = statuses.verified_status(*version, KEYS)
    assert admitted.status is S.DEMO_ADMITTED and not admitted.degraded and admitted.entry_block == ()
    assert statuses.registered_horizon(*version) is base.strategy.horizon

    base.invalidate(base.execution)
    fallen = statuses.verified_status(*version, KEYS)
    assert (fallen.status, fallen.change_id) == (admitted.status, admitted.change_id)  # aucune ligne nouvelle
    assert not fallen.degraded and fallen.entry_block == (base.shown_block(),)


def test_an_unknown_version_has_no_status(base: Base) -> None:
    statuses = reader(base)
    assert statuses.verified_status(base.strategy.strategy_id, "9.9.9", KEYS).status is None
    assert statuses.registered_horizon(base.strategy.strategy_id, "9.9.9") is None


def test_another_role_reads_nothing_and_it_is_not_a_lost_link(base: Base) -> None:
    with pytest.raises(StrategyStatusError) as raised:
        reader(base, "tia_exec").verified_status(base.strategy.strategy_id, base.strategy.version, KEYS)
    assert not isinstance(raised.value, StrategyStatusLinkLostError)


def test_a_blocked_reading_stops_at_its_limit_and_the_next_one_works(base: Base) -> None:
    statuses, version = reader(base, limit=timedelta(milliseconds=500)), base.strategy.version
    with base.db.engine.begin() as holder:
        holder.execute(text("LOCK TABLE lab.strategy_status_changes IN ACCESS EXCLUSIVE MODE"))
        with pytest.raises(StrategyStatusError) as raised:
            statuses.verified_status(base.strategy.strategy_id, version, KEYS)
        assert not isinstance(raised.value, StrategyStatusLinkLostError)
    later = reader(base).verified_status(base.strategy.strategy_id, version, KEYS)
    assert later.status is S.LAB_CANDIDATE
