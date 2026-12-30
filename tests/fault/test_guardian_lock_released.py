"""Un arrêt levé par un document signé l'est aussi chez le gardien : journal, battement et verrou s'accordent.

Règle : ADR 0051. Le gardien garde en mémoire tout verrou qu'il trouve, le nôtre comme le sien, et repose celui
qu'aucun battement n'a nommé. Si le journal ne gardait pas les deux textes du verrou, ou si la boucle ne les lisait
pas, aucun arrêt ne se lèverait plus, pas même celui du propriétaire. Le vrai arrêt d'urgence et la vraie boucle, sur
de vrais fichiers ; le gardien est ``NamingGuardian``. Tout est ``SIMULATED``.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.fake_broker_support import LOGIN, START
from tests.guardian_file_lock_support import NamingGuardian
from tests.guardian_lock_support import LEVEL_CLOSE, LEVEL_PAUSE, NO_LOCK, LockRecord
from traderia.control.kill_switch import KillSwitch, initialise_journal
from traderia.core.contracts import KillSwitchCommand, RearmDocument
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.core.signing import seal
from traderia.mt5.guardian_bridge import GuardianFiles, HeartbeatWriter
from traderia.mt5.guardian_locks import GuardianLocks
from traderia.mt5.guardian_loop import named_guardian_loop

A = "xm-demo-a"
OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2027": OWNER.public_key()}
L = KillSwitchLevel


class Desk:
    """Ce qui reste sur le disque, et les deux programmes qui le partagent."""

    def __init__(self, tmp_path: Path) -> None:
        common = tmp_path / "common"
        common.mkdir()
        self.clock = FixedClock(START)
        self.files = GuardianFiles(common, LOGIN)
        self.journal = tmp_path / "kill_switch.jsonl"
        initialise_journal(self.journal, self.clock)
        self.guardian = NamingGuardian(self.files, self.clock)
        self.restart()

    def restart(self) -> None:
        """Notre programme redémarre : rien ne survit que les fichiers."""
        self.switch = KillSwitch(self.journal, GuardianLocks({A: self.files}, KEYS), self.clock)
        self.loop = named_guardian_loop(
            switch=self.switch,
            writers={A: HeartbeatWriter(self.files, self.clock)},
            connector_state=lambda _account: "CONNECTED",
            clock=self.clock,
        )

    def run(self, seconds: int, *, guardian: bool = True) -> None:
        for _ in range(seconds):
            self.clock.advance(1)
            assert self.loop.tick() == ()
            if guardian:
                self.guardian.tick()

    def stop(self, level: KillSwitchLevel) -> None:
        command = KillSwitchCommand(
            command_id=uuid7(),
            issued_at=self.clock.now(),
            level=level,
            origin=KillSwitchOrigin.OWNER_CLI,
            reason="essai",
        )
        assert self.switch.engage(command) == ()

    def rearm(self, level: KillSwitchLevel) -> None:
        [stop] = [one for one in self.switch.active_stops(A) if one.level is level]
        document = RearmDocument(
            document_id=uuid7(),
            issued_at=self.clock.now(),
            valid_until=self.clock.now() + timedelta(hours=1),
            account_refs=(A,),
            lock_command_id=stop.command_id,
            lock_level=stop.level,
            reason="vérifié",
        )
        assert self.switch.rearm(seal(document, OWNER, "owner-2027", self.clock.now()), KEYS) == ()

    def on_disk(self) -> tuple[str, str] | None:
        """L'origine et l'instant du verrou, texte pour texte."""
        try:
            document = json.loads(self.files.lock_path.read_bytes())
        except FileNotFoundError:
            return None
        return document["origin"], document["since_utc"]

    def stamps(self) -> set[tuple[str, str]]:
        return {(one.origin_text, one.since_text) for one in self.switch.lock_stamps(A)}

    def released(self) -> bool:
        return self.guardian.held == NO_LOCK and self.on_disk() is None and self.switch.active_stops(A) == ()


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


@pytest.mark.parametrize("restarted", [False, True], ids=["sans-redemarrage", "redemarre"])
@pytest.mark.parametrize("fraction", ["", ".100"], ids=["seconde-entiere", "decimales"])
def test_a_guardian_lock_is_released_after_a_signed_rearm(desk: Desk, fraction: str, restarted: bool) -> None:
    desk.guardian.sets_lock(fraction=fraction)
    written = desk.on_disk()
    desk.run(7)
    assert desk.stamps() == {written}  # tel que lu, jamais refait
    if restarted:
        desk.restart()
    desk.rearm(L.CLOSE_ALL_AND_LOCK)
    desk.run(30)
    assert desk.released()


@pytest.mark.parametrize("restarted", [False, True], ids=["sans-redemarrage", "redemarre"])
@pytest.mark.parametrize("level", [L.PAUSE_ENTRIES, L.CLOSE_ALL_AND_LOCK], ids=["pause", "tout-fermer"])
def test_a_stop_of_the_owner_is_released_too(desk: Desk, level: KillSwitchLevel, restarted: bool) -> None:
    """Le gardien l'a pris pour sien en le lisant : il ne le lâche que nommé."""
    desk.stop(level)
    assert desk.stamps() == {desk.on_disk()}
    desk.run(7)
    assert desk.guardian.held.level == (LEVEL_PAUSE if level is L.PAUSE_ENTRIES else LEVEL_CLOSE)
    if restarted:
        desk.restart()
    desk.rearm(level)
    desk.run(30)
    assert desk.released()


def test_a_lock_lifted_before_any_beat_is_named_then_released(desk: Desk) -> None:
    """Le gardien le repose ; le journal nomme aussi un arrêt déjà levé, sinon il le reposerait sans fin."""
    desk.guardian.sets_lock()
    assert desk.switch.sync() == ()
    desk.rearm(L.CLOSE_ALL_AND_LOCK)
    desk.run(40)
    assert desk.released()


def test_a_weaker_stop_comes_back_then_leaves_in_its_turn(desk: Desk) -> None:
    desk.stop(L.PAUSE_ENTRIES)
    desk.run(7)
    desk.guardian.sets_lock()
    desk.run(7)
    desk.rearm(L.CLOSE_ALL_AND_LOCK)
    desk.run(30)
    assert desk.guardian.held.level == LEVEL_PAUSE
    desk.rearm(L.PAUSE_ENTRIES)
    desk.run(30)
    assert desk.released()


def test_the_same_instant_written_otherwise_is_read_again_then_released(desk: Desk) -> None:
    """Pour nous le même arrêt, pour le gardien un autre verrou : le journal garde aussi ces textes-là."""
    desk.guardian.sets_lock()
    desk.run(7)
    first = desk.guardian.held
    desk.guardian.write(
        LockRecord(level=first.level, since=first.since[:-1] + ".0Z", origin=first.origin, reason=first.reason)
    )
    desk.run(7)
    assert len(desk.stamps()) == 2
    desk.rearm(L.CLOSE_ALL_AND_LOCK)
    desk.run(40)
    assert desk.released()


def test_texts_not_kept_leave_the_lock_held_until_they_are(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le journal ne prend pas cette ligne : la levée a lieu chez nous, le gardien repose son verrou, et rien ne dit que
    l'arrêt n'est pas en place. Dès que la ligne passe, le gardien lâche."""

    def busy(*_args: object) -> None:
        raise PermissionError("journal occupé")

    with monkeypatch.context() as patch:
        patch.setattr(KillSwitch, "_texts_record", busy)
        desk.guardian.sets_lock()
        for _ in range(7):
            desk.clock.advance(1)
            assert all("textes" in failure for failure in desk.loop.tick())
            desk.guardian.tick()
        assert desk.stamps() == set() and desk.guardian.held.level == LEVEL_CLOSE
    [stop] = desk.switch.active_stops(A)
    assert stop.origin is KillSwitchOrigin.GUARDIAN
    desk.run(7)
    desk.rearm(L.CLOSE_ALL_AND_LOCK)
    desk.run(40)
    assert desk.released()
