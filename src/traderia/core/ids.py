"""Identifiants : UUID version 7 (triables dans le temps) et forme courte pour le commentaire d'ordre MT5."""

from __future__ import annotations

import os
import time
import uuid

COMMENT_PREFIX = "tia:"


def uuid7(now_ms: int | None = None) -> uuid.UUID:
    """UUID version 7 (RFC 9562) : 48 bits d'horodatage en millisecondes, puis 74 bits aléatoires."""
    ms = int(time.time() * 1000) if now_ms is None else now_ms
    if not 0 <= ms < 1 << 48:
        raise ValueError("horodatage hors plage")
    rand = int.from_bytes(os.urandom(10), "big")
    value = (ms << 80) | (0x7 << 76) | (((rand >> 62) & 0xFFF) << 64) | (0b10 << 62) | (rand & ((1 << 62) - 1))
    return uuid.UUID(int=value)


_B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"


def short_id(value: uuid.UUID) -> str:
    """12 caractères base32 (RFC 4648) codant les 60 derniers bits de l'UUID, qui sont aléatoires."""
    tail = value.int & ((1 << 60) - 1)
    return "".join(_B32[(tail >> (5 * i)) & 31] for i in reversed(range(12)))


def order_comment(command_id: uuid.UUID) -> str:
    """Commentaire posé sur l'ordre MT5 : 16 caractères, permet de retrouver l'ordre après un incident."""
    return COMMENT_PREFIX + short_id(command_id)
