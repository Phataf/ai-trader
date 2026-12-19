"""Bibliothèque de stratégies du laboratoire (jalon 2.5) : versions figées, statuts du laboratoire (``DRAFT``,
``LAB_CANDIDATE``, ``RETIRED``), toujours au travers du registre. Aucun statut de la bibliothèque n'autorise un
trading : admission, qualification et suspension appartiennent au propriétaire et au contrôle (ADR 0009)."""

from __future__ import annotations

from .backtest import BACKTEST_CONTEXT, library_factory
from .budget import VariantBudgetError, VariantBudgets, load_variant_budgets
from .rules import candidate_refusals, signal_ids, version_refusals
from .service import LibraryRefusedError, LibraryRegistry, StrategyLibrary
from .variants import VariantGenerator, VariantRegistry, exploration_order, plan_variants

__all__ = [
    "BACKTEST_CONTEXT",
    "LibraryRefusedError",
    "LibraryRegistry",
    "StrategyLibrary",
    "VariantBudgetError",
    "VariantBudgets",
    "VariantGenerator",
    "VariantRegistry",
    "candidate_refusals",
    "exploration_order",
    "library_factory",
    "load_variant_budgets",
    "plan_variants",
    "signal_ids",
    "version_refusals",
]
