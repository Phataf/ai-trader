"""Préparations communes des tests PostgreSQL du journal des commandes : commandes signées, bail, lignes abîmées.

Les lignes abîmées le sont par l'administrateur, déclencheurs contournés (``session_replication_role``), comme le
ferait une falsification. Données fictives, bases jetables.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text

from tests.command_journal_support import SETTINGS
from tests.factories import NOW, command, intent, management
from tests.integration.pg_entry_outcomes_support import proven
from tests.integration.test_pg_records import decisions
from tests.pg_support import PgTestDatabase
from traderia.core.contracts import ManagementCommand, OrderCommand
from traderia.core.contracts.enums import ClockCheck, CommandStatus, ManagementAction, ManagementReason
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import FixedClock
from traderia.storage.db.budget import ConnectorLease
from traderia.storage.db.command_journal import CommandMoveRefusedError, MoveRefusal, PgCommandJournal
from traderia.storage.db.records import ContractStore

Command = OrderCommand | ManagementCommand
Maker = Callable[[PgTestDatabase, str], Command]

AT = NOW + timedelta(seconds=1)
EXPIRY = NOW + timedelta(seconds=30)
STALE = 31  # secondes sans battement : le bail peut être repris (migration 0007)


class Journal(PgCommandJournal):
    """Le journal tel quel, avec l'écriture d'une suite d'états pour les préparations."""

    def through(self, the_command: Command, *states: CommandStatus) -> None:
        before = self.status(the_command.command_id)
        assert before is not None
        for after in states:
            self.move(the_command.command_id, before, after, "préparation")
            before = after


def lease(db: PgTestDatabase, account: str) -> ConnectorLease:
    held = ConnectorLease(db.as_role("tia_exec"), f"term-{account}", account, uuid.uuid4())
    held.acquire()
    return held


def journal(db: PgTestDatabase, account: str, *, now: datetime = AT, held: ConnectorLease | None = None) -> Journal:
    """Journal d'un connecteur ; sans ``held``, un connecteur neuf qui prend le bail du compte."""
    return Journal(
        held or lease(db, account), clock=FixedClock(now), settings=SETTINGS, clock_check=ClockCheck.UNQUALIFIED
    )


def ordered(db: PgTestDatabase, account: str, **over: Any) -> OrderCommand:
    """Ordre d'entrée signé, avec son intention, ses décisions et sa preuve d'audit : sans elle, il ne part pas."""
    the_intent = intent(account_ref=account)
    ContractStore(db.as_role("tia_strategy")).put(the_intent)
    risk, compliance = decisions(the_intent.intent_id)
    cid = uuid7()
    base: dict[str, Any] = {
        "command_id": cid,
        "comment": order_comment(cid),
        "account_ref": account,
        "intent_id": the_intent.intent_id,
        "risk_decision_id": risk.decision_id,
        "compliance_decision_id": compliance.decision_id,
    }
    order = command(**{**base, **over})
    control = ContractStore(db.as_role("tia_control"))
    for item in (risk, compliance, order):
        control.put(item)
    proven(db, order)
    return order


def managed(db: PgTestDatabase, account: str, action: ManagementAction, **over: Any) -> ManagementCommand:
    cid = uuid7()
    base: dict[str, Any] = {
        "command_id": cid,
        "comment": order_comment(cid),
        "account_ref": account,
        "action": action,
        "reason": ManagementReason.RISK_ENGINE,
        "management_intent_id": None,
        "risk_decision_id": None,
        "compliance_decision_id": None,
    }
    if action is not ManagementAction.MOVE_STOP:
        base["new_stop_loss"] = None
    the_command = management(**{**base, **over})
    ContractStore(db.as_role("tia_control")).put(the_command)
    return the_command


def closed(db: PgTestDatabase, account: str, **over: Any) -> ManagementCommand:
    return managed(db, account, ManagementAction.CLOSE, **over)


def moved_stop(db: PgTestDatabase, account: str, **over: Any) -> ManagementCommand:
    return managed(db, account, ManagementAction.MOVE_STOP, **over)


KINDS: Sequence[Maker] = (ordered, closed, moved_stop)
EXITS: Sequence[Maker] = (closed, moved_stop)


def rows(db: PgTestDatabase, the_command: Command) -> list[Any]:
    with db.engine.connect() as connection:
        found = connection.execute(
            text("SELECT * FROM tia.command_transitions WHERE command_id = :c ORDER BY seq"),
            {"c": the_command.command_id},
        )
        return list(found.all())


def written(db: PgTestDatabase, the_command: Command) -> list[tuple[int, str]]:
    return [(row.seq, row.after_status) for row in rows(db, the_command)]


def tamper(db: PgTestDatabase, sql: str, the_command: Command) -> None:
    with db.engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(text(sql), {"c": the_command.command_id})


def age_heartbeat(db: PgTestDatabase, account: str, seconds: int = STALE) -> None:
    with db.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE tia.connector_leases SET heartbeat_at = clock_timestamp() - make_interval(secs => :s) "
                "WHERE account_ref = :a"
            ),
            {"s": seconds, "a": account},
        )


def refused_move(
    the_journal: PgCommandJournal, command_id: uuid.UUID, before: CommandStatus, after: CommandStatus
) -> MoveRefusal:
    with pytest.raises(CommandMoveRefusedError) as refused:
        the_journal.move(command_id, before, after, "essai")
    return refused.value.refusal


def refused_send(the_journal: PgCommandJournal, the_command: Command) -> MoveRefusal:
    return refused_move(the_journal, the_command.command_id, CommandStatus.PENDING, CommandStatus.SENDING)


CALL = text(
    "SELECT moved_seq, moved_recorded_at FROM tia.move_command(:transition_id, :command_id, :before, :after, :reason, "
    ":noted_at, NULL, NULL, :process_id, :generation)"
)


def parameters(held: ConnectorLease, the_command: Command, **over: Any) -> dict[str, Any]:
    """Paramètres d'un appel direct de la fonction, vers ``SENDING`` par défaut."""
    return {
        "transition_id": uuid7(),
        "command_id": the_command.command_id,
        "before": "PENDING",
        "after": "SENDING",
        "reason": "appel",
        "noted_at": AT,
        "process_id": held.process_id,
        "generation": held.token(),
        **over,
    }
