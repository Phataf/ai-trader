"""Registre des sources (``config/sources/registry.yaml``) : chargement et vérification hors ligne.

Le registre est un format de configuration, pas un contrat figé : il regroupe des ``SourceDescriptor`` (ADR 0038).
La vérification ne lit aucun secret, n'appelle aucun réseau et ne contacte aucun fournisseur. Elle refuse ce que le
gestionnaire ne doit jamais exécuter, et signale ce qui attend une décision du propriétaire. Un droit accordé sans
preuve ni date de lecture est déjà refusé au chargement par ``LicenceRights``, et une source active a le droit de
collecte automatisée (``SourceDescriptor``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import Field, model_validator

from traderia.config.loading import load_yaml_model
from traderia.core.contracts.base import ContractModel
from traderia.core.contracts.sources import ALL_USES, SourceDescriptor, SourceKind

ACTIVE_REFUSAL: Final = (
    "ACTIVE refusée : aucune référence à une décision du propriétaire dans le contrat (refus jusqu'à une ADR)"
)
"""Le passage à ``ACTIVE`` est une décision du propriétaire, source par source. ``SourceDescriptor`` (figé) n'a pas de
champ qui la référence : tant qu'une ADR ne l'ajoute pas, la vérification refuse toute source active."""

RIGHTS_REVIEW_MAX_AGE: Final = timedelta(days=180)
"""Au-delà, des conditions d'utilisation relues il y a plus de six mois sont à relire avant de s'y fier."""


class SourceRegistry(ContractModel):
    registry_version: Literal[1]
    sources: Annotated[tuple[SourceDescriptor, ...], Field(max_length=200)]

    def by_id(self) -> Mapping[str, SourceDescriptor]:
        return {d.source_id: d for d in self.sources}

    @model_validator(mode="after")
    def _coherence(self) -> SourceRegistry:
        ids = [d.source_id for d in self.sources]
        if len(set(ids)) != len(ids):
            raise ValueError("identifiant de source en double")
        known = set(ids)
        for d in self.sources:
            for f in d.fallbacks:
                if f.source_id not in known:
                    raise ValueError(f"{d.source_id} : secours inconnu {f.source_id}")
        return self


def load_registry(path: Path) -> SourceRegistry:
    return load_yaml_model(path, SourceRegistry)


@dataclass(frozen=True, slots=True)
class Finding:
    level: Literal["refus", "avertissement", "information"]
    message: str


def _granted(d: SourceDescriptor) -> tuple[str, ...]:
    return tuple(u for u in ALL_USES if d.rights.allows(u))


def check(registry: SourceRegistry, today: date) -> list[Finding]:
    """Constats sur un registre déjà valide au regard des contrats ; ``today`` est fourni par l'appelant."""
    findings: list[Finding] = []
    active_kinds: set[SourceKind] = set()
    for d in registry.sources:
        granted = _granted(d)
        if d.status == "ACTIVE":
            active_kinds.update(d.kinds)
            findings.append(Finding("refus", f"{d.source_id} : {ACTIVE_REFUSAL}"))
            if d.paid:
                findings.append(Finding("refus", f"{d.source_id} : source payante active (budget payant à zéro)"))
            if d.quota_per_day is None:
                findings.append(Finding("avertissement", f"{d.source_id} : aucun quota quotidien borné"))
        elif d.status == "CANDIDATE":
            findings.append(
                Finding("information", f"{d.source_id} : candidate, aucun appel avant l'accord du propriétaire")
            )
        if granted and d.rights.reviewed_on is not None and today - d.rights.reviewed_on > RIGHTS_REVIEW_MAX_AGE:
            findings.append(
                Finding("avertissement", f"{d.source_id} : conditions lues le {d.rights.reviewed_on}, à relire")
            )
        if d.status != "RETIRED":
            if d.rights.terms_url is None or d.rights.reviewed_on is None:
                findings.append(
                    Finding(
                        "avertissement",
                        f"{d.source_id} : licence non vérifiée ({d.licence_kind} déclaré, conditions non consignées)",
                    )
                )
            if d.rights.terms_url is None:
                level: Literal["avertissement", "information"] = "avertissement" if granted else "information"
                findings.append(Finding(level, f"{d.source_id} : URL des conditions d'utilisation non renseignée"))
            if not granted:
                findings.append(
                    Finding("information", f"{d.source_id} : aucun droit établi, aucune contribution à une décision")
                )
        if d.secret_ref is not None and d.status != "RETIRED":
            findings.append(
                Finding(
                    "information",
                    f"{d.source_id} : clé attendue au coffre-fort sous « {d.secret_ref} », saisie par le propriétaire",
                )
            )
    for kind in sorted({k for d in registry.sources for k in d.kinds} - active_kinds):
        findings.append(Finding("information", f"type {kind} : aucune source active"))
    return findings


def describe(d: SourceDescriptor) -> str:
    granted = _granted(d)
    rights = ",".join(granted) if granted else "aucun droit établi"
    quota = "non borné" if d.quota_per_day is None else f"{d.quota_per_day}/jour"
    return (
        f"{d.source_id} [{d.status}, {d.access}, {d.billing}] types={','.join(d.kinds)} droits={rights} "
        f"quota={quota} intervalle={d.min_interval_seconds}s"
        + (f" clé={d.secret_ref}" if d.secret_ref else "")
        + (f" secours={','.join(f'{f.kind}:{f.source_id}' for f in d.fallbacks)}" if d.fallbacks else "")
    )
