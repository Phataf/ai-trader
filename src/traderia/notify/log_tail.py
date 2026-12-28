"""Suit un journal qu'un autre programme écrit : les lignes neuves, puis le début de ligne qui n'a pas encore sa fin.

Lecture seule, en octets. Un fichier se reconnaît à l'empreinte de son **début**, pas à sa longueur : remplacé par un
fichier plus long, il se relit quand même depuis le début. ``OSError`` si le journal ne s'ouvre pas : l'appelant doit le
dire, jamais le prendre pour un journal vide."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from .incidents import Place

HEAD_BYTES: Final = 256


@dataclass(frozen=True, slots=True)
class Line:
    data: bytes  # sans la fin de ligne
    place: Place  # juste après elle


class LogTail:
    def __init__(self, path: Path, place: Place | None = None) -> None:
        self._path = path
        self._place = place
        self._offset = 0 if place is None else place.offset
        self.unfinished = b""
        """Octets lus après la dernière fin de ligne."""

    @property
    def offset(self) -> int:
        return self._offset

    def lines(self) -> list[Line]:
        with self._path.open("rb") as opened:
            head = opened.read(HEAD_BYTES)
            if self._place is not None and not _same(self._place, head):
                self._offset, self._place = 0, None
            opened.seek(self._offset)
            data = opened.read()
        found: list[Line] = []
        *whole, self.unfinished = data.split(b"\n")
        for one in whole:
            self._offset += len(one) + 1
            found.append(Line(one.removesuffix(b"\r"), _place(self._offset, head)))
        self._place = _place(self._offset, head)
        return found

    def here(self) -> Place | None:
        return self._place


def _place(offset: int, head: bytes) -> Place:
    size = min(offset, len(head))
    return Place(offset=offset, head_bytes=size, head=hashlib.sha256(head[:size]).hexdigest())


def _same(place: Place, head: bytes) -> bool:
    return hashlib.sha256(head[: place.head_bytes]).hexdigest() == place.head and len(head) >= place.head_bytes


__all__ = ["Line", "LogTail"]
