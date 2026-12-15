"""Lecture des contenus en quarantaine selon leurs droits : implémentation de ``SourceReadPort`` (ADR 0038 § 6).

Le moteur d'intelligence (3.3) et l'agent lisent par ce port avec ``DECISION_USES`` ; l'API du lot 4 avec
``DISPLAY``. Les lecteurs acceptent aussi les autres usages du contrat (``AI_TRANSMISSION``, ``TRANSFORMATION``…). Deux
refus s'ajoutent à la visibilité de la quarantaine :

- droits : un contenu n'est servi que si les droits à la collecte **et** les droits actuels de sa source couvrent tous
  les usages demandés (``RightsPolicy``) ;
- statut : pour un usage de décision, la source doit être ``ACTIVE`` aujourd'hui. Une source suspendue (mise en
  quarantaine par le propriétaire), retirée, candidate ou sans descripteur ne contribue à aucune intention, même par ses
  contenus anciens.

Les contenus retenus ne sont jamais rendus : seuls leurs identifiants, pour la traçabilité. Lecture seule : ce module
n'écrit rien, ne déclenche aucune collecte et n'appelle aucun réseau.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from traderia.core.contracts.sources import SourceItem, SourceKind, SourceUse
from traderia.core.ports import (
    DECISION_USES,
    VISIBILITY_MARGIN,
    Clock,
    LiveReadTooRecentError,
    SourceRead,
)

from .rights import RightsPolicy
from .store import QuarantineStore


def serve(items: Iterable[SourceItem], uses: frozenset[SourceUse], policy: RightsPolicy) -> SourceRead:
    """Sépare les contenus visibles selon leurs droits : règle unique des lecteurs en mémoire et PostgreSQL."""
    served: list[SourceItem] = []
    withheld = []
    for item in items:
        if _serves(item, uses, policy):
            served.append(item)
        else:
            withheld.append(item.item_id)
    return SourceRead(tuple(served), tuple(withheld))


def _serves(item: SourceItem, uses: frozenset[SourceUse], policy: RightsPolicy) -> bool:
    if uses & DECISION_USES:
        current = policy.descriptor(item.source_id)
        if current is None or current.status != "ACTIVE":
            return False
    return all(policy.permitted(item, use) for use in sorted(uses))


class QuarantineReader:
    """``SourceReadPort`` sur le magasin en mémoire ; l'horloge tient lieu d'heure de la base pour la marge de
    visibilité, comme ``InMemoryLabReader``. ``PgQuarantineReader`` rend le même
    résultat."""

    def __init__(self, store: QuarantineStore, policy: RightsPolicy, *, clock: Clock) -> None:
        self._store = store
        self._policy = policy
        self._clock = clock

    def visible_items(
        self,
        instant: datetime,
        *,
        uses: frozenset[SourceUse],
        kind: SourceKind | None = None,
        source_id: str | None = None,
    ) -> SourceRead:
        if not uses:
            raise ValueError("au moins un usage")
        if instant > self._clock.now() - VISIBILITY_MARGIN:
            raise LiveReadTooRecentError(
                f"lecture des sources à {instant.isoformat()} refusée : moins de {VISIBILITY_MARGIN} avant l'heure "
                "de la base"
            )
        return serve(self._store.visible(instant, kind=kind, source_id=source_id), uses, self._policy)
