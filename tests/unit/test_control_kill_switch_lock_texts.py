"""Le journal de l'arrêt d'urgence garde les deux textes de chaque verrou lu sur le disque (ADR 0051, amendement 1).

Le gardien compare ces textes lettre à lettre, et ne lâche un verrou que si le connecteur le lui nomme ainsi. Ces essais
portent sur le journal et les fichiers, dans des dossiers temporaires ; aucun gardien MQL5 ne tourne ici.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.guardian_lock_support import own_lock_origin
from tests.unit.test_control_kill_switch import KEYS, LOGINS, A, B, Bench
from traderia.control.kill_switch import KillSwitch, Lock, LockStamp, LockStamps
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.mt5.guardian_bridge import lock_namer
from traderia.mt5.guardian_locks import GuardianLocks
from traderia.storage.chained_log import ChainedLog, ChainIntegrityError

pytestmark = pytest.mark.unit

L = KillSwitchLevel
PAUSE, CLOSE = L.PAUSE_ENTRIES, L.CLOSE_ALL_AND_LOCK
GUARDIAN = own_lock_origin(3, 1_765_706_400_123)
ODD_SINCE = "2026-12-14T10:00:00.100Z"  # Python écrirait « .100000Z » : seul le texte du disque compte


class BareLocks(GuardianLocks):
    """Un connecteur d'avant : le verrou sans ses textes."""

    def read(self, account_ref: str) -> Lock | None:
        lock = super().read(account_ref)
        return None if lock is None else replace(lock, texts=None)


class Desk(Bench):
    def restart(self) -> KillSwitch:
        self.switch = KillSwitch(self.journal, GuardianLocks(self.files, KEYS), self.clock)
        return self.switch

    def kept(self, account: str = A) -> tuple[LockStamp, ...]:
        """Ce qu'un programme neuf lit au journal."""
        return LockStamps(self.journal)(account)

    def on_disk(self, account: str = A) -> tuple[str, str]:
        document = json.loads(self.files[account].lock_path.read_bytes())
        return document["origin"], document["since_utc"]

    def guardian_writes(self, **over: Any) -> None:
        document = {
            "protocol": 1,
            "login": LOGINS[A],
            "level": CLOSE.value,
            "since_utc": ODD_SINCE,
            "origin": GUARDIAN,
            "reason": "marge",
        }
        self.files[A].lock_path.write_bytes(json.dumps(document | over).encode("ascii"))

    @property
    def lines(self) -> int:
        return len(ChainedLog(self.journal).read())


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


def pairs(stamps: tuple[LockStamp, ...]) -> list[tuple[str, str]]:
    return [(one.origin_text, one.since_text) for one in stamps]


def broken(*_args: object) -> Callable[..., Any]:
    raise OSError("journal occupé")


# --- ce qui se garde --------------------------------------------------------------------------------------------------


def test_the_texts_of_a_guardian_lock_are_kept_as_written(desk: Desk) -> None:
    desk.guardian_writes()
    assert desk.switch.sync() == ()
    [stop] = desk.switch.active_stops(A)
    assert desk.kept() == (LockStamp(GUARDIAN, ODD_SINCE, stop.command_id),)


def test_the_texts_of_a_lock_the_service_wrote_itself_are_kept_too(desk: Desk) -> None:
    command = desk.stop(CLOSE, A)
    assert desk.kept() == (LockStamp(*desk.on_disk(), command.command_id),)
    assert desk.kept(B) == ()


def test_a_stop_for_every_account_keeps_the_texts_of_each(desk: Desk) -> None:
    desk.stop(PAUSE)
    assert pairs(desk.kept(A)) == [desk.on_disk(A)] and pairs(desk.kept(B)) == [desk.on_disk(B)]


def test_the_same_texts_are_written_once(desk: Desk) -> None:
    desk.stop(CLOSE, A)
    before = desk.lines
    for _ in range(3):
        assert desk.switch.sync() == ()
    assert desk.restart().sync() == () and desk.lines == before


def test_two_programs_keep_the_same_texts_once(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Les deux ont lu le même journal avant que l'un écrive."""
    desk.guardian_writes()
    first, second = desk.switch, desk.restart()
    wrote: list[bool] = []
    real = KillSwitch._keep_texts

    def both(switch: KillSwitch, *args: Any) -> bool:
        wrote.append(real(second, *args))
        return real(switch, *args)

    with monkeypatch.context() as patch:
        patch.setattr(KillSwitch, "_keep_texts", both)
        assert first.sync() == ()
    assert wrote[:1] == [True] and desk.lines == 3  # l'origine du journal, l'arrêt repris, ses textes


def test_a_journal_from_before_gains_the_texts_at_the_next_sync(desk: Desk) -> None:
    desk.switch = KillSwitch(desk.journal, BareLocks(desk.files, KEYS), desk.clock)
    command = desk.stop(CLOSE, A)
    assert desk.kept() == ()
    assert desk.restart().sync() == ()
    assert desk.kept() == (LockStamp(*desk.on_disk(), command.command_id),)


def test_the_texts_stay_after_the_stop_is_lifted(desk: Desk) -> None:
    """Le gardien peut réécrire un verrou déjà levé tant qu'on ne le lui a pas nommé."""
    desk.guardian_writes()
    desk.switch.sync()
    [stop] = desk.switch.active_stops(A)
    assert desk.rearm(stop, A) == () and desk.lock_level() is None
    assert pairs(desk.kept()) == [(GUARDIAN, ODD_SINCE)]
    desk.guardian_writes()
    seen = lock_namer(desk.files, LockStamps(desk.journal))(A)
    assert seen is not None and (seen.origin, seen.since_utc) == (GUARDIAN, ODD_SINCE)
    assert desk.switch.sync() == () and desk.lock_level() is None


def test_the_texts_stay_when_the_lock_is_gone_before_the_lift(desk: Desk) -> None:
    """Rien à relire sur le disque à la levée : seul le journal garde encore les textes."""
    desk.guardian_writes()
    desk.switch.sync()
    [stop] = desk.switch.active_stops(A)
    desk.files[A].lock_path.unlink()
    assert desk.rearm(stop, A) == () and desk.lock_level() is None
    assert pairs(desk.kept()) == [(GUARDIAN, ODD_SINCE)]
    desk.guardian_writes()
    seen = lock_namer(desk.files, LockStamps(desk.journal))(A)
    assert seen is not None and (seen.origin, seen.since_utc) == (GUARDIAN, ODD_SINCE)


def test_a_weaker_lock_that_comes_back_is_kept_by_the_same_lift(desk: Desk) -> None:
    """Jamais sur le disque tant que le fort y était : ses textes se gardent dès qu'il y vient."""
    strong = desk.stop(CLOSE, A)
    desk.clock.advance(1)
    desk.stop(PAUSE, A)
    assert desk.rearm(strong, A) == () and desk.lock_level() is PAUSE
    assert desk.on_disk() in pairs(desk.kept())


def test_the_lock_of_the_service_is_named_to_the_guardian(desk: Desk) -> None:
    desk.stop(CLOSE, A)
    seen = lock_namer(desk.files, LockStamps(desk.journal))(A)
    assert seen is not None and (seen.origin, seen.since_utc) == desk.on_disk()


def test_texts_that_are_not_sure_are_not_kept(desk: Desk) -> None:
    desk.guardian_writes(origin="GUARDIAN-é")
    assert desk.switch.sync() == ()
    assert desk.kept() == () and desk.level() is CLOSE


# --- ce qui ne l'attend pas -------------------------------------------------------------------------------------------


def test_texts_that_cannot_be_written_hold_neither_a_stop_nor_a_lift(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(KillSwitch, "_texts_record", broken)
        weak = desk.stop(PAUSE, A)
        strong = desk.stop(CLOSE, A)
        assert (desk.level(), desk.lock_level()) == (CLOSE, CLOSE)
        assert desk.rearm(strong, A) != ()  # ce qui manque se dit
        assert (desk.level(), desk.lock_level()) == (PAUSE, PAUSE)
        assert desk.rearm(weak, A) != ()
        assert (desk.level(), desk.lock_level()) == (L.NONE, None)
    assert desk.kept() == () and desk.switch.sync() == ()


def test_the_files_are_free_while_the_journal_is_written(desk: Desk, monkeypatch: pytest.MonkeyPatch) -> None:
    """Un arrêt demandé pendant ce temps écrit son verrou sans attendre le journal."""
    held: list[bool] = []
    real = KillSwitch._texts_record

    def noted(switch: KillSwitch, *args: Any) -> Callable[..., Any]:
        held.append(switch._files.locked())
        return real(switch, *args)

    monkeypatch.setattr(KillSwitch, "_texts_record", noted)
    desk.stop(CLOSE, A)
    assert held == [False]


# --- un journal qui se contredit --------------------------------------------------------------------------------------


@pytest.mark.parametrize("fault", ["compte non visé", "arrêt inconnu", "texte absent"])
def test_a_strange_line_makes_the_journal_unreadable(desk: Desk, fault: str) -> None:
    command = desk.stop(PAUSE, A)
    aimed: tuple[str, UUID] = {
        "compte non visé": (B, command.command_id),
        "arrêt inconnu": (A, uuid4()),
        "texte absent": (A, command.command_id),
    }[fault]
    line = {
        "kind": "kill_switch_lock_read",
        "at": desk.clock.now().isoformat(),
        "account_ref": aimed[0],
        "command_id": str(aimed[1]),
        "origin_text": "OWNER_CLI",
        "since_text": "2026-12-14T10:00:00Z",
    }
    if fault == "texte absent":
        del line["since_text"]
    ChainedLog(desk.journal).append(lambda _records: line)
    with pytest.raises(ChainIntegrityError):
        desk.kept()
    desk.restart()
    assert desk.switch.state(B) is None  # dans le doute, aucune entrée
    assert desk.level() is PAUSE  # l'arrêt demandé tient par son verrou
