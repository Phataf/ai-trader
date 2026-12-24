"""Nom MT5 exact d'un instrument, déclaré par compte de démo (``config/demo/symbols.yaml``, versionné, sans secret).

Un même instrument n'a pas le même nom sur tous les comptes. Le nom se déclare, compte par compte, avec la date et la
nature du constat ; il n'est jamais deviné, ni tiré d'un nom voisin. Un compte ou un instrument absent n'a pas de nom :
l'appelant refuse. Un fichier qui n'est pas entièrement valide est refusé, et seuls des comptes de démo y sont admis.

L'emplacement est fixe : aucun paramètre ne le change, pour que la lecture du terminal et l'import du laboratoire
s'appuient sur la même déclaration.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator

from traderia.config.loading import ConfigError, parse_yaml
from traderia.core.contracts.base import Symbol

EUR_USD: Final = "fx:EUR/USD"
SYMBOLS_FILE: Final = Path(__file__).resolve().parents[3] / "config" / "demo" / "symbols.yaml"

_DemoAccount = Annotated[str, StringConstraints(pattern=r"^xm-demo-[a-z0-9][a-z0-9\-]*$", max_length=40)]
InstrumentName = Annotated[str, StringConstraints(pattern=r"^(?:fx|metal):[A-Z]{3}/[A-Z]{3}$")]


class DeclaredSymbol(BaseModel):
    """Un nom constaté sur un compte."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: Symbol
    observed_on: date
    evidence: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]


class _SymbolsFile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    version: Literal[1]
    accounts: Annotated[
        dict[_DemoAccount, Annotated[dict[InstrumentName, DeclaredSymbol], Field(min_length=1)]], Field(min_length=1)
    ]

    @field_validator("accounts")
    @classmethod
    def _one_instrument_per_symbol(
        cls, value: dict[str, dict[str, DeclaredSymbol]]
    ) -> dict[str, dict[str, DeclaredSymbol]]:
        for declared in value.values():
            if len({item.symbol for item in declared.values()}) != len(declared):
                raise ValueError("un symbole déclaré pour deux instruments d'un même compte")
        return value


@dataclass(frozen=True, slots=True)
class DeclaredSymbols:
    accounts: Mapping[str, Mapping[str, DeclaredSymbol]]
    sha256: str  # empreinte des octets lus

    def name(self, account_ref: str, instrument: str) -> str | None:
        """Nom exact déclaré, ou ``None`` : l'appelant refuse, il ne cherche pas un nom voisin."""
        declared = self.accounts.get(account_ref, {}).get(instrument)
        return None if declared is None else declared.symbol

    @property
    def by_symbol(self) -> dict[str, dict[str, str]]:
        """La même déclaration lue dans l'autre sens : compte, puis symbole exact, puis instrument."""
        return {ref: {item.symbol: name for name, item in declared.items()} for ref, declared in self.accounts.items()}


def load_declared_symbols() -> DeclaredSymbols:
    """``ConfigError`` pour tout fichier absent, illisible ou qui n'est pas entièrement valide."""
    name = SYMBOLS_FILE.name
    try:
        content = SYMBOLS_FILE.read_bytes()
        text = content.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        raise ConfigError(f"{name} : illisible") from None
    data = parse_yaml(text, origin=name)
    try:
        found = _SymbolsFile.model_validate(data)
    except ValidationError as error:
        fields = ", ".join(".".join(str(part) for part in item["loc"]) for item in error.errors())
        raise ConfigError(f"{name} : non conforme ({fields})") from None
    return DeclaredSymbols(accounts=found.accounts, sha256=hashlib.sha256(content).hexdigest())
