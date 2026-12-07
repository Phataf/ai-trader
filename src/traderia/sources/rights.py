"""Contrôle des droits d'usage : refus par défaut, vérifié avant chaque usage (décision du propriétaire, 2026-12-07)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID

from traderia.core.contracts.sources import LicenceRights, SourceItem, SourceUse


class RightsRefusedError(PermissionError):
    """Usage non établi par les droits de la source : le motif nomme l'usage, jamais le contenu."""

    def __init__(self, source_id: str, use: SourceUse) -> None:
        super().__init__(f"droit non établi : {use} pour la source {source_id}")
        self.source_id = source_id
        self.use = use


def require(source_id: str, rights: LicenceRights, use: SourceUse) -> None:
    if not rights.allows(use):
        raise RightsRefusedError(source_id, use)


@dataclass(frozen=True, slots=True)
class UseSelection:
    allowed: tuple[SourceItem, ...]
    refused: tuple[UUID, ...]


def select_for(items: Iterable[SourceItem], *uses: SourceUse) -> UseSelection:
    """Sépare les contenus dont les droits enregistrés à la collecte couvrent **tous** les usages demandés.

    Pour un envoi à un modèle d'IA : ``select_for(items, "AI_TRANSMISSION", "TRANSFORMATION")``. Les contenus refusés
    ne sont jamais transmis ; seuls leurs identifiants sont rendus, pour la traçabilité.
    """
    if not uses:
        raise ValueError("au moins un usage")
    allowed: list[SourceItem] = []
    refused: list[UUID] = []
    for item in items:
        if all(item.rights.allows(u) for u in uses):
            allowed.append(item)
        else:
            refused.append(item.item_id)
    return UseSelection(tuple(allowed), tuple(refused))
