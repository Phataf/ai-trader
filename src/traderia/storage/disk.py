"""Garde d'espace disque (jalon 1.5 ; demande du propriétaire du 2026-12-07) : protège contre la saturation avant
chaque écriture de données de marché, chaque fusion, et, côté coordination, avant les sauvegardes et les traitements
lourds.

Un plancher d'espace libre se vérifie AVANT d'écrire : en dessous, refus typé (``DiskSpaceError``) et entrée de
journal (``disk_space_refused`` : chemin, espace libre, plancher). Rien n'est écrit à moitié. ``measure`` donne la
taille d'un arbre de fichiers pour mesurer la consommation avant d'étendre une collecte.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, NamedTuple

from traderia.observability.logging import get_logger

GIB: Final = 1024**3

_log = get_logger(__name__)


class DiskUsage(NamedTuple):
    total: int
    used: int
    free: int


class DiskSpaceError(OSError):
    """Espace libre sous le plancher configuré : écriture refusée, rien n'a été écrit."""


def _existing_ancestor(path: Path) -> Path:
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return path


@dataclass(frozen=True, slots=True)
class DiskGuard:
    path: Path
    min_free_bytes: int
    usage: Callable[[Path], DiskUsage] = lambda p: DiskUsage(*shutil.disk_usage(p))

    def __post_init__(self) -> None:
        if self.min_free_bytes <= 0:
            raise ValueError("plancher d'espace libre : strictement positif")

    def check(self, needed_bytes: int = 0) -> int:
        """Espace libre en octets ; ``DiskSpaceError`` s'il resterait moins que le plancher après ``needed_bytes``."""
        free = self.usage(_existing_ancestor(self.path)).free
        if free - max(needed_bytes, 0) < self.min_free_bytes:
            _log.error(
                "disk_space_refused",
                path=str(self.path),
                free_bytes=free,
                needed_bytes=needed_bytes,
                min_free_bytes=self.min_free_bytes,
            )
            raise DiskSpaceError(
                f"espace libre insuffisant sous {self.path} : {free} octets, plancher {self.min_free_bytes}"
            )
        return free


def measure(root: Path) -> int:
    """Taille totale des fichiers sous ``root`` (0 si absent)."""
    if not root.exists():
        return 0
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file())
