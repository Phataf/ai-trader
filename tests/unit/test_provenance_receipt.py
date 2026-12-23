"""Reçu de provenance XM (``traderia.core.provenance``) et chemin XM du service du connecteur.

Un reçu lie une lecture à sa session vérifiée, au compte, à l'opération, à ses heures et aux données effectivement
obtenues. Ce fichier construit l'étiquette ``XM_DEMO`` parce qu'il teste la provenance elle-même (liste fermée de
``test_xm_label_guard.py``) : un reçu fabriqué, recopié d'une autre session ou d'autres données, ou une simple
étiquette ne prouvent rien. Le paquet officiel est simulé (``official=True``) : aucun terminal, aucun compte.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tests.fake_broker_support import fx_info
from tests.mt5_support import ACCOUNT_REF, AuditTrail, build_service
from tests.unit.test_mt5_clock_periods import measured
from traderia.core.contracts.enums import DataOrigin, RequestCategory, TradingMode
from traderia.core.contracts.market import SymbolSpec
from traderia.core.ports import BrokerError, FixedClock
from traderia.core.provenance import (
    EnvironmentKind,
    ReceiptAuthority,
    ReceiptError,
    VerifiedSession,
    payload_digest,
)
from traderia.mt5 import translate
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.feed import ConnectorFeed
from traderia.mt5.scheduler import CallPriority
from traderia.mt5.service import EnvironmentRefusedError
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer

pytestmark = pytest.mark.unit

T0 = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)
ACCOUNT = "xm-demo-a"
XM = DataOrigin.XM_DEMO


@dataclass(frozen=True)
class Source:
    data_origin: DataOrigin


def spec(name: str = "TESTFX", *, origin: DataOrigin = XM, account_ref: str = ACCOUNT) -> SymbolSpec:
    return translate.symbol_spec(
        fx_info(name=name),
        source=Source(origin),
        mode=TradingMode.DEMO,
        account_ref=account_ref,
        server="Test-Server",
        captured_at=T0,
    )


def session(epoch: int = 1, *, origin: DataOrigin = XM) -> VerifiedSession:
    return VerifiedSession(
        data_origin=origin, account_ref=ACCOUNT, session_epoch=epoch, terminal_build=4000, module_version="5.0.45"
    )


def authority() -> tuple[ReceiptAuthority, FixedClock, AuditTrail]:
    clock, audit = FixedClock(T0), AuditTrail()
    return ReceiptAuthority(clock, audit), clock, audit


def opened(epoch: int = 1) -> tuple[ReceiptAuthority, FixedClock, AuditTrail]:
    auth, clock, audit = authority()
    auth.open_session(session(epoch))
    clock.advance(1)
    return auth, clock, audit


# --------------------------------------------------------------------------------------------------- autorité


def test_a_receipt_proves_these_rows_from_this_session() -> None:
    auth, clock, _ = opened()
    rows = (spec(), spec("TESTGOLD"))
    started = clock.now()
    clock.advance(2)
    receipt = auth.issue(session_epoch=1, operation="symbol_info", read_started_at=started, rows=rows)
    auth.verify(receipt, rows)
    assert (receipt.account_ref, receipt.session_epoch, receipt.operation) == (ACCOUNT, 1, "symbol_info")
    assert receipt.data_origin is XM and receipt.payload_sha256 == payload_digest(rows)
    assert receipt.verified_at == T0 and receipt.read_finished_at == started + timedelta(seconds=2)
    assert (receipt.terminal_build, receipt.module_version) == (4000, "5.0.45")


def test_a_label_or_a_fabricated_receipt_proves_nothing() -> None:
    auth, clock, _ = opened()
    rows = (spec(),)
    genuine = auth.issue(session_epoch=1, operation="symbol_info", read_started_at=clock.now(), rows=rows)
    for forged in (
        replace(genuine, mac=""),
        replace(genuine, mac="0" * 64),
        replace(genuine, operation="copy_ticks_range"),  # tout champ est scellé
        replace(genuine, read_started_at=genuine.read_started_at - timedelta(hours=1)),
        replace(genuine, payload_sha256=payload_digest((spec("TESTGOLD"),))),
    ):
        with pytest.raises(ReceiptError):
            auth.verify(forged, rows)
    other, _, _ = opened()  # autre processus : autre clé, même numéro de session
    copied = other.issue(session_epoch=1, operation="symbol_info", read_started_at=clock.now(), rows=rows)
    with pytest.raises(ReceiptError, match="fabriqué ou altéré"):
        auth.verify(copied, rows)


def test_receipt_does_not_cover_other_rows() -> None:
    auth, clock, _ = opened()
    rows = (spec(),)
    receipt = auth.issue(session_epoch=1, operation="symbol_info", read_started_at=clock.now(), rows=rows)
    with pytest.raises(ReceiptError, match="pas celles"):
        auth.verify(receipt, (spec("TESTGOLD"),))
    with pytest.raises(ReceiptError, match="pas celles"):
        auth.verify(receipt, (*rows, spec("TESTGOLD")))
    with pytest.raises(ReceiptError, match="autre compte"):
        auth.verify(receipt, (spec(account_ref="xm-demo-b"),))
    with pytest.raises(ReceiptError, match="autre provenance"):
        auth.verify(receipt, (spec(origin=DataOrigin.SIMULATED),))


def test_rows_must_match_the_session_at_issue() -> None:
    auth, clock, _ = opened()
    with pytest.raises(ReceiptError, match="vide"):
        auth.issue(session_epoch=1, operation="x", read_started_at=clock.now(), rows=())
    with pytest.raises(ReceiptError, match="autre provenance"):
        auth.issue(
            session_epoch=1, operation="x", read_started_at=clock.now(), rows=(spec(origin=DataOrigin.SIMULATED),)
        )
    with pytest.raises(ReceiptError, match="autre compte"):
        auth.issue(session_epoch=1, operation="x", read_started_at=clock.now(), rows=(spec(account_ref="xm-demo-b"),))
    with pytest.raises(ReceiptError, match="aucune session"):
        auth.issue(session_epoch=2, operation="x", read_started_at=clock.now(), rows=(spec(),))


def test_a_read_started_before_the_session_was_verified_is_refused() -> None:
    auth, _, _ = opened()
    early = auth.issue(session_epoch=1, operation="x", read_started_at=T0 - timedelta(seconds=1), rows=(spec(),))
    with pytest.raises(ReceiptError, match="heures"):
        auth.verify(early, (spec(),))


def test_a_read_time_without_timezone_is_refused() -> None:
    auth, _, _ = opened()
    with pytest.raises(ReceiptError, match="fuseau"):
        auth.issue(session_epoch=1, operation="x", read_started_at=T0.replace(tzinfo=None), rows=(spec(),))


def test_verify_does_not_consume_the_receipt() -> None:
    """Rejouer un reçu valide est accepté : l'écriture doit rester idempotente (prouvé au jalon 1.5)."""
    auth, clock, _ = opened()
    rows = (spec(),)
    receipt = auth.issue(session_epoch=1, operation="x", read_started_at=clock.now(), rows=rows)
    auth.verify(receipt, rows)
    auth.verify(receipt, rows)


def test_closing_or_renewing_the_session_voids_its_receipts() -> None:
    auth, clock, _ = opened()
    rows = (spec(),)
    receipt = auth.issue(session_epoch=1, operation="x", read_started_at=clock.now(), rows=rows)
    auth.close_session()
    assert auth.current_epoch is None
    with pytest.raises(ReceiptError, match="fermée"):
        auth.verify(receipt, rows)
    with pytest.raises(ReceiptError, match="aucune session"):
        auth.issue(session_epoch=1, operation="x", read_started_at=clock.now(), rows=rows)
    auth.open_session(session(2))
    with pytest.raises(ReceiptError, match="fermée"):
        auth.verify(receipt, rows)  # nouvelle session : les anciens reçus ne valent plus


def test_sessions_are_xm_only_and_never_reopened() -> None:
    auth, _, audit = authority()
    with pytest.raises(ReceiptError, match="XM seulement"):
        auth.open_session(session(1, origin=DataOrigin.SIMULATED))
    auth.open_session(session(3))
    for epoch in (3, 2):
        with pytest.raises(ReceiptError, match="déjà vu"):
            auth.open_session(session(epoch))
    assert len(audit.events) == 1


def test_session_audit_names_the_account_reference_never_the_login() -> None:
    _, _, audit = opened()
    [(category, action, subject, payload)] = audit.events
    assert (category, action, subject) == ("DATA", "mt5.session.verified", ACCOUNT)
    assert set(payload) == {"account_ref", "session_epoch", "data_origin", "terminal_build", "module_version"}
    assert payload["data_origin"] == "XM_DEMO"


# --------------------------------------------------------------------------------------- service, chemin XM


def xm_specs(broker: Mt5Broker) -> list[SymbolSpec]:
    return [
        translate.symbol_spec(
            broker.symbol_info(name),
            source=broker,
            mode=TradingMode.DEMO,
            account_ref=broker.account_ref,
            server="Test-Server",
            captured_at=T0,
        )
        for name in broker.symbol_names()
    ]


def test_official_port_reads_carry_a_receipt_valid_until_the_session_is_lost() -> None:
    svc, adapter, sim, authority, audit = build_service(EnvironmentKind.OPERATIONAL, official=True)
    svc.start(connect_timeout_seconds=0)
    try:
        attested = svc.read_rows(CallPriority.COLLECTION, RequestCategory.INFO, "symbol_info", xm_specs).result(5)
        assert attested.receipt is not None and attested.provenance.data_origin is XM
        assert all(r.data_origin is XM and r.account_ref == ACCOUNT_REF for r in attested.rows)
        authority.verify(attested.receipt, attested.rows)
        assert [e[1] for e in audit.events] == ["mt5.session.verified"]

        sim.broker.lose_terminal()
        lost = svc.read_rows(CallPriority.COLLECTION, RequestCategory.INFO, "symbol_info", xm_specs)
        with pytest.raises(BrokerError):  # terminal perdu pendant la lecture : aucune ligne, aucun reçu
            lost.result(5)
        assert authority.current_epoch is None
        with pytest.raises(ReceiptError, match="fermée"):
            authority.verify(attested.receipt, attested.rows)
    finally:
        svc.stop()
    assert adapter.session_open is False


def test_official_port_on_a_simulation_database_refuses_to_start() -> None:
    svc, _, sim, authority, _ = build_service(EnvironmentKind.SIMULATION, official=True)
    with pytest.raises(EnvironmentRefusedError, match="XM_DEMO"):
        svc.start(connect_timeout_seconds=0)
    assert authority.current_epoch is None and sim.calls[-1] == "shutdown"


def test_the_collection_feed_reads_ticks_and_bars_through_the_service_with_receipts() -> None:
    """``ConnectorFeed`` (jalon 1.5) : budgets, attestation et reçu du service ; lecture vide : ni ligne ni reçu."""
    svc, adapter, sim, authority, _ = build_service(EnvironmentKind.OPERATIONAL, official=True)
    svc.start(connect_timeout_seconds=0)
    try:
        server_now = sim.broker.server_time()
        for offset_ms in (0, 0, 250):  # deux ticks dans la même milliseconde
            sim.broker.push_tick("TESTFX", Decimal("1.1000"), Decimal("1.1002"), time_msc=server_now * 1000 + offset_ms)
        start = datetime.fromtimestamp(server_now, tz=UTC)  # écart mesuré nul : valeur brute = UTC
        normalizer = TimestampNormalizer(ACCOUNT_REF, TimestampConvention.SERVER_LOCAL)
        for minutes in range(-60, 1, 10):  # source XM : son heure se mesure, même quand l'écart est nul
            normalizer.assess(measured(start + timedelta(minutes=minutes), 0))
        feed = ConnectorFeed(
            svc,
            adapter,
            normalizer,
            TradingMode.DEMO,
            ACCOUNT_REF,
            timeout_seconds=5,
        )
        assert feed.data_origin is XM
        ticks = feed.ticks("TESTFX", start, start + timedelta(seconds=1))
        assert [t.time_msc - server_now * 1000 for t in ticks.rows] == [0, 0, 250]
        assert ticks.receipt is not None and ticks.receipt.operation == "copy_ticks_range"
        authority.verify(ticks.receipt, ticks.rows)
        bars = feed.bars("TESTFX", "M1", start - timedelta(minutes=1), start + timedelta(minutes=1))
        assert len(bars.rows) == 1 and bars.receipt is not None
        empty = feed.ticks("TESTFX", start - timedelta(hours=1), start - timedelta(minutes=59))
        assert empty.rows == () and empty.receipt is None
    finally:
        svc.stop()
