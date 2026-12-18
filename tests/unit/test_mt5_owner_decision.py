"""C11 : une décision du propriétaire sur une issue ambiguë n'est jamais enregistrée comme un fait du courtier
(arbitrages du propriétaire du 18/12 à 07:10 ; ADR 0045 pour le registre).

- La décision peut lever le blocage du registre des issues inconnues, mais l'entrée y reste, avec sa décision.
- Le journal garde l'issue courtier inconnue ; l'audit trace une décision (auteur, instant, preuve), marquée
  ``decision_only``.
- L'exposition ne disparaît pas du calcul des risques : sans preuve du courtier, aucune issue certaine n'est notée,
  ``unsettled_entries`` liste toujours la commande, et le Risk Engine refuse toute entrée (``ENTRY_UNSETTLED``). C'est
  le refus strict, plus sévère que le pire cas compté.
- Une preuve ultérieure du courtier l'emporte et se réconcilie, conforme ou contraire à la décision ; l'écart est
  consigné.
- Un déplacement de stop décidé reste retenu jusqu'à la preuve ; une fermeture passe toujours ; rien n'est renvoyé.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import pytest

from tests.dispatch_support import Answer, World, closing, entry, moving_stop
from tests.mt5_support import AuditTrail
from tests.unit.test_mt5_partial_remainder import dispatcher, unknown
from tests.unit.test_mt5_reconcile import History, deal, order, position, query
from tests.unit.test_risk_assemble import exposure, unbuildable
from tests.unit.test_risk_assemble import unsettled as unsettled_reading
from traderia.control_service.unsettled import SignedEntry, unsettled_entries
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ids import uuid7
from traderia.mt5.reconcile import (
    OutstandingBook,
    OutstandingError,
    OwnerResolution,
    ReconcileStatus,
    reconcile,
)

pytestmark = pytest.mark.unit

S = CommandStatus

PROBABLE = History(done=(order(comment=""),), deals=(deal(comment=""),))
PROOF_FILLED = History(pos=(position(),), done=(order(),), deals=(deal(),))
PROOF_NOT_EXECUTED = History()  # sans trace : jamais une preuve d'absence


def decision(command_id: UUID, status: ReconcileStatus, ticket: int | None, world: World) -> OwnerResolution:
    return OwnerResolution(
        command_id=command_id,
        status=status,
        order_ticket=ticket,
        evidence="relevé du terminal consulté par le propriétaire",
        decided_by="owner",
        decided_at=world.now(),
    )


def decided(
    status: ReconcileStatus = ReconcileStatus.FILLED, ticket: int | None = 7
) -> tuple[World, OutstandingBook, AuditTrail, UUID]:
    """Une entrée partie sans réponse, retrouvée PROBABLE, puis décidée par le propriétaire."""
    world, _, book, audit, command_id = unknown(entry)
    assert not book.record(command_id, reconcile(PROBABLE, query()))
    assert book.blocking and book.entries()[0].needs_owner
    book.resolve(decision(command_id, status, ticket, world))
    return world, book, audit, command_id


# ------------------------------------------------------------------------------------ la décision n'est pas un fait


@pytest.mark.parametrize(
    ("status", "ticket"), [(ReconcileStatus.FILLED, 7), (ReconcileStatus.NOT_EXECUTED, None)], ids=["filled", "none"]
)
def test_a_decision_lifts_the_register_but_keeps_the_entry(status: ReconcileStatus, ticket: int | None) -> None:
    _, book, _, command_id = decided(status, ticket)
    assert not book.blocking
    [kept] = book.entries()
    assert kept.command_id == command_id
    assert kept.decision is not None and kept.decision.status is status


def test_the_journal_keeps_the_broker_outcome_unknown() -> None:
    world, _, _, _ = decided()
    assert world.current is S.UNKNOWN
    assert world.sends == 1


def test_the_audit_traces_a_decision_never_a_broker_fact() -> None:
    world, _, audit, command_id = decided()
    category, action, subject, payload = audit.events[-1]
    assert (category, action, subject) == ("ORDER", "order.reconciliation.resolved_by_owner", str(command_id))
    assert payload["decision_only"] is True
    assert payload["broker_outcome"] == "UNKNOWN"
    assert payload["decided_by"] == "owner" and payload["decided_at"] == world.now().isoformat()
    assert payload["evidence"] and payload["from_status"] == "PROBABLE"
    assert "order.reconciled" not in [e[1] for e in audit.events]


def test_a_decided_entry_is_never_decided_twice() -> None:
    world, book, _, command_id = decided()
    with pytest.raises(OutstandingError, match="déjà décidée"):
        book.resolve(decision(command_id, ReconcileStatus.NOT_EXECUTED, None, world))


# --------------------------------------------------------------------- l'exposition reste dans le calcul des risques


def test_after_a_decision_the_risk_engine_still_refuses_every_entry() -> None:
    """Sans preuve du courtier, le journal n'a aucune issue certaine (``settled_at`` absent) : la commande reste listée
    sans issue, et le Risk Engine refuse avec ``ENTRY_UNSETTLED``."""
    world, book, _, command_id = decided(ReconcileStatus.NOT_EXECUTED, None)
    assert not book.blocking
    settled_at = None if world.current is S.UNKNOWN else world.now()
    listed = unsettled_entries(
        [SignedEntry(command_id=command_id, settled_at=settled_at)],
        as_of=world.now(),
        read_at=world.now(),
    )
    assert listed.command_ids == (command_id,)
    unbuildable("ENTRY_UNSETTLED", exposure=exposure(unsettled=unsettled_reading(*listed.command_ids)))


# ---------------------------------------------------------------------------------- la preuve du courtier l'emporte


def test_a_later_proof_agreeing_with_the_decision_settles_the_command() -> None:
    world, book, audit, command_id = decided(ReconcileStatus.FILLED, 7)
    found = reconcile(PROOF_FILLED, query())
    assert book.record(command_id, found)
    assert not book.entries()
    _, action, _, payload = audit.events[-1]
    assert action == "order.reconciled"
    assert payload["after_owner_decision"] == "FILLED" and payload["agrees_with_decision"] is True
    assert dispatcher(world).settle(world.command, found) is S.FILLED
    assert world.sends == 1


def test_a_later_proof_against_the_decision_wins_and_the_gap_is_recorded() -> None:
    world, book, audit, command_id = decided(ReconcileStatus.NOT_EXECUTED, None)
    found = reconcile(PROOF_FILLED, query())
    assert book.record(command_id, found)
    _, action, _, payload = audit.events[-1]
    assert action == "order.reconciled" and payload["status"] == "FILLED"
    assert payload["after_owner_decision"] == "NOT_EXECUTED" and payload["agrees_with_decision"] is False
    assert dispatcher(world).settle(world.command, found) is S.FILLED
    assert world.sends == 1


def test_a_reading_without_proof_keeps_the_decision_and_the_unknown_outcome() -> None:
    world, book, audit, command_id = decided()
    assert not book.record(command_id, reconcile(PROOF_NOT_EXECUTED, query()))
    [kept] = book.entries()
    assert kept.decision is not None and not book.blocking
    assert audit.events[-1][1] == "order.reconciliation.open"
    assert world.current is S.UNKNOWN


def test_a_reconciliation_without_a_decision_is_unchanged() -> None:
    _, _, book, audit, command_id = unknown(entry)
    assert book.record(command_id, reconcile(PROOF_FILLED, query()))
    payload = audit.events[-1][3]
    assert "after_owner_decision" not in payload and "agrees_with_decision" not in payload


# ------------------------------------------------------------------------------------------ stops, sorties, reprise


def test_a_decided_stop_move_is_still_held_and_an_exit_still_passes() -> None:
    mover = World(moving_stop(), Answer.LOST_EXECUTED)
    assert dispatcher(mover).dispatch(mover.command) is S.UNKNOWN
    assert isinstance(mover.command, ManagementCommand) and mover.command.position_ticket is not None
    ticket = mover.command.position_ticket
    book = OutstandingBook(AuditTrail())
    stop_query = query(comment=mover.command.comment)
    book.open(mover.command.command_id, stop_query, opened_at=mover.now(), stop_move_of=ticket)
    assert not book.record(mover.command.command_id, reconcile(History(), stop_query))
    book.resolve(decision(mover.command.command_id, ReconcileStatus.NOT_EXECUTED, None, mover))
    assert not book.blocking
    assert book.stop_move_unknown(ticket)  # une demande tardive pourrait encore élargir le stop
    second = World(moving_stop())
    assert dispatcher(second, book).dispatch(second.command) is S.CANCELLED
    exit_ = World(closing())
    assert dispatcher(exit_, book).dispatch(exit_.command) is S.FILLED


def test_after_a_restart_a_decided_entry_blocks_again() -> None:
    """La décision vit en mémoire et dans l'audit, pas au journal : après un redémarrage, le registre rouvert depuis le
    journal bloque de nouveau, jusqu'à une nouvelle décision ou une preuve. Fermé par défaut."""
    world, _, _, command_id = decided()
    rebuilt = OutstandingBook(AuditTrail())
    rebuilt.reopen(command_id, query(), opened_at=world.now() - timedelta(seconds=1), stop_move_of=None)
    assert rebuilt.blocking and rebuilt.entries()[0].decision is None


def test_a_decision_is_still_refused_before_any_reading() -> None:
    world, _, book, _, command_id = unknown(entry)
    with pytest.raises(OutstandingError, match="réconcilier avant"):
        book.resolve(decision(command_id, ReconcileStatus.NOT_EXECUTED, None, world))
    assert book.blocking and book.entries()[0].decision is None


def test_an_unknown_command_cannot_be_decided() -> None:
    world = World(entry())
    with pytest.raises(OutstandingError, match="absente"):
        OutstandingBook(AuditTrail()).resolve(decision(uuid7(), ReconcileStatus.NOT_EXECUTED, None, world))
