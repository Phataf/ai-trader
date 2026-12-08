"""Déploiement des plafonds d'IA après la vérification fermée de l'autorisation (intégrité, phase 1).

Chaque test a sa propre base migrée : le jeu de plafonds est global à la base.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import text

from tests.pg_support import PgTestDatabase
from traderia.core.ports import FixedClock
from traderia.models_gateway.caps import AuthorizationRefusedError, file_sha256
from traderia.models_gateway.pg_ledger import deploy_caps, last_authorization_sha256

pytestmark = pytest.mark.integration

ROOT = Path(__file__).parents[2]
POLICY = ROOT / "config" / "models" / "budget.example.yaml"
SHIPPED = ROOT / "config" / "models" / "authorization.yaml"
CLOCK = FixedClock(datetime(2026, 12, 8, 12, tzinfo=UTC))
ZERO = 'paid_daily_usd_authorized: "0"\ndecided_on: 2026-12-07\ndecided_by: OWNER\n'


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as database:
        yield database


def _rows(db: PgTestDatabase) -> int:
    with db.as_role("tia_ops").connect() as connection:
        return int(connection.execute(text("SELECT count(*) FROM tia.model_budget_caps")).scalar_one())


def test_a_positive_authorization_writes_nothing(db: PgTestDatabase, tmp_path: Path) -> None:
    positive = tmp_path / "authorization.yaml"
    positive.write_text(ZERO.replace('"0"', '"5"'), encoding="utf-8")
    with pytest.raises(AuthorizationRefusedError, match="sans signature"):
        deploy_caps(db.as_role("tia_ops"), policy_path=POLICY, authorization_path=positive, clock=CLOCK)
    assert _rows(db) == 0


def test_a_missing_authorization_writes_nothing(db: PgTestDatabase, tmp_path: Path) -> None:
    with pytest.raises(AuthorizationRefusedError, match="absente"):
        deploy_caps(db.as_role("tia_ops"), policy_path=POLICY, authorization_path=tmp_path / "absent.yaml", clock=CLOCK)
    assert _rows(db) == 0


def test_the_shipped_zero_authorization_deploys_zero_caps_with_its_digest(db: PgTestDatabase) -> None:
    engine = db.as_role("tia_ops")
    first = deploy_caps(engine, policy_path=POLICY, authorization_path=SHIPPED, clock=CLOCK)
    assert first.previous_sha256 is None and first.authorized_usd == 0
    assert last_authorization_sha256(engine) == file_sha256(SHIPPED)
    with engine.connect() as connection:
        caps = connection.execute(text("SELECT DISTINCT cap_usd FROM tia.model_budget_caps")).scalars().all()
    assert caps == [0]
    again = deploy_caps(engine, policy_path=POLICY, authorization_path=SHIPPED, clock=CLOCK)
    assert again.previous_sha256 == first.sha256 and not again.changed_since_last_deployment


def test_a_changed_zero_authorization_is_reported_on_the_next_deployment(db: PgTestDatabase, tmp_path: Path) -> None:
    engine = db.as_role("tia_ops")
    deploy_caps(engine, policy_path=POLICY, authorization_path=SHIPPED, clock=CLOCK)
    edited = tmp_path / "authorization.yaml"
    edited.write_text(ZERO + 'note: "relue"\n', encoding="utf-8")
    report = deploy_caps(engine, policy_path=POLICY, authorization_path=edited, clock=CLOCK)
    assert report.changed_since_last_deployment and report.authorized_usd == 0
