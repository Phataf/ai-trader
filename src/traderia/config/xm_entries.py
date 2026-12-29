"""Réglages des entrées d'un compte XM (ADR 0058, § 8), sans secret : l'âge des faits lus avant de juger, le nombre de
symboles et l'attente d'une intention. Chaque valeur est écrite, bornée et sans défaut.

Rien n'est mesuré chez XM. Ce module n'applique rien : ``xm_symbol_turns`` et le juge appliquent les âges,
``xm_entry_wait`` l'attente.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field

from .loading import load_yaml_model

DEFAULT_XM_ENTRIES_PATH: Final = Path("config/ops/xm-entries.yaml")


class XmEntries(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    spec_max_age_seconds: Annotated[int, Field(ge=10, le=60)]
    margin_max_age_seconds: Annotated[int, Field(ge=10, le=60)]
    """Si le levier du compte baisse, la marge jugée reste trop basse pendant cet âge, au plus."""
    most_symbols: Annotated[int, Field(ge=1, le=10)]
    longest_wait_seconds: Annotated[int, Field(ge=10, le=300)]
    validity_left_seconds: Annotated[int, Field(ge=5, le=60)]

    @property
    def facts_max_age(self) -> timedelta:
        """Les caractéristiques et les marges se lisent ensemble : le plus petit des deux âges vaut pour elles."""
        return timedelta(seconds=min(self.spec_max_age_seconds, self.margin_max_age_seconds))

    @property
    def longest_wait(self) -> timedelta:
        return timedelta(seconds=self.longest_wait_seconds)

    @property
    def validity_left(self) -> timedelta:
        return timedelta(seconds=self.validity_left_seconds)


def load_xm_entries(path: Path = DEFAULT_XM_ENTRIES_PATH) -> XmEntries:
    return load_yaml_model(path, XmEntries)


__all__ = ["DEFAULT_XM_ENTRIES_PATH", "XmEntries", "load_xm_entries"]
