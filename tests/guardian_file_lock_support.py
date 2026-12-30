"""Le gardien réduit à sa règle du verrou (ADR 0051), sur les vrais fichiers du protocole.

La règle est ``LockMemory``, celle que l'auto-test MQL5 joue aussi. Les fichiers se lisent et s'écrivent ici en texte,
sans aucun contrat Python : le gardien compare des textes, jamais des instants. ``FileGuardian`` reconnaît un verrou à
son seul niveau et ne peut donc pas montrer un verrou que rien ne nomme. Ce n'est **pas** l'Expert Advisor.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from typing import Any

from tests.guardian_lock_support import (
    LEVEL_CLOSE,
    LEVEL_NONE,
    LEVEL_PAUSE,
    NO_LOCK,
    BeatRecord,
    LockMemory,
    LockRecord,
    LockStep,
    own_lock_origin,
)
from traderia.core.ports import Clock
from traderia.mt5.guardian_bridge import GuardianFiles

LEVELS = {"NONE": LEVEL_NONE, "PAUSE_ENTRIES": LEVEL_PAUSE, "CLOSE_ALL_AND_LOCK": LEVEL_CLOSE}
NAMES = {level: name for name, level in LEVELS.items()}


class NamingGuardian:
    """Un seul lancement du gardien. Un autre objet sur les mêmes fichiers : le gardien redémarré."""

    def __init__(self, files: GuardianFiles, clock: Clock) -> None:
        self._files = files
        self._clock = clock
        self._memory = LockMemory()

    @property
    def held(self) -> LockRecord:
        return self._memory.held

    def sets_lock(self, *, fraction: str = "") -> None:
        """Verrou propre du gardien : niveau le plus fort, origine à lui. ``fraction`` : la même forme de date, avec des
        décimales que Python écrirait autrement."""
        now = self._clock.now()
        lock = LockRecord(
            level=LEVEL_CLOSE,
            since=f"{now:%Y-%m-%dT%H:%M:%S}{fraction}Z",
            origin=own_lock_origin(3, self._seconds() * 1000),
            reason="marge",
        )
        self._memory.hold(lock, self._seconds())
        self.write(lock)

    def tick(self) -> LockStep:
        """Un passage, chaque seconde."""
        step = self._memory.step(True, self._found(), self._beat(), self._seconds())
        if step is LockStep.REWRITE:
            self.write(self.held)
            self._memory.rewritten()
        return step

    def write(self, lock: LockRecord) -> None:
        text = json.dumps(
            {
                "protocol": 1,
                "login": self._files.login,
                "level": NAMES[lock.level],
                "since_utc": lock.since,
                "origin": lock.origin,
                "reason": lock.reason,
            },
            separators=(",", ":"),
        )
        temporary = self._files.directory / "guardian-lock.tmp"
        temporary.write_bytes(text.encode("utf-8"))
        os.replace(temporary, self._files.lock_path)

    def _seconds(self) -> int:
        return int(self._clock.now().timestamp())

    def _found(self) -> LockRecord:
        try:
            document = json.loads(self._files.lock_path.read_bytes())
        except FileNotFoundError:
            return NO_LOCK
        return LockRecord(
            level=LEVELS[document["level"]],
            since=document["since_utc"],
            origin=document["origin"],
            reason=document["reason"],
        )

    def _beat(self) -> BeatRecord | None:
        try:
            document: dict[str, Any] = json.loads(self._files.heartbeat_path.read_bytes())
        except FileNotFoundError:
            return None
        seen = document["lock_seen"]
        return BeatRecord(
            seq=document["seq"],
            written=int(datetime.fromisoformat(document["written_at_utc"]).timestamp()),
            level=LEVELS[document["kill_level"]],
            seen=None if seen is None else (seen["origin"], seen["since_utc"]),
        )
