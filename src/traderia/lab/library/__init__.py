"""Bibliothèque de stratégies du laboratoire (jalon 2.5) : versions figées, statuts du laboratoire (``DRAFT``,
``LAB_CANDIDATE``, ``RETIRED``), toujours au travers du registre. Aucun statut de la bibliothèque n'autorise un
trading : admission, qualification et suspension appartiennent au propriétaire et au contrôle (ADR 0009)."""

from __future__ import annotations

from .backtest import BACKTEST_CONTEXT, library_factory
from .rules import candidate_refusals, version_refusals
from .service import LibraryRefusedError, LibraryRegistry, StrategyLibrary

__all__ = [
    "BACKTEST_CONTEXT",
    "LibraryRefusedError",
    "LibraryRegistry",
    "StrategyLibrary",
    "candidate_refusals",
    "library_factory",
    "version_refusals",
]
