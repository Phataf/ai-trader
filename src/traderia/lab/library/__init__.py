"""Bibliothèque de stratégies du laboratoire (jalon 2.5) : versions figées, statuts du laboratoire (``DRAFT``,
``LAB_CANDIDATE``, ``RETIRED``), toujours au travers du registre. Aucun statut de la bibliothèque n'autorise un
trading : admission, qualification et suspension appartiennent au propriétaire et au contrôle (ADR 0009)."""

from __future__ import annotations

from .rules import candidate_refusals, version_refusals
from .service import LibraryRefusedError, LibraryRegistry, StrategyLibrary

__all__ = [
    "LibraryRefusedError",
    "LibraryRegistry",
    "StrategyLibrary",
    "candidate_refusals",
    "version_refusals",
]
