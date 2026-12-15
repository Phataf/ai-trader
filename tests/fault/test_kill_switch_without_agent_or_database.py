"""Les sorties d'urgence ne dépendent ni de l'agent, ni du laboratoire, ni de PostgreSQL (jalon 1.8.2 ; ADR 0027).

Le gardien est joué ici par ``tests.guardian_support.FileGuardian``, la spécification sous forme exécutable : le code
MQL5 réel sera éprouvé dans le testeur de stratégies puis en démo (AC1-25). Tout est ``SIMULATED``.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.fake_broker_support import FX, LOGIN, START, make_broker, quote
from tests.guardian_support import FileGuardian, write_as_guardian
from traderia.control.kill_switch import KillSwitch, initialise_journal
from traderia.core.contracts import KillSwitchCommand, RearmDocument
from traderia.core.contracts.enums import DataOrigin, KillSwitchLevel, KillSwitchOrigin, Side
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.core.signing import seal
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.guardian_bridge import GuardianFiles, HeartbeatWriter, read_lock
from traderia.mt5.guardian_locks import GuardianLocks
from traderia.mt5.guardian_loop import GuardianLoop

A = "xm-demo-a"
OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key()}


def bench(tmp_path: Path) -> tuple[KillSwitch, FakeBroker, FileGuardian, Path]:
    clock = FixedClock(START)
    common = tmp_path / "common"
    common.mkdir()
    files = GuardianFiles(common, LOGIN)
    broker = make_broker(clock)
    quote(broker, "1.10000", "1.10010")
    broker.inject_position(FX, Side.BUY, Decimal("0.01"), stop_loss=Decimal("1.09000"))
    broker.inject_position(FX, Side.SELL, Decimal("0.01"))  # sans stop : fermée comme les autres
    journal = tmp_path / "kill_switch.jsonl"
    initialise_journal(journal, clock)
    return (
        KillSwitch(journal, GuardianLocks({A: files}, {}), clock),
        broker,
        FileGuardian(files, broker, clock),
        journal,
    )


def command(level: KillSwitchLevel) -> KillSwitchCommand:
    return KillSwitchCommand(
        command_id=uuid7(), issued_at=START, level=level, origin=KillSwitchOrigin.OWNER_CLI, reason="essai"
    )


@pytest.mark.parametrize("journal_broken", [False, True])
def test_the_lock_file_alone_closes_everything(tmp_path: Path, journal_broken: bool) -> None:
    switch, broker, guardian, journal = bench(tmp_path)
    assert broker.data_origin is DataOrigin.SIMULATED
    if journal_broken:
        journal.write_bytes(b"{pas du json\n")
    guardian.tick()
    assert len(broker.positions()) == 2
    switch.engage(command(KillSwitchLevel.CLOSE_ALL_AND_LOCK))
    guardian.tick()
    assert broker.positions() == ()
    broker.inject_position(FX, Side.BUY, Decimal("0.01"))  # ouverte pendant le verrou : refermée
    guardian.tick()
    assert broker.positions() == ()


def test_a_pause_keeps_the_positions(tmp_path: Path) -> None:
    switch, broker, guardian, _ = bench(tmp_path)
    switch.engage(command(KillSwitchLevel.PAUSE_ENTRIES))
    guardian.tick()
    assert len(broker.positions()) == 2


# --- règle du gardien : il ne baisse jamais un verrou sans confirmation du connecteur -------------------------------


class Desk:
    """Connecteur, gardien de référence et documents signés sur la même horloge."""

    def __init__(self, tmp_path: Path) -> None:
        common = tmp_path / "common"
        common.mkdir()
        self.clock = FixedClock(START)
        self.files = GuardianFiles(common, LOGIN)
        self.broker = make_broker(self.clock)
        quote(self.broker, "1.10000", "1.10010")
        self.guardian = FileGuardian(self.files, self.broker, self.clock)
        journal = tmp_path / "kill_switch.jsonl"
        initialise_journal(journal, self.clock)
        self.switch = KillSwitch(journal, GuardianLocks({A: self.files}, KEYS), self.clock)
        self.writer = HeartbeatWriter(self.files, self.clock)
        self.loop = GuardianLoop(
            switch=self.switch, writers={A: self.writer}, connector_state=lambda _: "CONNECTED", clock=self.clock
        )

    def run(self, seconds: int, *, connector: bool = True) -> None:
        for _ in range(seconds):
            self.clock.advance(1)
            if connector:
                assert self.loop.tick() == ()
            self.guardian.tick()

    def rearm(self) -> None:
        (stop,) = self.switch.active_stops(A)
        document = RearmDocument(
            document_id=uuid7(),
            issued_at=self.clock.now(),
            valid_until=self.clock.now() + timedelta(hours=1),
            account_refs=(A,),
            lock_command_id=stop.command_id,
            lock_level=stop.level,
            reason="vérifié",
        )
        assert self.switch.rearm(seal(document, OWNER, "owner-2026", self.clock.now()), KEYS) == ()


def test_the_guardian_rewrites_its_lock_when_it_is_erased(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    lock = desk.guardian.set_lock()
    desk.files.lock_path.unlink()
    desk.broker.inject_position(FX, Side.BUY, Decimal("0.01"))
    desk.run(1, connector=False)
    assert desk.broker.positions() == ()  # la mémoire suffit
    desk.run(16, connector=False)
    assert read_lock(desk.files) == lock


def test_the_guardian_rewrites_its_lock_when_it_is_weakened(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    lock = desk.guardian.set_lock()
    write_as_guardian(desk.files, lock.model_copy(update={"level": KillSwitchLevel.PAUSE_ENTRIES}))
    desk.run(16, connector=False)
    assert read_lock(desk.files) == lock


def test_a_lock_erased_before_the_connector_saw_it_is_rewritten_at_once(tmp_path: Path) -> None:
    """Les battements disent NONE de bonne foi : sans accusé de réception, ils ne confirment rien."""
    desk = Desk(tmp_path)
    desk.run(6)
    lock = desk.guardian.set_lock()
    desk.files.lock_path.unlink()
    desk.run(1, connector=False)
    assert read_lock(desk.files) == lock
    desk.run(40)
    assert desk.guardian.held == lock
    (stop,) = desk.switch.active_stops(A)
    assert stop.origin is KillSwitchOrigin.GUARDIAN


def test_beats_saying_none_never_release_an_unacknowledged_lock(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    lock = desk.guardian.set_lock()
    for _ in range(10):
        desk.files.lock_path.unlink(missing_ok=True)
        desk.clock.advance(5)
        desk.writer.beat("CONNECTED", KillSwitchLevel.NONE)
        desk.guardian.tick()
    assert desk.guardian.held == lock
    assert read_lock(desk.files) == lock


def test_a_lock_lifted_before_its_acknowledgement_is_published_then_released(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.guardian.set_lock()
    desk.switch.sync()
    desk.rearm()  # avant tout battement
    assert read_lock(desk.files) is None
    desk.run(30)
    assert desk.guardian.held is None
    assert read_lock(desk.files) is None
    assert desk.switch.active_stops(A) == ()


def test_a_connector_stop_lifted_is_followed_too(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.switch.engage(command(KillSwitchLevel.CLOSE_ALL_AND_LOCK))
    desk.run(6)
    desk.rearm()
    desk.run(20)
    assert desk.guardian.held is None
    assert desk.switch.active_stops(A) == ()


def test_a_new_event_needs_its_own_acknowledgement(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.guardian.set_lock()
    desk.run(6)
    later = desk.guardian.set_lock("autre motif")
    desk.files.lock_path.unlink()
    desk.run(1, connector=False)
    assert read_lock(desk.files) == later


def test_a_lock_file_saying_none_never_releases(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    lock = desk.guardian.set_lock()
    desk.run(6)
    write_as_guardian(desk.files, lock.model_copy(update={"level": KillSwitchLevel.NONE}))
    for _ in range(4):
        desk.clock.advance(5)
        desk.writer.beat("CONNECTED", KillSwitchLevel.NONE)
        desk.guardian.tick()
    assert desk.guardian.held == lock


def test_an_old_heartbeat_never_confirms_a_release(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.run(6)
    lock = desk.guardian.set_lock()
    desk.files.lock_path.unlink()
    desk.run(16, connector=False)
    assert desk.guardian.held == lock


def test_the_guardian_lets_go_after_a_signed_rearm(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.guardian.set_lock()
    desk.run(6)
    desk.rearm()
    desk.run(20)
    assert desk.guardian.held is None
    assert read_lock(desk.files) is None
    assert desk.switch.active_stops(A) == ()
    desk.broker.inject_position(FX, Side.BUY, Decimal("0.01"))
    desk.run(10)
    assert len(desk.broker.positions()) == 1


def test_a_released_lock_rewritten_by_the_guardian_does_not_become_a_new_stop(tmp_path: Path) -> None:
    desk = Desk(tmp_path)
    desk.guardian.set_lock()
    desk.run(6)
    desk.rearm()
    desk.run(16, connector=False)  # aucun battement : le gardien repose son verrou, à l'identique
    assert read_lock(desk.files) is not None
    desk.run(30)
    assert read_lock(desk.files) is None
    assert desk.guardian.held is None
    assert desk.switch.active_stops(A) == ()


def test_the_emergency_path_loads_neither_the_agent_nor_the_database() -> None:
    probe = (
        "import sys, traderia.control.kill_switch, traderia.mt5.guardian_locks\n"
        "bad = ('sqlalchemy', 'psycopg', 'MetaTrader5', 'traderia.storage.db', 'traderia.agent', 'traderia.lab',\n"
        "       'traderia.strategies', 'traderia.models_gateway')\n"
        "print([m for m in sys.modules if any(m == b or m.startswith(b + '.') for b in bad)])\n"
    )
    result = subprocess.run(  # noqa: S603 - interpréteur du test, code constant
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=60
    )
    assert result.stdout.strip() == "[]"
