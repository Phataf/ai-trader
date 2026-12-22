"""Comptes de démo déclarés par le propriétaire (``config/demo/accounts.yaml``, local, sans secret ; ADR 0003 et 0026).

Le fichier nomme chaque compte, son numéro et son serveur (non secrets), le terminal portable, la devise et le levier
attendus, et l'entrée du coffre-fort. Il ne décrit que des comptes de DÉMO : le mode réel est refusé au chargement.

Deux lecteurs, une seule définition d'une entrée valide :

- ``load_demo_accounts`` : le connecteur, qui a besoin du numéro et du serveur ;
- ``load_expected_accounts`` : le service de contrôle, qui n'en reçoit que les références. Une seule entrée invalide, en
  double ou hors démo arrête son démarrage, et aucun message ne cite le contenu du fichier.

Le compte d'une session simulée (``SimulatedAccountConfig``) a son propre type, sans terminal ni entrée du coffre. Il ne
se charge d'aucun de ces fichiers, et le connecteur XM le refuse.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from traderia.config.loading import ConfigError, read_yaml
from traderia.config.simulation_session import SIMULATION_SESSION_PATTERN


class DemoAccountConfig(BaseModel):
    """Un compte de démo. ``login`` et ``server`` à zéro et vides : modèle non rempli (fichier d'exemple)."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    account_ref: Annotated[str, Field(pattern=r"^xm-demo-[a-z0-9][a-z0-9\-]*$", max_length=40)]
    mode: Literal["DEMO"]
    approach: str
    login: Annotated[int, Field(ge=0)]
    server: Annotated[str, Field(max_length=64)]
    terminal_path: Annotated[str, Field(min_length=1, max_length=260)]
    portable: bool = False  # terminal installé en mode portable (données à côté de terminal64.exe)
    account_type: str
    expected_currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    expected_leverage: Annotated[int, Field(gt=0)]
    secret_ref: str

    @model_validator(mode="after")
    def _coherence(self) -> DemoAccountConfig:
        if self.secret_ref != f"{self.account_ref}.password":
            raise ValueError("secret_ref doit être <account_ref>.password (coffre-fort cloisonné par compte)")
        return self

    @property
    def is_filled(self) -> bool:
        return self.login > 0 and bool(self.server)

    def require_filled(self) -> DemoAccountConfig:
        if not self.is_filled:
            raise ConfigError(f"{self.account_ref} : numéro et serveur du compte de démo à renseigner")
        return self


SIMULATED_SERVER: Final = "traderia-simulation"


def simulated_login(account_ref: str) -> int:
    """Numéro fictif d'une session : son rang, lu dans son nom."""
    if re.fullmatch(SIMULATION_SESSION_PATTERN, account_ref) is None:
        raise ValueError("nom de session attendu, de sim-s01 à sim-s99")
    return int(account_ref.removeprefix("sim-s"))


class SimulatedAccountConfig(BaseModel):
    """Compte d'une session simulée. Son numéro est le rang lu dans son nom, son serveur est une constante : rien de
    cette identité fictive ne se règle."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    account_ref: Annotated[str, Field(pattern=SIMULATION_SESSION_PATTERN)]
    mode: Literal["DEMO"] = "DEMO"
    expected_currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    expected_leverage: Annotated[int, Field(gt=0)]

    @property
    def login(self) -> int:
        return simulated_login(self.account_ref)

    @property
    def server(self) -> str:
        return SIMULATED_SERVER


def load_demo_accounts(path: Path) -> dict[str, DemoAccountConfig]:
    """Charge ``accounts:`` ; refuse un compte réel, un doublon ou un champ inconnu."""
    data = read_yaml(path)
    entries = data.get("accounts")
    if not isinstance(entries, list):
        raise ConfigError(f"{path.name} : liste 'accounts' attendue")
    accounts: dict[str, DemoAccountConfig] = {}
    for entry in entries:
        if isinstance(entry, dict) and entry.get("mode") != "DEMO":
            raise ConfigError(f"{path.name} : seuls des comptes de démo sont admis (mode réel verrouillé, ADR 0026)")
        account = DemoAccountConfig.model_validate(entry)
        if account.account_ref in accounts:
            raise ConfigError(f"{path.name} : compte {account.account_ref} en double")
        accounts[account.account_ref] = account
    return accounts


@dataclass(frozen=True, slots=True)
class ExpectedAccounts:
    """Références seules. Tout compte rempli est attendu, même sans mandat : il peut porter une position ouverte à la
    main, que les règles entre comptes doivent voir."""

    refs: frozenset[str]
    templates: tuple[str, ...]  # entrées laissées comme dans le modèle : pas encore des comptes

    def __post_init__(self) -> None:
        if not self.refs:
            raise ValueError("aucun compte de démo rempli")


def load_expected_accounts(path: Path) -> ExpectedAccounts:
    """``ConfigError`` pour tout fichier qui n'est pas entièrement valide, ou sans aucun compte rempli."""
    reason = ""
    accounts: dict[str, DemoAccountConfig] = {}
    try:
        accounts = load_demo_accounts(path)
    except (ConfigError, ValidationError, UnicodeDecodeError):
        reason = "illisible, ou une entrée invalide, en double ou hors démo"
    identities = Counter((a.login, a.server) for a in accounts.values() if a.is_filled)
    if any(not a.is_filled and (a.login or a.server) for a in accounts.values()):
        reason = "une entrée n'a que son numéro ou que son serveur"
    elif any(count > 1 for count in identities.values()):
        reason = "un même compte est déclaré sous deux références"
    elif not reason and not identities:
        reason = "aucun compte de démo rempli"
    if reason:  # levée hors du bloc ``except`` : la cause, qui cite le fichier, n'est pas rattachée
        raise ConfigError(f"fichier des comptes : {reason}")
    return ExpectedAccounts(
        refs=frozenset(ref for ref, a in accounts.items() if a.is_filled),
        templates=tuple(sorted(ref for ref, a in accounts.items() if not a.is_filled)),
    )
