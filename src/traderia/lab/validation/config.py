"""Seuils préenregistrés de la validation (``config/lab/validation.yaml``), jalon 2.4.

Accordé par la coordination le 2026-12-07 à cinq conditions : aucun secret ; une ligne dans ``config/README.md`` ;
lecture par un chargeur typé qui refuse les champs inconnus ; une modification ultérieure ne change jamais une
expérience déjà enregistrée ; tout changement de seuil est un changement de règle du laboratoire, dans une PR qui
montre l'ancienne et la nouvelle valeur.

Les seuils sont des ``Decimal`` (forme canonique exacte, aucun flottant dans une empreinte) ; ils deviennent des
flottants au seul moment du calcul.

Mise en œuvre : le fichier contient des **versions** en ajout seul, chacune avec sa date d'adoption. L'empreinte
sha256 de chaque version (forme canonique de son contenu validé) est **épinglée** ici (``PINNED_SHA256``) : une version
adoptée modifiée, ou une version non épinglée, fait échouer le chargement. Une expérience est jugée avec la version en
vigueur à ``registered_at`` ; la version et son empreinte sont consignées dans les indicateurs du résultat.

Version 2 (N13-bis, décision du propriétaire du 2026-12-16) : un protocole complet ou rien (``frozen``, ``primary``,
``sealed_segment``, ``rejection``), un seul regard d'efficacité (option A), le témoin jugé sur sa distribution de
graines (``random_baseline.seeds`` et ``p_max``) au lieu de l'écart ponctuel (``min_margin``). Les seuils gelés ont
des bornes dans le type : une version qui les baisse est illisible. Les champs absents ne comptent pas dans
l'empreinte, si bien que l'empreinte de la version 1 ne change pas.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from typing import Annotated, Final, Literal

import yaml
from pydantic import Field, ValidationError, field_validator, model_validator

from traderia.core.contracts.base import ContractModel, UtcDatetime
from traderia.core.signing import canonical_json

from .errors import ValidationRuleError
from .splits import MAX_EMBARGO_TRADING_DAYS

DEFAULT_PATH: Final = Path(__file__).resolve().parents[4] / "config" / "lab" / "validation.yaml"
PINNED_SHA256: Final[Mapping[str, str]] = {
    "1": "5b52c9e3ba42267dc9bea693eab4a0e518dfd799ffa33c559e5f7cdd675b9080",
    "2": "51d580296c774764d82526840f727cffc3aada18939dfd4ac6a01c5a37d340fe",
}
"""Empreinte de chaque version adoptée. Une nouvelle version s'y ajoute dans la même PR que le fichier."""


class SequentialThresholds(ContractModel):
    look_fractions: Annotated[tuple[Decimal, ...], Field(min_length=1, max_length=10)]

    @field_validator("look_fractions")
    @classmethod
    def _fractions(cls, value: tuple[Decimal, ...]) -> tuple[Decimal, ...]:
        if any(not 0 < f <= 1 for f in value) or value[-1] != 1:
            raise ValueError("fractions dans ]0, 1], la dernière égale à 1")
        if any(a >= b for a, b in pairwise(value)):
            raise ValueError("fractions strictement croissantes")
        return value


class BootstrapThresholds(ContractModel):
    block_length: Annotated[int, Field(ge=1, le=1000)]
    resamples: Annotated[int, Field(ge=999, le=1_000_000)]


class OverfittingThresholds(ContractModel):
    pbo_max: Annotated[Decimal, Field(gt=0, le=Decimal("0.5"), allow_inf_nan=False)]
    cscv_blocks: Annotated[int, Field(ge=2, le=16)]
    dsr_min: Annotated[Decimal, Field(ge=Decimal("0.5"), lt=1, allow_inf_nan=False)]

    @field_validator("cscv_blocks")
    @classmethod
    def _even(cls, value: int) -> int:
        if value % 2:
            raise ValueError("nombre de blocs pair")
        return value


class RandomBaselineThresholds(ContractModel):
    """Version 1 : écart ponctuel ``min_margin`` au témoin de la graine de l'expérience. Version 2 : ``seeds`` témoins
    et valeur p ``(1 + #{témoins >= stratégie}) / (seeds + 1)`` au plus ``p_max``. Jamais les deux."""

    min_margin: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)] | None = None
    seeds: Annotated[int, Field(ge=199, le=100_000)] | None = None
    p_max: Annotated[Decimal, Field(gt=0, le=Decimal("0.05"), allow_inf_nan=False)] | None = None

    @model_validator(mode="after")
    def _one_way(self) -> RandomBaselineThresholds:
        distribution = self.seeds is not None and self.p_max is not None
        point = self.min_margin is not None and self.seeds is None and self.p_max is None
        if not (point or (distribution and self.min_margin is None)):
            raise ValueError("témoin : min_margin seul, ou seeds et p_max ensemble")
        return self

    @property
    def distribution(self) -> bool:
        return self.seeds is not None


class WalkForwardDefaults(ContractModel):
    mode: Literal["ANCHORED", "ROLLING"]
    train_trading_days: Annotated[int, Field(ge=1)]
    test_trading_days: Annotated[int, Field(ge=1)]
    embargo_trading_days: Annotated[int, Field(ge=0, le=MAX_EMBARGO_TRADING_DAYS)]


class FrozenThresholds(ContractModel):
    """Seuils gelés par N13 : les bornes du type interdisent de les baisser."""

    alpha_max: Annotated[Decimal, Field(gt=0, le=Decimal("0.05"), allow_inf_nan=False)]
    min_trades: Annotated[int, Field(ge=200)]
    sealed_trading_days: Annotated[int, Field(ge=120)]


class PrimaryProtocol(ContractModel):
    """Option A : le test principal est le bootstrap par blocs, avec un seul regard d'efficacité."""

    statistic: Literal["block-bootstrap-mean"]


class SealedSegmentThresholds(ContractModel):
    """Lecture du segment final scellé : une séance pour les finalistes des familles, Holm, 30 trades au moins."""

    min_trades: Annotated[int, Field(ge=30)]
    correction: Literal["HOLM"]
    single_session: Literal[True]


class RejectionThresholds(ContractModel):
    """Critères R1 à R8 : ils ne peuvent que rejeter ; les bornes interdisent de les relâcher."""

    r1_top_trades: Annotated[int, Field(ge=5)]
    r1_top_share_max: Annotated[Decimal, Field(gt=0, le=Decimal("0.5"), allow_inf_nan=False)]
    r2_negative_share_max: Annotated[Decimal, Field(ge=0, le=Decimal("0.5"), allow_inf_nan=False)]
    r3_loss_to_win_max: Annotated[Decimal, Field(gt=0, le=2, allow_inf_nan=False)]
    r3_win_rate_below: Annotated[Decimal, Field(ge=Decimal("0.6"), le=1, allow_inf_nan=False)]
    r4_side_loss_max_r: Annotated[Decimal, Field(ge=0, le=Decimal("0.1"), allow_inf_nan=False)]
    r5_block_length: Annotated[int, Field(ge=10, le=1000)]
    r6_window_share_max: Annotated[Decimal, Field(gt=0, le=Decimal("0.5"), allow_inf_nan=False)]


class ValidationThresholds(ContractModel):
    adopted_at: UtcDatetime
    sequential: SequentialThresholds
    bootstrap: BootstrapThresholds
    overfitting: OverfittingThresholds
    random_baseline: RandomBaselineThresholds
    walk_forward: WalkForwardDefaults
    frozen: FrozenThresholds | None = None
    primary: PrimaryProtocol | None = None
    sealed_segment: SealedSegmentThresholds | None = None
    rejection: RejectionThresholds | None = None

    @model_validator(mode="after")
    def _protocol(self) -> ValidationThresholds:
        sections = (self.frozen, self.primary, self.sealed_segment, self.rejection)
        if any(item is None for item in sections) and any(item is not None for item in sections):
            raise ValueError("protocole de la version 2 : frozen, primary, sealed_segment et rejection ensemble")
        if self.protocol_v2:
            if not self.random_baseline.distribution:
                raise ValueError("protocole de la version 2 : témoin jugé sur sa distribution de graines")
            if self.sequential.look_fractions != (Decimal(1),):
                raise ValueError("option A : un seul regard d'efficacité, à l'échantillon préenregistré")
        elif self.random_baseline.distribution:
            raise ValueError("témoin sur sa distribution : seulement avec le protocole de la version 2")
        return self

    @property
    def protocol_v2(self) -> bool:
        return self.frozen is not None


class ValidationConfigFile(ContractModel):
    versions: Annotated[dict[str, ValidationThresholds], Field(min_length=1)]

    @model_validator(mode="after")
    def _distinct_dates(self) -> ValidationConfigFile:
        dates = [item.adopted_at for item in self.versions.values()]
        if len(set(dates)) != len(dates):
            raise ValueError("deux versions adoptées au même instant")
        return self


@dataclass(frozen=True, slots=True)
class BoundThresholds:
    """Seuils appliqués à une expérience : version, empreinte et contenu."""

    version: str
    sha256: str
    thresholds: ValidationThresholds


@dataclass(frozen=True, slots=True)
class ValidationConfig:
    versions: Mapping[str, BoundThresholds]

    def for_registration(self, registered_at: datetime) -> BoundThresholds:
        """Version en vigueur à ``registered_at`` ; refus si aucune ne l'était (l'expérience reste non jugée)."""
        adopted = [item for item in self.versions.values() if item.thresholds.adopted_at <= registered_at]
        if not adopted:
            raise ValidationRuleError("aucun seuil de validation en vigueur à l'enregistrement de l'expérience")
        return max(adopted, key=lambda item: item.thresholds.adopted_at)


def version_sha256(thresholds: ValidationThresholds) -> str:
    """Empreinte de la forme canonique ; un champ absent (``None``) n'y entre pas, si bien qu'ajouter un champ
    facultatif ne change l'empreinte d'aucune version adoptée."""
    return hashlib.sha256(canonical_json(thresholds.model_dump(mode="json", exclude_none=True))).hexdigest()


def load_validation_config(path: Path = DEFAULT_PATH, *, pinned: Mapping[str, str] = PINNED_SHA256) -> ValidationConfig:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        parsed = ValidationConfigFile.model_validate(raw)
    except (OSError, yaml.YAMLError, ValidationError) as error:
        raise ValidationRuleError(f"seuils de validation illisibles ({path.name}) : {error}") from error
    versions: dict[str, BoundThresholds] = {}
    for version, thresholds in parsed.versions.items():
        digest = version_sha256(thresholds)
        if version not in pinned:
            raise ValidationRuleError(f"version {version} des seuils non épinglée (PINNED_SHA256)")
        if pinned[version] != digest:
            raise ValidationRuleError(f"version adoptée {version} des seuils modifiée : ajoutez une version")
        versions[version] = BoundThresholds(version=version, sha256=digest, thresholds=thresholds)
    missing = set(pinned) - set(versions)
    if missing:
        raise ValidationRuleError(f"version adoptée retirée du fichier : {sorted(missing)}")
    return ValidationConfig(versions=versions)


__all__ = [
    "DEFAULT_PATH",
    "PINNED_SHA256",
    "BoundThresholds",
    "FrozenThresholds",
    "PrimaryProtocol",
    "RejectionThresholds",
    "SealedSegmentThresholds",
    "ValidationConfig",
    "ValidationThresholds",
    "load_validation_config",
    "version_sha256",
]
