"""Contrôle des droits d'usage : refus par défaut, vérifié avant chaque usage (décision du propriétaire, 2026-12-07).

Droits dans le temps (ADR 0038 § 2) : un usage est permis si les droits enregistrés à la collecte **et** les droits
actuels du descripteur de la source le permettent, soit le plus restrictif des deux. Si les conditions d'une source se
resserrent, les contenus anciens suivent la règle nouvelle. Une source ``SUSPENDED`` ou ``RETIRED`` garde comme droits
actuels ceux de son dernier descripteur connu ; une source sans descripteur connu n'autorise rien.

Qui vérifie quoi (ADR 0038 § 6) : la transmission à l'IA et la transformation avant tout envoi à un modèle ; l'usage
algorithmique et la décision de trading par le moteur d'intelligence (3.3) et l'agent (3.6), par un port du noyau ;
l'affichage par l'API et l'interface (lot 4) ; l'apprentissage par le laboratoire.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from uuid import UUID

from traderia.core.contracts.sources import SourceDescriptor, SourceItem, SourceUse


class RightsRefusedError(PermissionError):
    """Usage non établi par les droits de la source : le motif nomme l'usage, jamais le contenu."""

    def __init__(self, source_id: str, use: SourceUse) -> None:
        super().__init__(f"droit non établi : {use} pour la source {source_id}")
        self.source_id = source_id
        self.use = use


def permitted(item: SourceItem, current: SourceDescriptor | None, use: SourceUse) -> bool:
    """Droits à la collecte ET droits actuels : le plus restrictif des deux."""
    return (
        current is not None
        and current.source_id == item.source_id
        and item.rights.allows(use)
        and current.rights.allows(use)
    )


@dataclass(frozen=True, slots=True)
class UseSelection:
    allowed: tuple[SourceItem, ...]
    refused: tuple[UUID, ...]


class RightsPolicy:
    """Contrôle d'usage sur les derniers descripteurs connus de chaque source, quel que soit leur statut."""

    def __init__(self, descriptors: Mapping[str, SourceDescriptor]) -> None:
        for source_id, descriptor in descriptors.items():
            if descriptor.source_id != source_id:
                raise ValueError(f"descripteur rangé sous un autre identifiant : {source_id}")
        self._descriptors = dict(descriptors)

    def descriptor(self, source_id: str) -> SourceDescriptor | None:
        """Dernier descripteur connu de la source, quel que soit son statut ; ``None`` si inconnue."""
        return self._descriptors.get(source_id)

    def permitted(self, item: SourceItem, use: SourceUse) -> bool:
        return permitted(item, self._descriptors.get(item.source_id), use)

    def require(self, item: SourceItem, use: SourceUse) -> None:
        if not self.permitted(item, use):
            raise RightsRefusedError(item.source_id, use)

    def select_for(self, items: Iterable[SourceItem], *uses: SourceUse) -> UseSelection:
        """Sépare les contenus dont les droits couvrent **tous** les usages demandés, à la collecte et aujourd'hui.

        Pour un envoi à un modèle d'IA : ``select_for(items, "AI_TRANSMISSION", "TRANSFORMATION")``. Les contenus
        refusés ne sont jamais transmis ; seuls leurs identifiants sont rendus, pour la traçabilité. Les URL des
        contenus retenus restent des données non fiables : aucun composant ne les suit automatiquement, et l'agent ne
        les reçoit jamais comme lien actif.
        """
        if not uses:
            raise ValueError("au moins un usage")
        allowed: list[SourceItem] = []
        refused: list[UUID] = []
        for item in items:
            if all(self.permitted(item, u) for u in uses):
                allowed.append(item)
            else:
                refused.append(item.item_id)
        return UseSelection(tuple(allowed), tuple(refused))
