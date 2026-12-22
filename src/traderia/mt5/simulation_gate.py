"""Contrôle d'entrée du service **simulé** : celui d'``EntryGate``, sans la partie « gardien ».

Le courtier factice n'a pas de terminal, donc pas de gardien MQL5. Ce contrôle ne se construit qu'avec une portée de
simulation ouverte ; un booléen ou un réglage ne la remplace pas. Hors de cette portée, ``EntryGate`` reste le seul
contrôle : sans gardien vivant et conforme, aucune entrée. Une session simulée ne prouve rien sur le gardien.

Demeurent ici : compte de la session, issues inconnues. S'y ajoutent deux relectures, faites à chaque appel, donc juste
avant l'envoi : le mandat de la session est toujours en vigueur, et personne n'a demandé l'arrêt. La passerelle garde le
reste (journal sûr, carnet des sorties), et le répartiteur l'arrêt d'urgence. Une lecture impossible refuse.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from traderia.control.simulation import SimulationScope, require_scope
from traderia.core.contracts import Mandate
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

from .reconcile import OutstandingBook

GUARDIAN_NOT_ASKED: Final = "gardien MQL5 non demandé : courtier factice, aucun terminal"

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class SimulationEntryGate:
    """Rend les raisons de refuser une entrée ; vide si aucun doute ne subsiste. ``mandate`` relit le mandat en vigueur
    du compte, ``None`` s'il n'y en a pas ; ``stop_requested`` dit si l'arrêt de la session est demandé."""

    scope: SimulationScope
    mandate: Callable[[], Mandate | None]
    stop_requested: Callable[[], bool]
    outstanding: OutstandingBook
    clock: Clock

    def __post_init__(self) -> None:
        require_scope(self.scope)

    def __call__(self, account_ref: str) -> tuple[str, ...]:
        if account_ref != self.scope.account_ref:
            return ("compte autre que celui de la session",)
        return self._mandate() + self._stop() + self._outcomes()

    def _mandate(self) -> tuple[str, ...]:
        try:
            found = self.mandate()
        except Exception as error:
            _log.warning("simulation_gate.mandate_unread", error_type=type(error).__name__)
            return ("mandat de la session illisible",)
        if found is None:
            return ("mandat de la session plus en vigueur",)
        if found.account_refs != (self.scope.account_ref,):
            return ("mandat d'une autre session",)
        if not found.valid_from <= self.clock.now() < found.valid_until:
            return ("mandat de la session plus en vigueur",)
        return ()

    def _stop(self) -> tuple[str, ...]:
        try:
            asked = self.stop_requested()
        except Exception as error:
            _log.warning("simulation_gate.stop_unread", error_type=type(error).__name__)
            return ("demande d'arrêt illisible",)
        return ("arrêt de la session demandé",) if asked else ()

    def _outcomes(self) -> tuple[str, ...]:
        return ("commande à l'issue inconnue, non résolue",) if self.outstanding.blocking else ()


__all__ = ["GUARDIAN_NOT_ASKED", "SimulationEntryGate"]
