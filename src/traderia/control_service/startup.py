"""Démarrage : quels comptes le service attend, lesquels sont « les autres » pour un compte jugé, et le calendrier des
cycles. La racine transmet ce calendrier sans importer ``cycles`` : seul ce service réunit ``control`` et ``cycles``."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from traderia.config.accounts import ExpectedAccounts, load_expected_accounts
from traderia.cycles.schedule import CycleCalendar, load_cycle_calendar
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


class UnexpectedAccountError(ValueError):
    """Compte absent de la configuration, ou entrée pas encore remplie : il n'est pas jugé."""


@dataclass(frozen=True, slots=True)
class ServiceAccounts:
    expected: ExpectedAccounts

    def others(self, account_ref: str) -> frozenset[str]:
        """Comptes qu'une règle entre comptes doit voir, jamais « aucun » par défaut."""
        if account_ref not in self.expected.refs:
            raise UnexpectedAccountError("compte non attendu par la configuration")
        return self.expected.refs - {account_ref}


def cycle_calendar(path: Path) -> CycleCalendar:
    return load_cycle_calendar(path)


def expected_accounts(path: Path) -> ServiceAccounts:
    """``ConfigError`` si le fichier n'est pas entièrement valide ou ne contient aucun compte rempli."""
    accounts = load_expected_accounts(path)
    _log.info("control_service_accounts_expected", accounts=sorted(accounts.refs))
    if accounts.templates:
        _log.warning("control_service_accounts_not_filled", accounts=list(accounts.templates))
    return ServiceAccounts(accounts)
