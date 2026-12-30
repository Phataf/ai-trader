"""Ce qui doit être sûr avant une entrée, en plus de l'arrêt d'urgence (jalon 1.7.2, ADR 0027).

Gardien vivant, sans verrou, à la configuration du mandat en vigueur, capable de fermer, au numéro magique et à la
version qualifiés ; aucune commande à l'issue inconnue. Rien n'est gardé d'un appel à l'autre. Les réductions et les
fermetures ne passent jamais par ici.

Protocole 2 (ADR 0051) : le gardien publie le numéro magique avec lequel il ferme, sa version et sa capacité de
fermer ; le numéro attendu reste celui de la configuration du connecteur, la version qualifiée vient du mandat signé.
**Limite.** Le numéro magique est déclaré par le gardien lui-même : l'attribution réelle se vérifie dans l'historique
des transactions.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from traderia.core.contracts import GuardianRules
from traderia.core.ports import Clock

from .guardian_bridge import GuardianFiles, assess_guardian
from .reconcile import OutstandingBook


@dataclass(frozen=True, slots=True, kw_only=True)
class EntryGate:
    """Rend les raisons de refuser une entrée ; vide si aucun doute ne subsiste."""

    account_ref: str
    files: GuardianFiles
    expected_config_sha256: Callable[[], str | None]  # empreinte du mandat en vigueur ; None : aucun mandat
    expected_rules: Callable[[], GuardianRules | None]  # règles du mandat en vigueur ; None : aucun mandat
    guardian_magic: int | None
    managed_magics: frozenset[int]
    outstanding: OutstandingBook
    clock: Clock

    def __call__(self, account_ref: str) -> tuple[str, ...]:
        if account_ref != self.account_ref:
            return ("compte dont ce contrôle ne lit pas le gardien",)
        return self._magic() + self._guardian() + self._outcomes()

    def _magic(self) -> tuple[str, ...]:
        if not self.guardian_magic:  # absent, ou 0 : celui des ordres passés à la main
            return ("numéro magique du gardien inconnu",)
        if self.guardian_magic in self.managed_magics:
            return ("numéro magique du gardien confondu avec celui d'une stratégie",)
        return ()

    def _guardian(self) -> tuple[str, ...]:
        expected = self.expected_config_sha256()
        rules = self.expected_rules()
        if expected is None or rules is None:
            return ("aucune configuration du gardien liée au mandat en vigueur",)
        return assess_guardian(
            self.files,
            expected_config_sha256=expected,
            now=self.clock.now(),
            expected_magic=self.guardian_magic or 0,
            managed_magics=self.managed_magics,
            rules=rules,
        ).problems

    def _outcomes(self) -> tuple[str, ...]:
        return ("commande à l'issue inconnue, non résolue",) if self.outstanding.blocking else ()
