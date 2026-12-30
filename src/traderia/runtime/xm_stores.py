"""Ce que chaque rôle de la base donne au service XM, une connexion à la fois (ADR 0058, § 2).

``tia_control`` décide et signe ; ``tia_exec`` tient le bail, le journal des commandes et la photographie du compte.
Chaque fonction reçoit **une** connexion, ouverte sous son rôle avec les limites de durée du service, et rend des ports.
Personne ne reçoit les deux.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import NewType

from sqlalchemy import Engine

from traderia.config.accounts import SimulatedAccountConfig
from traderia.control.commands import AccountBinding, CommandSettings
from traderia.control.exit_book import ExitDutyStore
from traderia.control.exit_issuance import ExitIssuer
from traderia.control.exit_store_pg import PgExitDutyStore
from traderia.control.exits import ReadCommand
from traderia.control.keys import HmacKeyRing
from traderia.control.kill_switch import KillSwitch
from traderia.control.kill_switch_copy_pg import KillSwitchCopy
from traderia.control.registry import mandate_registry
from traderia.core.contracts import TradingMode
from traderia.core.contracts.enums import ClockCheck
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.reconcile import OutstandingBook
from traderia.storage.audit import AuditLog
from traderia.storage.db.budget import ConnectorLease
from traderia.storage.db.command_journal import PgCommandJournal, PgCommandStates, load_command_journal_settings
from traderia.storage.db.lost_closes import STREAM, PgLostCloses
from traderia.storage.db.position_numbers import PgRecordedNumbers
from traderia.storage.db.records import ContractStore
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.signed_entries import PgSignedEntries
from traderia.storage.db.simulation import cap_idle_transactions, connect_with_limits
from traderia.storage.db.simulation_records import SimulationRecords
from traderia.storage.db.streams import SERVICE_RETRIES, PgChainedStream

from .exit_sending import BookNoter
from .xm_assembly import ControlSide, ExecutionSide

LimitedEngine = NewType("LimitedEngine", Engine)
"""Une connexion qui porte les limites de durée du service. Seule ``service_connection`` doit en rendre une : donner une
connexion ordinaire à l'une des deux fonctions ci-dessous est alors une erreur de type. La preuve est dans l'essai."""


def service_connection(settings: DatabaseSettings, role: str) -> LimitedEngine:
    """Sans limite de durée, une ligne occupée, ou la transaction d'un programme figé, retiendrait la boucle, donc
    toutes les fermetures."""
    return LimitedEngine(cap_idle_transactions(connect_with_limits(settings, role), role))


def control_side(
    engine: LimitedEngine,
    *,
    account: SimulatedAccountConfig,
    magic: int,
    keyring: HmacKeyRing,
    kill_switch: KillSwitch,
    stop_accounts: tuple[str, ...],
    clock: Clock,
) -> ControlSide:
    """``engine`` : sous ``tia_control``. ``stop_accounts`` : **tous** les comptes de l'arrêt d'urgence de ce poste. La
    base ne garde qu'un état pour eux tous : un service qui ne regarderait que le sien écrirait « aucun arrêt »
    par-dessus l'arrêt d'un autre."""
    ref = account.account_ref
    if ref not in stop_accounts:
        raise ValueError("ce compte manque parmi ceux de l'arrêt d'urgence")
    audit = AuditLog(PgChainedStream(engine, "audit_events", STREAM, retries=SERVICE_RETRIES), clock, actor="control")
    binding = AccountBinding(
        account_ref=ref,
        mode=TradingMode.DEMO,
        expected_login=account.login,
        expected_server=account.server,
        magic=magic,
    )
    signed = PgSignedEntries(engine)

    def issuer(book: BookNoter, read: ReadCommand) -> ExitIssuer:
        return ExitIssuer(
            engine, audit=audit, book=book, read=read, keyring=keyring, binding=binding, settings=CommandSettings()
        )

    return ControlSide(
        exits=PgExitDutyStore(engine),
        mandates=mandate_registry(
            PgChainedStream(engine, "document_registry", "control.mandates"), environment=EnvironmentKind.SIMULATION
        ),
        signed=signed,
        origins=signed,
        states=PgCommandStates(engine),
        command=SimulationRecords(engine).command,
        issuer=issuer,
        outstanding=OutstandingBook(audit),
        stop_copy=KillSwitchCopy(engine, kill_switch, stop_accounts),
        damaged_closes=ContractStore(engine).damaged_closes,
        lost_closes=PgLostCloses(engine),
    )


def exit_journal(engine: LimitedEngine) -> ExitDutyStore:
    """Pour lire les fermetures dues avant que le service démarre. ``engine`` : sous ``tia_control``."""
    return PgExitDutyStore(engine)


@dataclass(frozen=True, slots=True, kw_only=True)
class LeasedSide:
    """Les ports de ``tia_exec``, et le geste qui rend leur bail : la boucle le prend et le prolonge, seul le démarrage
    le rend."""

    side: ExecutionSide
    release: Callable[[], object]


def execution_side(engine: LimitedEngine, *, account_ref: str, terminal_ref: str, clock: Clock) -> LeasedSide:
    """``engine`` : sous ``tia_exec``. Le bail n'est pas encore pris : le journal refuse toute écriture jusque-là."""
    lease = ConnectorLease(engine, terminal_ref=terminal_ref, account_ref=account_ref, process_id=uuid7())
    side = ExecutionSide(
        lease=lease,
        journal=PgCommandJournal(
            lease, clock=clock, settings=load_command_journal_settings(), clock_check=ClockCheck.UNQUALIFIED
        ),
        recorded=PgRecordedNumbers(engine),
        snapshots=ContractStore(engine),
    )
    return LeasedSide(side=side, release=lease.release)


__all__ = ["LeasedSide", "LimitedEngine", "control_side", "execution_side", "exit_journal", "service_connection"]
