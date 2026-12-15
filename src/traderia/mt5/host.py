"""Squelette du texte n° 2 : ce que le poste dit hors du terminal (ports et terminaux ouverts)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

INTERNAL_SERVER_PORTS: Final = (22345, 22346)
TERMINAL_IMAGE: Final = "terminal64.exe"


class HostUnreadableError(RuntimeError):
    """Le poste n'a pas pu être lu : jamais pris pour « rien d'ouvert »."""


def port_listening(port: int, *, timeout_seconds: float = 3.0) -> bool:
    raise NotImplementedError


def process_images() -> tuple[str, ...]:
    raise NotImplementedError


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalMachine:
    probe: Callable[[int], bool] = port_listening
    images: Callable[[], tuple[str, ...]] = process_images

    def open_ports(self) -> tuple[int, ...]:
        raise NotImplementedError

    def running_terminals(self) -> tuple[str, ...]:
        raise NotImplementedError
