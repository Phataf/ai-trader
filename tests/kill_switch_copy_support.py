"""A machine with a real emergency stop (local journal, lock files) for the tests of its database copy.

Everything is simulated: two simulated sessions, temporary folders, a fixed clock, a throwaway owner key."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from traderia.control.kill_switch import KillSwitch, initialise_journal
from traderia.core.contracts import KillSwitchCommand, RearmDocument
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.core.signing import seal
from traderia.mt5.simulation_stop import simulation_journal, simulation_kill_switch

NOW = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
A, B = "sim-s01", "sim-s02"
OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key()}


class StopMachine:
    def __init__(self, root: Path) -> None:
        self.directory = root
        self.clock = FixedClock(NOW)
        initialise_journal(simulation_journal(root), self.clock)
        self.switch = self.restart()

    def restart(self) -> KillSwitch:
        self.switch = simulation_kill_switch(self.directory, (A, B), KEYS, self.clock)
        return self.switch

    def stop(self, level: KillSwitchLevel, *accounts: str) -> KillSwitchCommand:
        self.clock.advance(1)
        command = KillSwitchCommand(
            command_id=uuid7(),
            issued_at=self.clock.now(),
            level=level,
            origin=KillSwitchOrigin.OWNER_CLI,
            reason="essai",
            account_refs=accounts,
        )
        assert self.switch.engage(command) == ()
        return command

    def rearm(self, command: KillSwitchCommand, *accounts: str) -> None:
        self.clock.advance(1)
        now = self.clock.now()
        document = RearmDocument(
            document_id=uuid7(),
            issued_at=now,
            valid_until=now + timedelta(hours=1),
            account_refs=accounts or (A, B),
            lock_command_id=command.command_id,
            lock_level=command.level,
            reason="vérifié",
        )
        assert self.switch.rearm(seal(document, OWNER, "owner-2026", now), KEYS) == ()

    def spoil_journal(self) -> None:
        simulation_journal(self.directory).write_bytes(b"{pas du json\n")
