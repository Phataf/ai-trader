"""Les deux connexions du service XM, chacune dans son objet (ADR 0058, § 2 et 7).

Le démarrage reçoit ces objets, jamais une connexion : il ne peut pas donner à l'exécution celle du contrôle. Chacun dit
ce que sa base répond, refuse une base qui n'a pas ce qu'il faut, puis rend ses ports. Ouvrir et fermer la connexion
revient à celui qui les construit.

``ControlBase.knows_open`` ne sert qu'à l'écran d'un démarrage refusé. ``False`` y veut dire « la base n'en montre pas,
ou n'a pas répondu » : jamais que le compte est vide.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from traderia.config.accounts import SimulatedAccountConfig
from traderia.control.exit_book import ExitBook, ExitBookError, ExitStoreError
from traderia.control.keys import HmacKeyRing
from traderia.control.kill_switch import KillSwitch
from traderia.control_service.xm_start_refusal import entry_may_be_open
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger
from traderia.storage.db.command_journal import CommandJournalError, PgCommandStates
from traderia.storage.db.disposable import DisposableFacts
from traderia.storage.db.records import RecordError
from traderia.storage.db.simulation import (
    LONGEST_WAITS,
    SimulationDatabaseRefusedError,
    require_code_version,
    require_service_limits,
    reread_limits,
)
from traderia.storage.db.simulation_records import SimulationRecords

from .xm_assembly import ControlSide
from .xm_scope import CONTROL_ROLE, EXECUTION_ROLE, read_database
from .xm_stores import LeasedSide, LimitedEngine, control_side, execution_side, exit_journal

_log = get_logger(__name__)

_UNREAD: Final = (
    SQLAlchemyError,
    SimulationDatabaseRefusedError,
    RecordError,
    ValidationError,
    ExitStoreError,
    ExitBookError,
    CommandJournalError,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class ControlBase:
    """``engine`` : sous ``tia_control``. ``stop_accounts`` : **tous** les comptes de l'arrêt d'urgence de ce poste."""

    engine: LimitedEngine
    stop_accounts: tuple[str, ...]

    def facts(self) -> DisposableFacts | None:
        return read_database(self.engine)

    def require(self) -> None:
        """La version du schéma se lit ici seulement : les deux connexions ouvrent la même base, et ``tia_exec`` n'a pas
        le droit de la lire."""
        require_code_version(self.engine)
        require_service_limits(self.engine, longest=reread_limits(CONTROL_ROLE))

    def side(
        self,
        *,
        account: SimulatedAccountConfig,
        magic: int,
        keyring: HmacKeyRing,
        kill_switch: KillSwitch,
        clock: Clock,
    ) -> ControlSide:
        return control_side(
            self.engine,
            account=account,
            magic=magic,
            keyring=keyring,
            kill_switch=kill_switch,
            stop_accounts=self.stop_accounts,
            clock=clock,
        )

    def knows_open(self, account_ref: str) -> bool:
        """La dernière photographie, une fermeture due ou une entrée sans fin prouvée laisse penser qu'une position est
        ouverte. Une lecture en échec n'empêche pas les autres ; sans photographie, une entrée exécutée compte."""
        if not self._read(self._limited, account_ref):  # sans limite, une base occupée retiendrait l'écran
            return False
        seen = self._read(SimulationRecords(self.engine).last_snapshot, account_ref)
        if seen is not None and seen.positions:
            return True
        at = None if seen is None else seen.captured_at
        entries = self._read(PgCommandStates(self.engine).entries, account_ref) or ()
        return bool(self._read(self._due, account_ref)) or any(
            entry_may_be_open(entry.status, noted_at=entry.noted_at, photographed_at=at) for entry in entries
        )

    def _limited(self, _account_ref: str) -> bool:
        """Les attentes seulement : sans la limite des transactions inactives, l'écran doit encore dire ce que la base
        connaît."""
        require_service_limits(self.engine, longest=LONGEST_WAITS)
        return True

    def _due(self, account_ref: str) -> bool:
        return bool(ExitBook.load(exit_journal(self.engine)).open_duties(account_ref))

    @staticmethod
    def _read[T](ask: Callable[[str], T], account_ref: str) -> T | None:
        """``None`` si la base n'a pas répondu : cela se note, et n'affirme rien."""
        try:
            return ask(account_ref)
        except _UNREAD as error:
            _log.warning("runtime.xm_open_positions_unread", account_ref=account_ref, error_type=type(error).__name__)
            return None


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecutionBase:
    """``engine`` : sous ``tia_exec``."""

    engine: LimitedEngine

    def facts(self) -> DisposableFacts | None:
        return read_database(self.engine)

    def require(self) -> None:
        require_service_limits(self.engine, longest=reread_limits(EXECUTION_ROLE))

    def side(self, *, account_ref: str, clock: Clock) -> LeasedSide:
        """Un terminal par compte : le bail porte le nom du compte, et un second service ne peut pas le prendre."""
        return execution_side(self.engine, account_ref=account_ref, terminal_ref=account_ref, clock=clock)


__all__ = ["ControlBase", "ExecutionBase"]
