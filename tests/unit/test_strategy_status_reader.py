"""Statut d'une stratégie lu par le service de contrôle, sans base (ADR 0036, amendement 1, § 4).

Le moteur factice rend les lignes que rendrait ``tia.read_status_journal`` ; la fonction elle-même s'éprouve dans
``tests/integration/test_strategy_status_reader_pg.py``."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from structlog.testing import capture_logs

from tests.unit.test_lab_status import KEY, KEYS, SPEC, journal
from traderia.control_service.ports import HorizonPort, StrategyStatusPort
from traderia.core.contracts import StrategyHorizon, ValidationStatus
from traderia.core.ports import StatusJournalPort
from traderia.core.status_journal import JournalRow, VerifiedStatus, verify_status_journal
from traderia.storage.db import strategy_status
from traderia.storage.db.strategy_status import (
    PgStrategyStatuses,
    StrategyStatusError,
    StrategyStatusLinkLostError,
)

pytestmark = pytest.mark.unit

STRATEGY, VERSION = "xau-orb-london", "1.1.0"
FALLEN = "expérience 1 : résultat 2 invalidé depuis l'admission"


class JournalEngine:
    """Rend ``rows`` à l'appel de la fonction et garde chaque requête, dans l'ordre."""

    def __init__(self, rows: Sequence[Any] = (), error: Exception | None = None) -> None:
        self.rows = list(rows)
        self.error = error
        self.calls: list[tuple[str, Mapping[str, object] | None]] = []

    @contextmanager
    def begin(self) -> Iterator[JournalEngine]:
        yield self

    def execute(self, statement: Any, parameters: Mapping[str, object] | None = None) -> JournalEngine:
        sql = str(statement)
        self.calls.append((sql, parameters))
        if self.error is not None and not sql.startswith("SET LOCAL"):
            raise self.error
        return self

    def all(self) -> list[Any]:
        return self.rows


class ServerError(Exception):
    def __init__(self, sqlstate: str) -> None:
        super().__init__("texte de la base")
        self.sqlstate = sqlstate


def stored(rows: Sequence[JournalRow], *blocks: str | None, horizon: str = "INTRADAY") -> list[Any]:
    """Lignes de la fonction ; ``blocks`` : blocage de chaque ligne, vide par défaut."""
    texts = blocks or ("",) * len(rows)
    return [
        SimpleNamespace(**row.__dict__, spec_sha256=SPEC, registered_horizon=horizon, entry_block=block)
        for row, block in zip(rows, texts, strict=True)
    ]


def reader(engine: JournalEngine, time_limit: timedelta = timedelta(seconds=2)) -> PgStrategyStatuses:
    return PgStrategyStatuses(cast(Engine, engine), time_limit=time_limit)


def test_the_reader_is_what_the_judge_asks_for() -> None:
    statuses = reader(JournalEngine())
    ports: tuple[StatusJournalPort, StrategyStatusPort, HorizonPort] = (statuses, statuses, statuses)  # lu par mypy
    assert all(port is statuses for port in ports)


def test_an_admitted_version_whose_proofs_hold_has_no_block() -> None:
    rows, admitted = journal()
    status = reader(JournalEngine(stored(rows))).verified_status(STRATEGY, VERSION, KEYS)
    assert (status.status, status.change_id) == (ValidationStatus.DEMO_ADMITTED, admitted.change_id)
    assert not status.degraded and status.entry_block == ()


def test_a_fallen_proof_blocks_the_entries_and_the_journal_stays_sound() -> None:
    rows, _ = journal()
    with capture_logs() as logs:
        status = reader(JournalEngine(stored(rows, "", "", FALLEN))).verified_status(STRATEGY, VERSION, KEYS)
    assert status.status is ValidationStatus.DEMO_ADMITTED and not status.degraded
    assert status.entry_block == (FALLEN,)
    assert logs == []  # l'alerte appartient à celui qui relit à son rythme, pas à chaque lecture


def test_only_the_block_of_the_last_verified_line_counts() -> None:
    rows, _ = journal()
    status = reader(JournalEngine(stored(rows, FALLEN, FALLEN, ""))).verified_status(STRATEGY, VERSION, KEYS)
    assert status.entry_block == ()


def test_the_signatures_are_checked_here_with_the_keys_of_the_caller() -> None:
    """La base rend des lignes sans blocage : elle ne vérifie aucune signature, et n'est pas crue."""
    rows, _ = journal()
    refused: list[dict[str, Ed25519PublicKey]] = [{}, {"gate-2026": KEY.public_key()}]
    for keys in refused:
        status = reader(JournalEngine(stored(rows))).verified_status(STRATEGY, VERSION, keys)
        assert status.degraded and status.status is ValidationStatus.LAB_CANDIDATE


def test_a_version_without_a_line_has_no_status_and_no_horizon() -> None:
    statuses = reader(JournalEngine())
    status = statuses.verified_status(STRATEGY, VERSION, KEYS)
    assert (status.status, status.change_id, status.entry_block) == (None, None, ())
    assert statuses.registered_horizon(STRATEGY, VERSION) is None


def test_the_horizon_is_the_registered_one() -> None:
    rows, _ = journal()
    engine = JournalEngine(stored(rows, horizon="SWING"))
    assert reader(engine).registered_horizon(STRATEGY, VERSION) is StrategyHorizon.SWING


def test_each_reading_is_one_call_bounded_before_it_starts() -> None:
    """Posé dans la fonction, le délai ne bornerait pas l'appel en cours."""
    rows, _ = journal()
    for method, more in (("verified_status", (KEYS,)), ("registered_horizon", ())):
        engine = JournalEngine(stored(rows))
        getattr(reader(engine, timedelta(milliseconds=1500)), method)(STRATEGY, VERSION, *more)
        *limits, (sql, parameters) = engine.calls
        assert {text for text, _ in limits} == {"SET LOCAL lock_timeout = 1500", "SET LOCAL statement_timeout = 1500"}
        assert "tia.read_status_journal(" in sql
        assert parameters == {"strategy_id": STRATEGY, "version": VERSION}


def test_a_reading_without_a_limit_does_not_exist() -> None:
    for limit in (timedelta(), timedelta(seconds=-1)):
        with pytest.raises(ValueError, match="délai"):
            reader(JournalEngine(), limit)


@pytest.mark.parametrize(
    ("error", "lost"),
    [
        (DBAPIError("SELECT", {}, ServerError("57014")), False),
        (DBAPIError("SELECT", {}, ServerError("55P03")), False),
        (DBAPIError("SELECT", {}, ServerError("42501")), False),
        (PoolTimeoutError("QueuePool limit reached"), False),
        (OperationalError("SELECT", {}, ServerError("08006")), True),
        (OperationalError("SELECT", {}, Exception("texte de la base")), True),
    ],
    ids=["statement-cut", "lock-wait-cut", "right-refused", "pool-full", "link-lost", "link-lost-without-code"],
)
def test_a_failed_reading_is_never_a_status(error: Exception, lost: bool) -> None:
    """Base lente : statut illisible, pour cette stratégie seulement. Liaison perdue : dite à part."""
    statuses = reader(JournalEngine(error=error))
    for call in (
        lambda: statuses.verified_status(STRATEGY, VERSION, KEYS),
        lambda: statuses.registered_horizon(STRATEGY, VERSION),
    ):
        with pytest.raises(StrategyStatusError) as raised:
            call()
        assert isinstance(raised.value, StrategyStatusLinkLostError) is lost
        assert "texte de la base" not in str(raised.value)


def test_an_answer_that_cannot_be_read_is_never_a_free_way() -> None:
    rows, _ = journal()
    with pytest.raises(StrategyStatusError):
        reader(JournalEngine(stored(rows, "", "", None))).verified_status(STRATEGY, VERSION, KEYS)
    with pytest.raises(StrategyStatusError):
        reader(JournalEngine(stored(rows, horizon="YEARLY"))).registered_horizon(STRATEGY, VERSION)


def test_a_verified_line_that_is_not_among_the_lines_read_is_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """Son blocage est inconnu : ce n'est pas « aucun blocage »."""

    def elsewhere(*args: Any) -> VerifiedStatus:
        return replace(verify_status_journal(*args), change_id=uuid4())

    monkeypatch.setattr(strategy_status, "verify_status_journal", elsewhere)
    rows, _ = journal()
    with pytest.raises(StrategyStatusError, match="introuvable"):
        reader(JournalEngine(stored(rows))).verified_status(STRATEGY, VERSION, KEYS)


def test_a_journal_whose_first_line_is_refused_gives_no_status_and_stays_degraded() -> None:
    rows, _ = journal()
    unlinked = [replace(rows[0], previous_change_id=uuid4()), *rows[1:]]
    status = reader(JournalEngine(stored(unlinked, FALLEN, FALLEN, FALLEN))).verified_status(STRATEGY, VERSION, KEYS)
    assert status.degraded and (status.status, status.change_id) == (None, None)
