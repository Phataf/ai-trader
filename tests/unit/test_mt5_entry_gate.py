"""Ce qui doit être sûr avant une entrée, en plus de l'arrêt d'urgence (jalon 1.7.2, ADR 0027) : gardien vivant, sans
verrou, à la configuration du mandat, au numéro magique connu ; aucune commande à l'issue inconnue.

Vrais fichiers dans un dossier temporaire, gardien factice. Les réductions et fermetures ne passent pas par ici.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.fake_broker_support import COMMENT, FX, LOGIN, START, START_SERVER_S
from tests.mt5_support import AuditTrail
from traderia.core.contracts import GuardianRules, GuardianStatus, GuardianTradeFlags
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.mt5.entry_gate import EntryGate
from traderia.mt5.guardian_bridge import STATUS_MAX_AGE, GuardianFiles
from traderia.mt5.reconcile import OutstandingBook, ReconcileQuery

pytestmark = pytest.mark.unit

A = "xm-demo-a"
SHA = "a" * 64


class Bench:
    def __init__(self, tmp_path: Path) -> None:
        self.clock = FixedClock(START)
        self.files = GuardianFiles(tmp_path, LOGIN)
        self.book = OutstandingBook(AuditTrail())
        self.expected: str | None = SHA
        self.rules = GuardianRules(qualified_ea_version="0.1.1")
        self.magic: int | None = 999
        self.guardian()

    def guardian(self, age: timedelta = timedelta(0), **over: Any) -> None:
        """Le gardien écrit son état, comme il le fait chaque seconde."""
        status = GuardianStatus(
            login=LOGIN,
            written_at_server="2027.01.04 10:00:00",
            ea_version="0.1.1",
            can_close=True,
            trade_flags=GuardianTradeFlags(
                terminal_connected=True,
                terminal_trade_allowed=True,
                mql_trade_allowed=True,
                account_trade_allowed=True,
                account_trade_expert=True,
            ),
            guardian_magic=999,
            balance=Decimal(100),
            equity=Decimal(100),
            lock_state=KillSwitchLevel.NONE,
            heartbeat_age_seconds=1,
            positions_open=0,
            positions_without_stop=0,
            config_sha256=SHA,
        ).model_copy(update=over)
        self.files.status_path.write_bytes(status.model_dump_json().encode())
        at = (self.clock.now() - age).timestamp()
        os.utime(self.files.status_path, (at, at))

    def gate(self) -> EntryGate:
        return EntryGate(
            account_ref=A,
            files=self.files,
            expected_config_sha256=lambda: self.expected,
            expected_rules=lambda: self.rules,
            guardian_magic=self.magic,
            managed_magics=frozenset({101, 102}),
            outstanding=self.book,
            clock=self.clock,
        )


def test_a_healthy_guardian_leaves_no_doubt(tmp_path: Path) -> None:
    assert Bench(tmp_path).gate()(A) == ()


def lock_paused(b: Bench) -> None:
    b.guardian(lock_state=KillSwitchLevel.PAUSE_ENTRIES)


def lock_closing(b: Bench) -> None:
    b.guardian(lock_state=KillSwitchLevel.CLOSE_ALL_AND_LOCK)


def other_config(b: Bench) -> None:
    b.guardian(config_sha256="b" * 64)


def no_config(b: Bench) -> None:
    b.guardian(config_sha256=None)


def silent(b: Bench) -> None:
    b.guardian(age=STATUS_MAX_AGE + timedelta(seconds=1))


def from_the_future(b: Bench) -> None:
    b.guardian(age=-timedelta(minutes=5))


def absent(b: Bench) -> None:
    b.files.status_path.unlink()


def unreadable(b: Bench) -> None:
    b.files.status_path.write_bytes(b"{")


def another_login(b: Bench) -> None:
    b.guardian(login=LOGIN + 1)


def no_mandate(b: Bench) -> None:
    b.expected = None


def magic_unknown(b: Bench) -> None:
    b.magic = None


def magic_zero(b: Bench) -> None:
    b.magic = 0  # celui des positions ouvertes à la main : ne désigne pas le gardien


def magic_shared_with_the_system(b: Bench) -> None:
    b.magic = 101


def outcome_unknown(b: Bench) -> None:
    query = ReconcileQuery(
        comment=COMMENT,
        magic=101,
        symbol=FX,
        volume=Decimal("0.01"),
        window_start=START_SERVER_S,
        window_end=START_SERVER_S + 60,
    )
    b.book.open(uuid7(), query, opened_at=START, stop_move_of=None)


@pytest.mark.parametrize(
    "trouble",
    [
        lock_paused,
        lock_closing,
        other_config,
        no_config,
        silent,
        from_the_future,
        absent,
        unreadable,
        another_login,
        no_mandate,
        magic_unknown,
        magic_zero,
        magic_shared_with_the_system,
        outcome_unknown,
    ],
)
def test_each_trouble_alone_forbids_an_entry(tmp_path: Path, trouble: Callable[[Bench], None]) -> None:
    bench = Bench(tmp_path)
    trouble(bench)
    doubts = bench.gate()(A)
    assert doubts and all(doubt.strip() for doubt in doubts)
    assert str(LOGIN) not in " ".join(doubts)


def test_another_account_is_never_vouched_for(tmp_path: Path) -> None:
    assert Bench(tmp_path).gate()("xm-demo-b") != ()


def test_every_reading_is_fresh(tmp_path: Path) -> None:
    """Rien n'est gardé d'une lecture à l'autre : le gardien peut s'arrêter entre les deux contrôles d'un envoi."""
    bench = Bench(tmp_path)
    gate = bench.gate()
    assert gate(A) == ()
    bench.clock.advance(STATUS_MAX_AGE.total_seconds() + 1)
    assert gate(A) != ()
    bench.guardian()
    assert gate(A) == ()
    bench.expected = "b" * 64  # nouveau mandat, pas encore appliqué par le gardien
    assert gate(A) != ()
