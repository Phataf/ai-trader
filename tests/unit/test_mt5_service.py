"""Service du connecteur : fil d'appel réservé, refus de démarrer selon le type de base (``environment_refusal``),
lectures attestées, source simulée sans reçu, entrées refusées tant qu'une réconciliation est due mais réduction du
risque permise, arrêt propre (session fermée dans le fil d'appel). Le chemin XM et ses reçus :
``tests/unit/test_provenance_receipt.py``."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from tests.mt5_support import build_service
from traderia.core.contracts.enums import DataOrigin, RequestCategory, TradingMode
from traderia.core.contracts.market import SymbolSpec
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import BrokerOrderType
from traderia.core.provenance import EnvironmentKind
from traderia.mt5 import translate
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.reconcile import OwnerResolution, ReconcileQuery, ReconcileStatus
from traderia.mt5.scheduler import CallPriority, CommandKind
from traderia.mt5.service import (
    ConnectorService,
    EnvironmentRefusedError,
    ReconciliationBlockedError,
    ReconciliationRequiredError,
)

pytestmark = pytest.mark.unit

CAPTURED = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)


def started(kind: EnvironmentKind = EnvironmentKind.SIMULATION) -> ConnectorService:
    service, *_ = build_service(kind)
    service.start(connect_timeout_seconds=0)
    return service


def specs(broker: Mt5Broker) -> list[SymbolSpec]:
    return [
        translate.symbol_spec(
            broker.symbol_info(name),
            source=broker,
            mode=TradingMode.DEMO,
            account_ref=broker.account_ref,
            server="Test-Server",
            captured_at=CAPTURED,
        )
        for name in broker.symbol_names()
    ]


def test_simulated_reads_are_attested_without_receipt() -> None:
    svc = started()
    try:
        names, proof = svc.read(CallPriority.COLLECTION, RequestCategory.INFO, lambda b: b.symbol_names()).result(5)
        assert names and proof.data_origin is DataOrigin.SIMULATED and proof.session_epoch == 1
        attested = svc.read_rows(CallPriority.COLLECTION, RequestCategory.INFO, "symbol_info", specs).result(5)
        assert attested.rows and attested.receipt is None  # source simulée : aucun reçu, aucune ligne XM possible
        assert all(r.data_origin is DataOrigin.SIMULATED for r in attested.rows)
        with pytest.raises(ValueError, match="commande"):
            svc.read(CallPriority.COMMAND, RequestCategory.INFO, lambda b: None)
        with pytest.raises(ValueError, match="commande"):
            svc.read_rows(CallPriority.COMMAND, RequestCategory.INFO, "symbol_info", specs)
    finally:
        svc.stop()


def test_entries_wait_for_reconciliation_but_risk_reduction_does_not() -> None:
    svc = started()
    try:
        entry = svc.command(RequestCategory.INFO, CommandKind.RISK_INCREASING, lambda b: b.account_info())
        with pytest.raises(ReconciliationRequiredError):  # démarrage : réconciliation due
            entry.result(5)
        reduce = svc.command(RequestCategory.INFO, CommandKind.RISK_REDUCING, lambda b: threading.get_ident())
        assert reduce.result(5) != threading.get_ident()  # permise, exécutée dans le fil d'appel
        svc.reconciliation(lambda b: b.positions()).result(5)
        svc.acknowledge_reconciliation().result(5)
        assert svc.command(RequestCategory.INFO, CommandKind.RISK_INCREASING, lambda b: 1).result(5) == 1
    finally:
        svc.stop()


def test_simulated_port_on_an_operational_database_refuses_to_start() -> None:
    svc, _, sim, authority, audit = build_service(EnvironmentKind.OPERATIONAL)
    with pytest.raises(EnvironmentRefusedError, match="SIMULATED"):
        svc.start(connect_timeout_seconds=0)
    assert sim.calls[-1] == "shutdown"
    assert authority.current_epoch is None and not audit.events
    svc.stop()  # sans effet une fois arrêté


def test_start_twice_is_refused_and_stop_closes_the_session() -> None:
    svc, _, sim, _, _ = build_service(EnvironmentKind.SIMULATION)
    svc.start(connect_timeout_seconds=0)
    try:
        with pytest.raises(RuntimeError, match="déjà"):
            svc.start(connect_timeout_seconds=0)
    finally:
        svc.stop()
    assert sim.shutdown_count >= 1 and sim.calls[-1] == "shutdown"


def test_an_unknown_outcome_blocks_entries_until_the_owner_resolves_it() -> None:
    svc, adapter, _, _, audit = build_service(EnvironmentKind.SIMULATION)
    svc.start(connect_timeout_seconds=0)
    try:
        now_s = svc.read(CallPriority.RECONCILIATION, RequestCategory.INFO, lambda b: b.server_time()).result(5)[0]
        command_id = uuid7()
        lost = ReconcileQuery(
            comment=order_comment(command_id),
            magic=1,
            symbol="TESTFX",
            volume=Decimal("0.01"),
            window_start=now_s - 60,
            window_end=now_s + 60,
            order_type=BrokerOrderType.BUY,
        )
        svc.open_outstanding(command_id, lost, stop_move_of=None).result(5)
        assert svc.reconcile_outstanding(command_id, lost).result(5).status is ReconcileStatus.NO_TRACE
        with pytest.raises(ReconciliationBlockedError):  # aucune trace ne prouve une absence d'exécution
            svc.acknowledge_reconciliation().result(5)
        with pytest.raises(ReconciliationRequiredError):
            svc.command(RequestCategory.INFO, CommandKind.RISK_INCREASING, lambda b: 1).result(5)
        assert svc.command(RequestCategory.INFO, CommandKind.RISK_REDUCING, lambda b: 2).result(5) == 2

        svc.resolve_outstanding(
            OwnerResolution(
                command_id=command_id,
                status=ReconcileStatus.NOT_EXECUTED,
                order_ticket=None,
                evidence="historique du terminal relu sur 24 h par le propriétaire",
                decided_by="owner",
                decided_at=CAPTURED,
            )
        ).result(5)
        svc.acknowledge_reconciliation().result(5)
        assert svc.command(RequestCategory.INFO, CommandKind.RISK_INCREASING, lambda b: 3).result(5) == 3
        assert "order.reconciliation.resolved_by_owner" in [e[1] for e in audit.events]
    finally:
        svc.stop()
    assert not adapter.session_open
