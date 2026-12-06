"""Base commune des contrats : modèles immuables, champs inconnus refusés, horodatages UTC obligatoires."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Annotated, ClassVar

from pydantic import AfterValidator, BaseModel, ConfigDict, Field


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() != timedelta(0):
        raise ValueError("horodatage UTC obligatoire (fuseau explicite, décalage nul)")
    return value


UtcDatetime = Annotated[datetime, AfterValidator(_ensure_utc)]
"""Date et heure en UTC, fuseau explicite. Toute autre valeur est refusée."""

PositiveDecimal = Annotated[Decimal, Field(gt=0)]
NonNegativeDecimal = Annotated[Decimal, Field(ge=0)]
Fraction = Annotated[Decimal, Field(gt=0, le=1)]
Probability = Annotated[Decimal, Field(ge=0, le=1)]
Symbol = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._#\-]+$")]
AccountRef = Annotated[str, Field(min_length=3, max_length=40, pattern=r"^[a-z0-9][a-z0-9\-]+$")]
Slug = Annotated[str, Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_.\-]+$")]
ShortText = Annotated[str, Field(max_length=500)]
LongText = Annotated[str, Field(max_length=4000)]


class ContractModel(BaseModel):
    """Message échangé entre composants. Immuable ; tout champ inconnu est une erreur."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    CONTRACT_VERSION: ClassVar[int] = 1
