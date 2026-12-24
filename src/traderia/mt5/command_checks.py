"""Vérification d'une commande avant l'envoi (jalon 1.7.2, AC1-11) : signature, puis compte, serveur et mode.

Trois confrontations : la commande à sa signature, la commande à la configuration du terminal, cette configuration au
compte lu dans le terminal. Une signature invalide arrête tout : le reste de la commande n'est ni cru ni comparé.

Une entrée exige en plus un compte conforme en tout point et le trading permis. Une sortie n'exige que le bon compte :
un levier modifié ou un bouton désactivé ne doit pas la retenir, c'est au serveur de la refuser s'il le doit.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from traderia.config.accounts import SimulatedAccountConfig
from traderia.control.keys import HmacKeyRing
from traderia.core.contracts import ManagementCommand, OrderCommand
from traderia.core.ports import BrokerAccountInfo, BrokerTerminalInfo
from traderia.core.signing import SignatureError

from .accounts import DemoAccountConfig, blocking_for_orders, check_account

_IDENTITY: Final = frozenset(
    {
        "ACCOUNT_REAL_REFUSED",
        "ACCOUNT_CONTEST_REFUSED",
        "ACCOUNT_MODE_UNKNOWN",
        "ACCOUNT_LOGIN_MISMATCH",
        "ACCOUNT_SERVER_MISMATCH",
    }
)
"""Écarts qui désignent un autre compte : ils refusent toute commande, sorties comprises."""


@dataclass(frozen=True, slots=True, kw_only=True)
class CommandVerifier:
    """Rend les raisons de refuser ; vide si la commande est conforme. Une lecture impossible lève l'erreur du port."""

    keyring: HmacKeyRing
    expected: DemoAccountConfig | SimulatedAccountConfig
    account_info: Callable[[], BrokerAccountInfo]
    terminal_info: Callable[[], BrokerTerminalInfo]

    def __call__(self, command: OrderCommand | ManagementCommand) -> tuple[str, ...]:
        try:
            self.keyring.verify(command)
        except SignatureError:
            return ("SIGNATURE_INVALID",)
        account, terminal = self.account_info(), self.terminal_info()
        observed = check_account(account, terminal, self.expected)
        if isinstance(command, OrderCommand):
            observed += blocking_for_orders(account, terminal)
        else:
            observed = tuple(reason for reason in observed if reason in _IDENTITY)
        return self._against_configuration(command) + observed

    def _against_configuration(self, command: OrderCommand | ManagementCommand) -> tuple[str, ...]:
        mismatches = {
            "COMMAND_ACCOUNT_MISMATCH": command.account_ref != self.expected.account_ref,
            "COMMAND_LOGIN_MISMATCH": command.expected_login != self.expected.login,
            "COMMAND_SERVER_MISMATCH": command.expected_server != self.expected.server,
            "COMMAND_MODE_MISMATCH": command.mode.value != self.expected.mode,
        }
        return tuple(reason for reason, wrong in mismatches.items() if wrong)
