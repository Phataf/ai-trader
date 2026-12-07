"""Enregistrements propres au registre (jalon 2.2) : exécutions d'expériences et contrôles de rejeu. Ce ne sont pas des
contrats du noyau : ils ne sortent pas du laboratoire."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from pydantic import Field, model_validator

from traderia.core.contracts.base import ContractModel, Sha256Hex, UtcDatetime
from traderia.core.contracts.lab import Actor, Claim, ReproducibilityRecord

GitCommit = Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]


class ResearchRun(ContractModel):
    """Une exécution d'une expérience préenregistrée. Ses expositions sont consignées avant toute lecture ; une
    exécution sans résultat est une interruption, close par un résultat ``ABORTED`` avant tout nouvel essai."""

    run_id: UUID
    experiment_id: UUID
    claim: Claim
    started_at: UtcDatetime
    started_by: Actor
    code_ref: GitCommit
    code_dirty: bool
    environment_sha256: Sha256Hex


class ReplayCheck(ContractModel):
    """Rejeu d'un résultat enregistré : mêmes empreintes de code, de données, de configuration, de graine et
    d'environnement ; le résultat recalculé doit avoir la même empreinte canonique (identifiants et dates exclus)."""

    check_id: UUID
    result_id: UUID
    checked_at: UtcDatetime
    expected_sha256: Sha256Hex
    actual_sha256: Sha256Hex
    matched: bool
    replay: ReproducibilityRecord
    differences: tuple[Annotated[str, Field(max_length=300)], ...] = ()

    @model_validator(mode="after")
    def _verdict(self) -> ReplayCheck:
        if self.matched != (self.expected_sha256 == self.actual_sha256):
            raise ValueError("matched = empreintes égales")
        if self.matched and self.differences:
            raise ValueError("un rejeu conforme ne liste aucune différence")
        return self
