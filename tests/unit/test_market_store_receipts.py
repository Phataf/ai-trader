"""Écriture d'une ligne XM dans le magasin de marché : reçu de provenance obligatoire et vérifié (obligation datée du
jalon 1.5, ``traderia.core.provenance``).

Ce fichier construit l'étiquette ``XM_DEMO`` parce qu'il prouve qu'elle ne suffit pas (liste fermée de
``test_xm_label_guard.py``) : sans reçu valide de la session ouverte, aucune ligne XM n'est écrite. Aucun terminal ni
aucun compte : l'autorité des reçus est celle du processus de test.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from tests.mt5_support import AuditTrail
from traderia.core.contracts.enums import DataOrigin
from traderia.core.contracts.market import Bar, Tick
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind, ReceiptAuthority, ReceiptError, VerifiedSession
from traderia.storage.market import MarketStore, MarketStoreEnvironmentError, initialize_root

pytestmark = pytest.mark.unit

T0 = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)
ACCOUNT = "xm-demo-a"
XM = DataOrigin.XM_DEMO


def tick(ms: int, bid: str = "1.08500", *, origin: DataOrigin = XM) -> Tick:
    return Tick(
        account_ref=ACCOUNT,
        symbol="EURUSD",
        time_msc=1_804_000_000_000 + ms,
        time_utc=T0 - timedelta(minutes=5) + timedelta(milliseconds=ms),
        bid=Decimal(bid),
        ask=Decimal(bid) + Decimal("0.00010"),
        flags=6,
        data_origin=origin,
    )


def bar(minute: int, close: str = "1.08510") -> Bar:
    return Bar(
        account_ref=ACCOUNT,
        symbol="EURUSD",
        timeframe="M1",
        open_time_utc=T0 - timedelta(minutes=10 - minute),
        open=Decimal("1.08500"),
        high=Decimal("1.08530"),
        low=Decimal("1.08490"),
        close=Decimal(close),
        tick_volume=42,
        spread_points=10,
        data_origin=XM,
    )


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(T0)


@pytest.fixture
def authority(clock: FixedClock) -> ReceiptAuthority:
    auth = ReceiptAuthority(clock, AuditTrail())
    auth.open_session(
        VerifiedSession(
            data_origin=XM, account_ref=ACCOUNT, session_epoch=1, terminal_build=4000, module_version="5.0.45"
        )
    )
    return auth


def store(tmp_path: Path, clock: FixedClock, authority: ReceiptAuthority | None) -> MarketStore:
    initialize_root(tmp_path / "market", EnvironmentKind.OPERATIONAL, clock)
    return MarketStore(tmp_path / "market", clock, kind=EnvironmentKind.OPERATIONAL, receipts=authority)


def test_an_xm_row_without_receipt_is_refused(tmp_path: Path, clock: FixedClock, authority: ReceiptAuthority) -> None:
    market = store(tmp_path, clock, authority)
    with pytest.raises(ReceiptError, match="sans reçu"):
        market.write("ticks", [tick(0)])
    assert not list(market.root.rglob("*.parquet"))


def test_a_store_without_verifier_refuses_xm_rows_even_with_a_receipt(
    tmp_path: Path, clock: FixedClock, authority: ReceiptAuthority
) -> None:
    rows = [tick(0)]
    receipt = authority.issue(session_epoch=1, operation="copy_ticks_range", read_started_at=T0, rows=rows)
    with pytest.raises(ReceiptError, match="vérificateur"):
        store(tmp_path, clock, None).write("ticks", rows, receipt=receipt)


def test_a_valid_receipt_writes_and_replaying_it_is_idempotent(
    tmp_path: Path, clock: FixedClock, authority: ReceiptAuthority
) -> None:
    market = store(tmp_path, clock, authority)
    rows = [bar(0), bar(1)]
    receipt = authority.issue(session_epoch=1, operation="copy_rates_range", read_started_at=T0, rows=rows)
    first = market.write("bars", rows, receipt=receipt, acquisition="LIVE")
    assert (first.written, first.duplicates, first.conflicts) == (2, 0, ())
    clock.advance(30)
    again = market.write("bars", rows, receipt=receipt, acquisition="LIVE")  # reçu rejoué : verify ne le consomme pas
    assert (again.written, again.duplicates, again.files) == (0, 2, ())
    table = market.as_of("bars", T0 + timedelta(hours=1), origins=[XM])
    assert table.num_rows == 2
    assert set(table.column("received_at").to_pylist()) == {receipt.read_finished_at}
    assert set(table.column("acquisition").to_pylist()) == {"LIVE"}


def test_a_forged_altered_or_foreign_receipt_proves_nothing(
    tmp_path: Path, clock: FixedClock, authority: ReceiptAuthority
) -> None:
    market = store(tmp_path, clock, authority)
    rows = [tick(0), tick(1)]
    receipt = authority.issue(session_epoch=1, operation="copy_ticks_range", read_started_at=T0, rows=rows)
    with pytest.raises(ReceiptError, match="scellé"):
        market.write("ticks", rows, receipt=replace(receipt, mac="0" * 64))
    with pytest.raises(ReceiptError, match="pas celles"):
        market.write("ticks", [tick(0), tick(1, "1.09000")], receipt=receipt)  # autres données que la lecture
    authority.close_session()
    with pytest.raises(ReceiptError, match="session fermée"):
        market.write("ticks", rows, receipt=receipt)
    assert not list(market.root.rglob("*.parquet"))


def test_a_batch_mixing_receipted_xm_rows_and_simulated_rows_is_refused(
    tmp_path: Path, clock: FixedClock, authority: ReceiptAuthority
) -> None:
    market = store(tmp_path, clock, authority)
    rows = [tick(0)]
    receipt = authority.issue(session_epoch=1, operation="copy_ticks_range", read_started_at=T0, rows=rows)
    with pytest.raises(MarketStoreEnvironmentError, match="SIMULATED refusée"):
        market.write("ticks", [*rows, tick(1, origin=DataOrigin.SIMULATED)], receipt=receipt)
