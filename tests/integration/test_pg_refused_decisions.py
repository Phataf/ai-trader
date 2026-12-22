"""Décisions d'une intention refusée à l'assemblage, sur PostgreSQL et sous les droits réels de ``tia_control``.

- Un refus enregistré ne crée ni commande, ni signature, ni message pour la passerelle ; un échec d'écriture non plus.
- Les deux décisions s'écrivent ensemble ; les mêmes, revues, n'ajoutent aucune ligne et restent refusées.
- Rien ne s'écrit sous une intention absente, modifiée ou déjà commandée.
- Aucun lecteur des deux tables ne compte une décision sans commande : ni les propriétaires des commandes du registre,
  ni l'historique des intentions, ni l'anti-rejeu.

Les assistants viennent de ``tests/integration/test_pg_issuance.py`` et du fichier d'essais en mémoire."""

from __future__ import annotations

import pytest
from sqlalchemy import Engine, text
from structlog.testing import capture_logs

from tests.factories import NOW, intent
from tests.integration.test_pg_issuance import approvals, audit_log, issuance_rows, issuer, recorded_intent, refusals
from tests.pg_support import PgTestDatabase
from tests.unit.test_control_commands import BINDING, SETTINGS
from tests.unit.test_control_refused_decisions import AT, CAUSES, NOT_STORED, NoSigning, refusal
from traderia.control.issuance import CommandIssuer
from traderia.core.contracts import ComplianceDecision, RiskDecision
from traderia.storage.db.records import ContractStore
from traderia.storage.db.register import PgRegisterStore

pytestmark = pytest.mark.integration

ASSEMBLY = ("order_command.refused", "assembly")


def sent_rows(pg_db: PgTestDatabase) -> dict[str, int]:
    """Tout ce qu'une commande laisserait : la commande, son envoi à la passerelle, son journal."""
    counted = {
        "commands": "SELECT count(*) FROM tia.commands",
        "order_commands": "SELECT count(*) FROM tia.order_commands",
        "management_commands": "SELECT count(*) FROM tia.management_commands",
        "gateway queue": "SELECT count(*) FROM tia.queue_messages WHERE queue = 'exec.commands'",
        "all queues": "SELECT count(*) FROM tia.queue_messages",
        "command journal": "SELECT count(*) FROM tia.command_transitions",
    }
    with pg_db.engine.connect() as connection:
        return {name: connection.execute(text(sql)).scalar_one() for name, sql in counted.items()}


def unsigning(pg_db: PgTestDatabase, engine: Engine, ring: NoSigning) -> CommandIssuer:
    return CommandIssuer(engine, audit=audit_log(pg_db), keyring=ring, binding=BINDING, settings=SETTINGS)


@pytest.mark.parametrize("cause", CAUSES)
def test_a_stored_refusal_creates_no_command_no_signature_and_no_message(cause: str, pg_db: PgTestDatabase) -> None:
    refused = refusal(cause, recorded_intent(pg_db))
    ring, before = NoSigning(), sent_rows(pg_db)
    refused.sent_to(unsigning(pg_db, pg_db.as_role("tia_control"), ring))
    control = ContractStore(pg_db.as_role("tia_control"))
    assert control.get(RiskDecision, decision_id=refused.risk.decision_id) == refused.risk
    assert control.get(ComplianceDecision, decision_id=refused.compliance.decision_id) == refused.compliance
    assert ring.calls == 0
    assert sent_rows(pg_db) == before


@pytest.mark.parametrize("cause", CAUSES)
def test_a_role_that_may_not_write_them_leaves_the_refusal_standing(cause: str, pg_db: PgTestDatabase) -> None:
    refused = refusal(cause, recorded_intent(pg_db))
    ring, before, rows = NoSigning(), sent_rows(pg_db), issuance_rows(pg_db)
    without_right = unsigning(pg_db, pg_db.as_role("tia_strategy"), ring)
    with capture_logs() as logs:
        first = refused.sent_to(without_right)
        second = refused.sent_to(without_right)
    assert str(second) == str(first)
    assert [log["error_type"] for log in logs if log["event"] == NOT_STORED] == ["ProgrammingError"] * 2
    assert ring.calls == 0
    assert (sent_rows(pg_db), issuance_rows(pg_db)) == (before, rows)
    assert refusals(pg_db, refused.intent) == [ASSEMBLY] * 2


def test_refused_decisions_are_stored_together_and_once(pg_db: PgTestDatabase) -> None:
    refused = refusal(the_intent=recorded_intent(pg_db))
    commands, orders, risks, compliances = issuance_rows(pg_db)
    with capture_logs() as logs:
        refused.sent_to(issuer(pg_db))
        refused.sent_to(issuer(pg_db))  # les mêmes, revues
    assert NOT_STORED not in [log["event"] for log in logs]
    assert issuance_rows(pg_db) == (commands, orders, risks + 1, compliances + 1)
    assert refusals(pg_db, refused.intent) == [ASSEMBLY] * 2


def test_no_reader_counts_a_refused_decision(pg_db: PgTestDatabase) -> None:
    refused = refusal(the_intent=recorded_intent(pg_db))
    the_intent, control = refused.intent, pg_db.as_role("tia_control")
    owners = PgRegisterStore(control).command_owners(the_intent.account_ref)
    refused.sent_to(issuer(pg_db))
    assert PgRegisterStore(control).command_owners(the_intent.account_ref) == owners
    history = ContractStore(control).intent_history(the_intent.account_ref, since=NOW, now=NOW)
    assert the_intent in history.intents
    assert the_intent.intent_id not in history.commanded
    r, c = approvals(the_intent)
    command = issuer(pg_db).issue(intent=the_intent, risk=r, compliance=c, now=AT)  # jamais consommée par un refus
    assert PgRegisterStore(control).command_owners(the_intent.account_ref) == {
        **owners,
        command.command_id: r.mandate_id,
    }


def test_nothing_is_stored_under_an_absent_modified_or_commanded_intent(pg_db: PgTestDatabase) -> None:
    absent = intent()
    modified = recorded_intent(pg_db).model_copy(update={"rationale": "justification réécrite après coup"})
    commanded = recorded_intent(pg_db)
    r, c = approvals(commanded)
    issuer(pg_db).issue(intent=commanded, risk=r, compliance=c, now=AT)
    before = issuance_rows(pg_db)
    with capture_logs() as logs:
        for the_intent in (absent, modified, commanded):
            refusal(the_intent=the_intent).sent_to(issuer(pg_db))
    assert issuance_rows(pg_db) == before
    assert NOT_STORED not in [log["event"] for log in logs]  # écarté exprès : ce n'est pas un échec d'écriture
    assert refusals(pg_db, absent) == [ASSEMBLY]
