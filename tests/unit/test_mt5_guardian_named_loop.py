"""La boucle d'un service nomme toujours le verrou par le journal de l'arrêt d'urgence, et le connecteur rend au journal
les deux textes du disque (ADR 0051, point 2). L'arrêt d'urgence est ici un faux : il rend les couples qu'on lui donne.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import pytest

from tests.fake_broker_support import START
from tests.unit.test_mt5_guardian_lock_namer import Stamp, locked
from tests.unit.test_mt5_guardian_protocol_2 import LOGIN, write_lock_text
from traderia.core.contracts import Heartbeat, KillSwitchState, LockSeen
from traderia.core.ports import FixedClock
from traderia.mt5.guardian_bridge import GuardianFiles, HeartbeatWriter
from traderia.mt5.guardian_locks import GuardianLocks
from traderia.mt5.guardian_loop import named_guardian_loop

pytestmark = pytest.mark.unit


class Switch:
    def __init__(self, stamps: Iterable[Stamp]) -> None:
        self.stamps = tuple(stamps)

    def state(self, account_ref: str) -> KillSwitchState | None:
        return None

    def sync(self) -> tuple[str, ...]:
        return ()

    def lock_stamps(self, account_ref: str) -> Iterable[Stamp]:
        return self.stamps


def beat_of(folder: Path, known: bool) -> LockSeen | None:
    files, stamp = locked(folder)
    clock = FixedClock(START)
    loop = named_guardian_loop(
        switch=Switch([stamp] if known else []),
        writers={"a": HeartbeatWriter(files, clock)},
        connector_state=lambda _: "CONNECTED",
        clock=clock,
    )
    assert loop.tick() == ()
    return Heartbeat.model_validate_json(files.heartbeat_path.read_bytes()).lock_seen


def test_the_loop_of_a_service_names_the_lock_its_journal_kept(tmp_path: Path) -> None:
    seen = beat_of(tmp_path, known=True)
    _, stamp = locked(tmp_path)
    assert seen == LockSeen(origin=stamp.origin_text, since_utc=stamp.since_text)


def test_it_names_nothing_the_journal_does_not_know(tmp_path: Path) -> None:
    assert beat_of(tmp_path, known=False) is None


def test_the_lock_port_returns_the_two_texts_as_on_disk(tmp_path: Path) -> None:
    files = GuardianFiles(tmp_path, LOGIN)
    document = write_lock_text(files)
    lock = GuardianLocks({"a": files}, {}).read("a")
    assert lock is not None and lock.texts == (document["origin"], document["since_utc"])
