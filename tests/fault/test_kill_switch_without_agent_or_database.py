"""Les sorties d'urgence ne dépendent ni de l'agent, ni du laboratoire, ni de PostgreSQL (jalon 1.8.2 ; ADR 0027).

Le gardien est joué ici par ``FileGuardian``, qui ne connaît que les fichiers du protocole, comme l'Expert Advisor :
le code MQL5 réel sera éprouvé dans le testeur de stratégies puis en démo (AC1-25). Tout est ``SIMULATED``.
"""

from __future__ import annotations

import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from tests.fake_broker_support import FX, LOGIN, START, close, make_broker, quote
from traderia.control.kill_switch import KillSwitch
from traderia.core.contracts import KillSwitchCommand
from traderia.core.contracts.enums import DataOrigin, KillSwitchLevel, KillSwitchOrigin, Side
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerOrderType, FixedClock
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.guardian_bridge import GuardianFiles, read_lock
from traderia.mt5.guardian_locks import GuardianLocks

A = "xm-demo-a"


class FileGuardian:
    """Comportement attendu du gardien face au verrou (``mql5/README.md``) : il ferme, il n'ouvre jamais."""

    def __init__(self, files: GuardianFiles, broker: FakeBroker) -> None:
        self._files = files
        self._broker = broker

    def tick(self) -> None:
        lock = read_lock(self._files)
        if lock is None or lock.level is not KillSwitchLevel.CLOSE_ALL_AND_LOCK:
            return
        for position in self._broker.positions():
            side = BrokerOrderType.SELL if position.side is Side.BUY else BrokerOrderType.BUY
            self._broker.send(close(position.ticket, side, str(position.volume)))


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
    return KillSwitch(journal, GuardianLocks({A: files}, {}), clock), broker, FileGuardian(files, broker), journal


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
