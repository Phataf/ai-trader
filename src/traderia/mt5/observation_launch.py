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

Comptes B et C (``--account-ref``, liste fermée, A par défaut ; R et le laboratoire refusés) : la première lecture de
chacun demande une confirmation distincte du propriétaire. Même rapport, à deux différences près : ``account``, et
``mt5_called`` en plus, vrai dès l'appel à ``initialize``, même s'il lève ou échoue, faux pour tout refus antérieur. Le
rapport de A ne le porte pas : son lecteur, dans l'interface, refuse tout champ inconnu.

**L'ordre diffère de celui de A** : le fichier des comptes, qui n'est pas une lecture MT5, est examiné avant le verrou ;
un compte absent ou non rempli est donc refusé sans demander le verrou. A garde le sien, verrou puis configuration.

Un compte, un terminal : deux entrées remplies de même numéro et serveur (``ACCOUNT_DECLARED_TWICE``) ou deux entrées de
même terminal (``TERMINAL_SHARED``) font refuser toute lecture, celle de A comprise. Aucune option ne s'abrège :
``--account`` serait sinon lu comme ``--accounts``.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Iterable, Sequence
from pathlib import Path, PureWindowsPath
from typing import Final

from pydantic import ValidationError

from traderia.config import ConfigError, read_yaml
from traderia.core.contracts import RateLimitPolicy
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import SystemClock
from traderia.observability.logging import configure_logging

from .accounts import DemoAccountConfig, load_demo_accounts
from .host import HostUnreadableError, LocalMachine
from .observation import (
    OBSERVABLE_ACCOUNTS,
    OBSERVED_ACCOUNT,
    Observation,
    ObservationFacts,
    ObservationStoppedError,
    Progress,
)
from .official import OfficialModuleUnavailableError, is_official_module, load_official_module
from .rate_limit import RateLimiter
from .read_lock import ReadLockRefusedError, held

__all__ = ["HostUnreadableError", "OfficialModuleUnavailableError", "load_official_module", "main"]

ACCOUNTS: Final = Path("config/demo/accounts.yaml")
COMPLIANCE: Final = Path("config/compliance.yaml")
PROGRAM: Final = "python -m traderia.mt5.observation_launch"

type Report = dict[str, object]
type Checked = tuple[DemoAccountConfig, RateLimitPolicy]


class _RefusedError(Exception):
    def __init__(self, *reasons: str) -> None:
        super().__init__(*reasons)
        self.reasons = reasons


def local_machine() -> LocalMachine:
    return LocalMachine()


def build_limiter(policy: RateLimitPolicy) -> RateLimiter:
    """Débits du Compliance Engine, sans journal de budget : le lanceur n'écrit rien."""
    return RateLimiter(policy, monotonic=time.monotonic, sleep=time.sleep)


def _letter(account: str) -> str:
    return account.removeprefix("xm-demo-").upper()


def _require_isolated(entries: Iterable[DemoAccountConfig]) -> None:
    """Un compte, un terminal. Une entrée non remplie (numéro 0, serveur vide) n'a pas d'identité à comparer."""
    known = tuple(entries)
    identities = [(entry.login, entry.server) for entry in known if entry.is_filled]
    terminals = [PureWindowsPath(entry.terminal_path) for entry in known]
    reasons = []
    if len(set(identities)) != len(identities):
        reasons.append("ACCOUNT_DECLARED_TWICE")
    if len(set(terminals)) != len(terminals):
        reasons.append("TERMINAL_SHARED")
    if reasons:
        raise _RefusedError(*reasons)


def _configuration(account: str, accounts: Path, compliance: Path) -> Checked:
    try:
        known = load_demo_accounts(accounts)
        config = known.get(account)
        if config is None:
            raise _RefusedError(f"ACCOUNT_{_letter(account)}_NOT_CONFIGURED")
        config.require_filled()
        _require_isolated(known.values())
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


def _called(account: str, called: bool) -> Report:
    """B et C seulement : le rapport de A reste identique à l'octet (en-tête du module)."""
    return {} if account == OBSERVED_ACCOUNT else {"mt5_called": called}


def _facts(account: str, facts: ObservationFacts) -> Report:
    report: Report = {
        "result": "observé",
        "data_origin": facts.data_origin.value,
        "account": "compte de démo A",  # littéral : la boucle et l'interface comparent cette phrase
        "controls": "contrôles 1 à 6 du texte n° 2 satisfaits au rattachement",
        "trading_rights": facts.trading_rights,
        "authentication": facts.authentication,
        "account_trade_allowed": facts.account_trade_allowed,
        "dlls_allowed": _plain(facts.dlls_allowed),
        "terminal_build": _plain(facts.build),
        "symbols": "non lus : leur relevé demande un second feu vert",
    }
    if account != OBSERVED_ACCOUNT:
        report["account"] = f"compte de démo {_letter(account)}"
    return report


def _refusal(account: str, *reasons: str) -> Report:
    """Refus avant toute lecture."""
    report: Report = {"result": "refus", "data_origin": None, "palier": None, "reasons": list(reasons)}
    return report | _called(account, False) | _progress(Progress())


def _observe(account: str, accounts: Path, compliance: Path, checked: Checked | None) -> tuple[int, Report]:
    """``checked`` : la configuration déjà examinée (B et C) ; ``None`` pour A, qui la lit ici, sous le verrou."""
    origin: str | None = None
    observation: Observation | None = None
    try:
        config, policy = _configuration(account, accounts, compliance) if checked is None else checked
        try:
            module = load_official_module()
        except OfficialModuleUnavailableError:
            raise _RefusedError("OFFICIAL_PACKAGE_UNAVAILABLE") from None
        origin = (DataOrigin.XM_DEMO if is_official_module(module) else DataOrigin.SIMULATED).value
        observation = Observation(
            module,
            config,
            build_limiter(policy),
            machine=local_machine(),
            clock=_clock(),
            history_baseline=False,
            account=account,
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
        report |= _called(account, observation is not None and observation.called)
        return 1, report | _progress(Progress() if observation is None else observation.progress)
    return 0, _facts(account, facts) | _called(account, True) | _progress(observation.progress)


def _locked(account: str, accounts: Path, compliance: Path) -> tuple[int, Report]:
    """L'observation sous le verrou des lectures ; un refus du verrou ne lit rien. B et C : configuration examinée avant
    le verrou, puis gardée en mémoire ; A : verrou d'abord (en-tête du module)."""
    checked: Checked | None = None
    if account != OBSERVED_ACCOUNT:
        try:
            checked = _configuration(account, accounts, compliance)
        except _RefusedError as refused:
            return 1, _refusal(account, *refused.reasons)
    try:
        with held():
            code, report = _observe(account, accounts, compliance, checked)
    except ReadLockRefusedError as refused:
        return 1, _refusal(account, refused.reason)
    return code, report


def _clock() -> SystemClock:
    return SystemClock()


def _account_option() -> argparse.ArgumentParser:
    """L'option du compte seule : ``run`` la lit avant ``main`` pour nommer les journaux."""
    option = argparse.ArgumentParser(prog=PROGRAM, add_help=False, allow_abbrev=False)
    option.add_argument(
        "--account-ref", choices=OBSERVABLE_ACCOUNTS, default=OBSERVED_ACCOUNT, help="compte de démo à observer"
    )
    return option


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=PROGRAM,
        parents=[_account_option()],
        allow_abbrev=False,
        description="Observation d'un compte de démo (A par défaut) : lecture seule, aucun ordre, aucun symbole.",
    )
    parser.add_argument("--accounts", type=Path, default=ACCOUNTS, help="comptes de démo (sans secret)")
    parser.add_argument("--compliance", type=Path, default=COMPLIANCE, help="débits du Compliance Engine")
    arguments = parser.parse_args(argv)
    code, report = _locked(arguments.account_ref, arguments.accounts, arguments.compliance)
    sys.stdout.write(json.dumps(report, ensure_ascii=True, indent=2) + "\n")
    return code


def run() -> int:
    """Point d'entrée de ``python -m`` : les journaux vont sur la sortie d'erreur, en JSON filtré, pour que la sortie
    standard ne porte que le rapport."""
    account = _account_option().parse_known_args()[0].account_ref
    configure_logging(service=f"observation-account-{_letter(account).lower()}", level="WARNING")
    return main()


if __name__ == "__main__":
    raise SystemExit(run())
