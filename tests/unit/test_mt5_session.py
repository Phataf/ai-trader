"""Session et reconnexion : attente croissante plafonnée avec gigue, pause et alerte au-delà de cinq tentatives en
dix minutes, arrêt sur erreur permanente, revérification du compte, réconciliation au démarrage et après reconnexion
(AC1-10), tentatives consignées dans le journal des budgets."""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta

import pytest

from tests.fake_broker_support import PASSWORD, make_broker
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import ACCOUNT_REF, FakeTime, demo_config, make_adapter
from traderia.core.contracts.compliance import ReconnectPolicy
from traderia.core.ports import InMemorySecretStore
from traderia.mt5.errors import Mt5LastError
from traderia.mt5.rate_limit import MemoryBudgetJournal
from traderia.mt5.session import (
    CONNECT_KEY,
    Backoff,
    ReconnectPendingError,
    SessionEventKind,
    SessionState,
    SessionSupervisor,
)

pytestmark = pytest.mark.unit

POLICY = ReconnectPolicy()


def supervisor(time: FakeTime | None = None, **kwargs: object) -> tuple[SessionSupervisor, SimulatedMt5, FakeTime]:
    time = time or FakeTime()
    broker = make_broker(connect=False)
    adapter, sim, _ = make_adapter(broker, time=time)
    secrets = InMemorySecretStore({f"{ACCOUNT_REF}.password": PASSWORD.reveal()})
    sup = SessionSupervisor(
        adapter,
        demo_config(),
        secrets,
        POLICY,
        monotonic=time.monotonic,
        sleep=time.sleep,
        rng=random.Random(7),  # noqa: S311 - gigue reproductible, aucun usage cryptographique
        **kwargs,  # type: ignore[arg-type]
    )
    return sup, sim, time


def test_backoff_grows_exponentially_with_bounded_jitter() -> None:
    backoff = Backoff(POLICY, random.Random(1))  # noqa: S311 - gigue reproductible
    delays = [backoff.next_delay() for _ in range(12)]
    for n, delay in enumerate(delays):
        base = min(300.0, 2.0**n)
        assert max(1.0, base * 0.75) - 1e-9 <= delay <= min(300.0, base * 1.25) + 1e-9
    assert delays[-1] <= 300
    backoff.reset()
    assert backoff.next_delay() <= 1.25


def test_start_and_reconnection_both_require_reconciliation() -> None:
    sup, sim, _ = supervisor()
    assert sup.reconciliation_required  # démarrage du processus : état du courtier inconnu
    sup.ensure_connected(max_wait_seconds=0)
    assert sup.state is SessionState.CONNECTED and sup.reconciliation_required
    sup.acknowledge_reconciliation()
    assert not sup.reconciliation_required
    sim.broker.lose_terminal()
    sup._broker.mark_lost()
    sup.ensure_connected(max_wait_seconds=0)
    assert sup.reconciliation_required
    assert [e.kind for e in sup.events] == [SessionEventKind.CONNECTED, SessionEventKind.RECONNECTED]
    assert sim.calls.count("account_info") >= 2  # compte revérifié à chaque connexion
    sup.acknowledge_reconciliation()
    assert not sup.reconciliation_required


def test_transient_failures_wait_progressively_then_pause_and_alert() -> None:
    sup, sim, time = supervisor()
    sim.refuse_initialize(int(Mt5LastError.RES_E_INTERNAL_FAIL_CONNECT))
    with pytest.raises(ReconnectPendingError) as info:
        sup.ensure_connected(max_wait_seconds=500)
    assert info.value.state is SessionState.PAUSED
    attempts = [e for e in sup.events if e.kind is SessionEventKind.ATTEMPT_FAILED]
    assert len(attempts) == POLICY.max_in_10_minutes  # jamais plus de 5 tentatives en dix minutes
    delays = [e.retry_in_seconds for e in attempts]
    assert all(d is not None for d in delays)
    assert delays == sorted(delays)  # type: ignore[type-var]
    pauses = [e for e in sup.events if e.kind is SessionEventKind.PAUSED]
    assert len(pauses) == 1 and pauses[0].alert
    assert sim.calls.count("initialize") == POLICY.max_in_10_minutes
    # La pause dure jusqu'à ce que la fenêtre de dix minutes se libère, puis les tentatives reprennent.
    sim.refuse_initialize(None)
    sup.ensure_connected(max_wait_seconds=700)
    assert sup.state is SessionState.CONNECTED
    assert time.now - 1000 >= 600


def test_permanent_error_stops_until_resume() -> None:
    sup, sim, _ = supervisor()
    sim.refuse_initialize(int(Mt5LastError.RES_E_AUTH_FAILED))
    with pytest.raises(ReconnectPendingError) as info:
        sup.ensure_connected(max_wait_seconds=10_000)
    assert info.value.state is SessionState.STOPPED
    assert sim.calls.count("initialize") == 1  # aucune nouvelle tentative
    assert sup.attempt() is SessionState.STOPPED
    assert sup.events[-1].alert
    sim.refuse_initialize(None)
    sup.resume()
    sup.ensure_connected(max_wait_seconds=0)
    assert sup.state is SessionState.CONNECTED


def test_attempt_does_nothing_before_the_retry_time() -> None:
    sup, sim, _ = supervisor()
    sim.refuse_initialize(int(Mt5LastError.RES_E_INTERNAL_FAIL_CONNECT))
    assert sup.attempt() is SessionState.WAITING
    assert sup.attempt() is SessionState.WAITING
    assert sim.calls.count("initialize") == 1


def test_secret_is_read_at_each_attempt_and_events_are_forwarded() -> None:
    seen: list[SessionEventKind] = []
    sup, _, _ = supervisor(on_event=lambda e: seen.append(e.kind))
    sup.ensure_connected(max_wait_seconds=0)
    assert seen == [SessionEventKind.CONNECTED]
    secret = str(PASSWORD.reveal())
    assert all(secret not in e.detail for e in sup.events)


# ---------------------------------------------------------- tentatives consignées : un redémarrage ne les efface pas

WALL = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)


def journaled(journal: MemoryBudgetJournal) -> tuple[SessionSupervisor, SimulatedMt5]:
    time = FakeTime()
    sup, sim, _ = supervisor(time, journal=journal, wall_clock=lambda: WALL + timedelta(seconds=time.now - 1000.0))
    return sup, sim


def test_previous_process_attempts_count_after_a_restart() -> None:
    journal = MemoryBudgetJournal()
    for age in (500, 400, 300, 200, 100):  # cinq tentatives du processus précédent dans les dix minutes
        journal.record((CONNECT_KEY,), WALL - timedelta(seconds=age))
    sup, sim = journaled(journal)
    assert sup.attempt() is SessionState.PAUSED
    assert "initialize" not in sim.calls
    assert sup.events[-1].kind is SessionEventKind.PAUSED and sup.events[-1].alert


def test_unreadable_journal_means_pause() -> None:
    journal = MemoryBudgetJournal()
    journal.broken = True
    sup, sim = journaled(journal)
    assert sup.attempt() is SessionState.PAUSED
    assert "initialize" not in sim.calls


def test_attempt_is_journaled_first_and_skipped_if_it_cannot_be() -> None:
    journal = MemoryBudgetJournal()
    sup, sim = journaled(journal)
    sup.ensure_connected(max_wait_seconds=0)
    assert [e.key for e in journal.entries] == [CONNECT_KEY]
    sup._broker.mark_lost()
    journal.broken = True
    assert sup.attempt() is SessionState.WAITING
    assert sim.calls.count("initialize") == 1  # tentative non consignée : non faite
    assert sup.events[-1].kind is SessionEventKind.ATTEMPT_FAILED and sup.events[-1].alert
