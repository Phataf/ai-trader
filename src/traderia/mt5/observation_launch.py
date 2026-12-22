"""Lanceur de l'observation du compte de démo A (texte n° 2, approuvé avec 2-a) :
``uv run python -m traderia.mt5.observation_launch``.

Il vit dans le connecteur, parce que seul le connecteur importe MetaTrader5 ; aucune commande ``traderia`` ne
l'appelle. Le propriétaire le lance lui-même, jamais un service ni une tâche planifiée, et **la première exécution
demande son feu vert distinct** (docs/runbook/cli-administration.md).

Il s'en tient aux faits du rattachement : les contrôles 1 à 6 du texte, lus par paliers (poste, terminal, compte,
engagements ; ``traderia.mt5.observation``), puis ``ObservationFacts`` et les deux phrases du rapport. Sans lot, il ne
lit pas l'historique : la référence d'historique ne sert qu'aux lots d'une collecte. Aucune liste de symboles, aucune
fiche, aucun prix : leur relevé demande un second feu vert. Aucune lecture du coffre, aucune écriture en base ni dans un
fichier ; un rapport JSON sur la sortie standard, sans numéro de compte, serveur, nom, solde ni équité. Code de sortie 1
à chaque refus, avec le palier en échec (ou ``null`` hors des paliers), les codes des motifs et jamais l'erreur
d'origine. Un échec de ``initialize`` (``ATTACH_FAILED``, ou ``UNEXPECTED_FAILURE`` s'il a levé) porte en plus
``attach_error_code`` : le code entier de ``last_error``, lu juste après, ou ``null`` s'il n'a pas pu être lu (D11-e) ;
ce lanceur ne l'interprète pas.

Chaque rapport, réussite ou refus, porte trois résultats distincts (D11, ``balance_read``) : ``attached``
(``initialize`` a rendu ``True``), ``account_checked`` (palier compte passé) et ``balance_read`` (solde de ce même
résultat lu et validé). Des booléens seulement, jamais le montant.

Verrou des lectures MT5 (``traderia.mt5.read_lock``) : pris juste après l'analyse des arguments, avant la configuration,
le paquet et la table des processus ; rendu en dernier, après ``shutdown``, dans tous les cas. Refusé : code 1, résultat
« refus », palier ``null``, motif ``READ_LOCK_HELD`` ou ``READ_LOCK_UNAVAILABLE``, rien n'est lu.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from pydantic import ValidationError

from traderia.config import ConfigError, read_yaml
from traderia.core.contracts import RateLimitPolicy
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import SystemClock
from traderia.observability.logging import configure_logging

from .accounts import DemoAccountConfig, load_demo_accounts
from .host import HostUnreadableError, LocalMachine
from .observation import OBSERVED_ACCOUNT, Observation, ObservationFacts, ObservationStoppedError, Progress
from .official import OfficialModuleUnavailableError, is_official_module, load_official_module
from .rate_limit import RateLimiter
from .read_lock import ReadLockRefusedError, held

__all__ = ["HostUnreadableError", "OfficialModuleUnavailableError", "load_official_module", "main"]

ACCOUNTS: Final = Path("config/demo/accounts.yaml")
COMPLIANCE: Final = Path("config/compliance.yaml")

type Report = dict[str, object]


class _RefusedError(Exception):
    def __init__(self, *reasons: str) -> None:
        super().__init__(*reasons)
        self.reasons = reasons


def local_machine() -> LocalMachine:
    return LocalMachine()


def build_limiter(policy: RateLimitPolicy) -> RateLimiter:
    """Débits du Compliance Engine, sans journal de budget : le lanceur n'écrit rien."""
    return RateLimiter(policy, monotonic=time.monotonic, sleep=time.sleep)


def _configuration(accounts: Path, compliance: Path) -> tuple[DemoAccountConfig, RateLimitPolicy]:
    try:
        known = load_demo_accounts(accounts)
        config = known.get(OBSERVED_ACCOUNT)
        if config is None:
            raise _RefusedError("ACCOUNT_A_NOT_CONFIGURED")
        config.require_filled()
        policy = RateLimitPolicy.model_validate(read_yaml(compliance)["compliance"])
    except (ConfigError, ValidationError, KeyError, TypeError):
        raise _RefusedError("CONFIGURATION_REFUSED") from None
    return config, policy


def _plain(value: object) -> bool | int | str | None:
    return value if isinstance(value, bool | int | str) else None


def _progress(progress: Progress) -> Report:
    return {
        "attached": progress.attached,
        "account_checked": progress.account_checked,
        "balance_read": progress.balance_read,
    }


def _facts(facts: ObservationFacts) -> Report:
    return {
        "result": "observé",
        "data_origin": facts.data_origin.value,
        "account": "compte de démo A",
        "controls": "contrôles 1 à 6 du texte n° 2 satisfaits au rattachement",
        "trading_rights": facts.trading_rights,
        "authentication": facts.authentication,
        "account_trade_allowed": facts.account_trade_allowed,
        "dlls_allowed": _plain(facts.dlls_allowed),
        "terminal_build": _plain(facts.build),
        "symbols": "non lus : leur relevé demande un second feu vert",
    }


def _observe(accounts: Path, compliance: Path) -> tuple[int, Report]:
    origin: str | None = None
    observation: Observation | None = None
    try:
        config, policy = _configuration(accounts, compliance)
        try:
            module = load_official_module()
        except OfficialModuleUnavailableError:
            raise _RefusedError("OFFICIAL_PACKAGE_UNAVAILABLE") from None
        origin = (DataOrigin.XM_DEMO if is_official_module(module) else DataOrigin.SIMULATED).value
        observation = Observation(
            module, config, build_limiter(policy), machine=local_machine(), clock=_clock(), history_baseline=False
        )
        try:
            facts = observation.open()
        finally:
            observation.close()
    except (_RefusedError, ObservationStoppedError) as stopped:
        report: Report = {"result": "refus", "data_origin": origin, "palier": None, "reasons": list(stopped.reasons)}
        if isinstance(stopped, ObservationStoppedError):
            report["palier"] = stopped.tier
            if stopped.initialize_failed:  # entier brut ou null ; seule la grille v3 l'interprète (D11-e)
                report["attach_error_code"] = stopped.attach_error_code
        return 1, report | _progress(Progress() if observation is None else observation.progress)
    return 0, _facts(facts) | _progress(observation.progress)


def _locked(accounts: Path, compliance: Path) -> tuple[int, Report]:
    """L'observation sous le verrou des lectures ; un refus du verrou ne lit rien."""
    try:
        with held():
            code, report = _observe(accounts, compliance)
    except ReadLockRefusedError as refused:
        refusal: Report = {"result": "refus", "data_origin": None, "palier": None, "reasons": [refused.reason]}
        return 1, refusal | _progress(Progress())
    return code, report


def _clock() -> SystemClock:
    return SystemClock()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m traderia.mt5.observation_launch",
        description="Observation du compte de démo A (texte n° 2) : lecture seule, aucun ordre, aucun symbole.",
    )
    parser.add_argument("--accounts", type=Path, default=ACCOUNTS, help="comptes de démo (sans secret)")
    parser.add_argument("--compliance", type=Path, default=COMPLIANCE, help="débits du Compliance Engine")
    arguments = parser.parse_args(argv)
    code, report = _locked(arguments.accounts, arguments.compliance)
    sys.stdout.write(json.dumps(report, ensure_ascii=True, indent=2) + "\n")
    return code


def run() -> int:
    """Point d'entrée de ``python -m`` : les journaux vont sur la sortie d'erreur, en JSON filtré, pour que la sortie
    standard ne porte que le rapport."""
    configure_logging(service="observation-account-a", level="WARNING")
    return main()


if __name__ == "__main__":
    raise SystemExit(run())
