"""Service du connecteur : fil d'appel réservé, garde d'environnement au démarrage, lectures attestées, commandes
refusées tant qu'une réconciliation est due, arrêt propre (session fermée dans le fil d'appel)."""

from __future__ import annotations

import random
import threading

import pytest

from tests.fake_broker_support import PASSWORD, make_broker
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import ACCOUNT_REF, FakeTime, demo_config, make_adapter
from traderia.core.contracts.compliance import ReconnectPolicy
from traderia.core.contracts.enums import DataOrigin, RequestCategory
from traderia.core.ports import InMemorySecretStore
from traderia.mt5.scheduler import CallPriority, PriorityCallScheduler
from traderia.mt5.service import ConnectorService, ReconciliationRequiredError
from traderia.mt5.session import SessionSupervisor

pytestmark = pytest.mark.unit


class EnvironmentRefusedError(RuntimeError):
    pass


class TickingTime(FakeTime):
    """Le temps simulé avance à chaque lecture : l'ordonnanceur, qui attend en temps réel, voit les budgets revenir."""

    def monotonic(self) -> float:
        self.now += 0.5
        return self.now


def service(guard_origins: tuple[DataOrigin, ...] = (DataOrigin.SIMULATED,)) -> tuple[ConnectorService, SimulatedMt5]:
    time = TickingTime()
    adapter, sim, _ = make_adapter(make_broker(connect=False), time=time)
    supervisor = SessionSupervisor(
        adapter,
        demo_config(),
        InMemorySecretStore({f"{ACCOUNT_REF}.password": PASSWORD.reveal()}),
        ReconnectPolicy(),
        monotonic=time.monotonic,
        sleep=time.sleep,
        rng=random.Random(3),  # noqa: S311 - gigue reproductible
    )

    def guard(origin: DataOrigin) -> None:
        if origin not in guard_origins:
            raise EnvironmentRefusedError(str(origin))

    return ConnectorService(adapter, supervisor, PriorityCallScheduler(adapter._limiter), guard), sim


def test_reads_are_attested_and_commands_wait_for_reconciliation() -> None:
    svc, sim = service()
    svc.start(connect_timeout_seconds=0)
    try:
        names, proof = svc.read(CallPriority.COLLECTION, RequestCategory.INFO, lambda b: b.symbol_names()).result(5)
        assert names and proof.data_origin is DataOrigin.SIMULATED and proof.session_epoch == 1
        refused = svc.command(RequestCategory.INFO, lambda b: b.account_info())
        with pytest.raises(ReconciliationRequiredError):  # démarrage : réconciliation due
            refused.result(5)
        svc.reconciliation(lambda b: b.positions()).result(5)
        svc.acknowledge_reconciliation().result(5)
        thread_ident = svc.command(RequestCategory.INFO, lambda b: threading.get_ident()).result(5)
        assert thread_ident != threading.get_ident()  # exécuté dans le fil d'appel
        with pytest.raises(ValueError, match="commande"):
            svc.read(CallPriority.COMMAND, RequestCategory.INFO, lambda b: None)
    finally:
        svc.stop()
    assert sim.shutdown_count >= 1 and sim.calls[-1] == "shutdown"


def test_environment_mismatch_refuses_to_start() -> None:
    svc, sim = service(guard_origins=())  # base qui refuse la provenance du port (ex. : opérationnelle, port simulé)
    with pytest.raises(EnvironmentRefusedError):
        svc.start(connect_timeout_seconds=0)
    assert sim.calls[-1] == "shutdown"
    svc.stop()  # sans effet une fois arrêté


def test_start_twice_is_refused() -> None:
    svc, _ = service()
    svc.start(connect_timeout_seconds=0)
    try:
        with pytest.raises(RuntimeError, match="déjà"):
            svc.start(connect_timeout_seconds=0)
    finally:
        svc.stop()
