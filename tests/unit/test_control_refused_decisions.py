"""Décisions d'une intention refusée à l'assemblage : enregistrées ensemble, sans commande, au mieux comme l'audit.

Deux règles d'abord : enregistrer un refus ne crée jamais de commande ni de signature, et un échec d'écriture ne
transforme jamais un refus en acceptation.

La base est un magasin en mémoire qui défait une transaction en échec. Il ne prouve aucune requête : la partie
PostgreSQL, sous les droits réels de ``tia_control``, est dans ``tests/integration/test_pg_refused_decisions.py``."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, NamedTuple, NoReturn, cast
from uuid import UUID

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.factories import HMAC_KEY_ID, NOW, intent
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import BINDING, RING, SETTINGS, _rejected_risk, compliance
from traderia.control import issuance
from traderia.control.commands import CommandRefusedError
from traderia.control.issuance import CommandIssuer, CommandReplayError
from traderia.control.keys import HmacKeyRing
from traderia.core.contracts import ComplianceDecision, ComplianceStatus, OrderCommand, RiskDecision, TradeIntent
from traderia.core.ports import FixedClock
from traderia.storage.audit import AuditLog
from traderia.storage.db.records import RecordConflictError

AT = NOW + timedelta(seconds=1)
NOT_STORED = "order_command_refused_decisions_not_stored"
KEYS: dict[type[Any], str] = {TradeIntent: "intent_id", RiskDecision: "decision_id", ComplianceDecision: "decision_id"}
CAUSES = {"risk": "Risk Engine", "compliance": "Compliance Engine", "expiry": "échue"}
# Chaque endroit où l'enregistrement d'un refus touche la base, dans l'ordre.
PLACES = {
    "intent-read": TradeIntent,
    "open": "open",
    "command-read": OrderCommand,
    "risk-write": RiskDecision,
    "compliance-write": ComplianceDecision,
    "commit": "commit",
}


class MemoryStore:
    """Magasin et moteur à la fois : clé d'idempotence, conflit de contenu, transaction tout ou rien."""

    def __init__(self, *recorded: TradeIntent) -> None:
        self.rows: dict[tuple[type[Any], UUID], Any] = {(TradeIntent, i.intent_id): i for i in recorded}
        self.breaks_on: object = None
        self.failures = 0

    def get(self, kind: type[Any], **key: UUID) -> Any:
        self._reachable(kind)
        return self.rows.get((kind, key[KEYS[kind]]))

    def command_using(self, *, intent_id: UUID, connection: object, **_: UUID) -> UUID | None:
        del connection
        self._reachable(OrderCommand)
        return next((c.command_id for c in self.of(OrderCommand) if c.intent_id == intent_id), None)

    def put(self, item: Any, *, connection: object) -> None:
        del connection
        self._reachable(type(item))
        key = (type(item), item.command_id if isinstance(item, OrderCommand) else item.decision_id)
        if self.rows.setdefault(key, item) != item:
            raise RecordConflictError("clé déjà enregistrée avec un autre contenu")

    @contextmanager
    def begin(self) -> Iterator[object]:
        self._reachable("open")
        before = dict(self.rows)
        try:
            yield object()
            self._reachable("commit")
        except BaseException:
            self.rows = before
            raise

    def of(self, kind: type[Any]) -> list[Any]:
        return [row for (stored, _), row in self.rows.items() if stored is kind]

    def decisions(self) -> list[Any]:
        return [*self.of(RiskDecision), *self.of(ComplianceDecision)]

    def _reachable(self, place: object) -> None:
        if self.breaks_on is not None and place == self.breaks_on:
            self.failures += 1
            raise OperationalError("requête", {}, Exception("texte venu de la base"))


class NoSigning(HmacKeyRing):
    """Trousseau témoin : compte chaque signature demandée, et la refuse."""

    def __init__(self) -> None:
        super().__init__(HMAC_KEY_ID, {HMAC_KEY_ID: secrets.token_bytes(32)})
        self.calls = 0

    def sign(self, model: Any) -> NoReturn:
        self.calls += 1
        raise AssertionError("un refus ne signe rien")


class BrokenAudit:
    def record(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise OSError("journal d'audit indisponible")


class Refusal(NamedTuple):
    intent: TradeIntent
    risk: RiskDecision
    compliance: ComplianceDecision
    now: datetime
    match: str

    def sent_to(self, issuer: CommandIssuer) -> CommandRefusedError:
        """L'émission lève le refus attendu, exactement : ni commande rendue, ni autre erreur."""
        with pytest.raises(CommandRefusedError, match=self.match) as refused:
            issuer.issue(intent=self.intent, risk=self.risk, compliance=self.compliance, now=self.now)
        assert type(refused.value) is CommandRefusedError
        return refused.value


def refusal(cause: str = "risk", the_intent: TradeIntent | None = None) -> Refusal:
    wanted = the_intent or intent()
    key = wanted.intent_id
    rejected = {"rule_id": "compliance.rate", "passed": False}
    return Refusal(
        intent=wanted,
        risk=_rejected_risk(key) if cause == "risk" else risk(key),
        compliance=compliance(key, status=ComplianceStatus.REJECTED, checks=(rejected,))
        if cause == "compliance"
        else compliance(key),
        now=wanted.expires_at if cause == "expiry" else AT,
        match=CAUSES[cause],
    )


@pytest.fixture
def audit(tmp_path: Path) -> AuditLog:
    return AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")


@pytest.fixture
def make(monkeypatch: pytest.MonkeyPatch, audit: AuditLog) -> Any:
    def build(store: MemoryStore, *, ring: HmacKeyRing = RING, broken_audit: bool = False) -> CommandIssuer:
        monkeypatch.setattr(issuance, "ContractStore", lambda engine: store)
        log = cast(AuditLog, BrokenAudit()) if broken_audit else audit
        return CommandIssuer(cast(Engine, store), audit=log, keyring=ring, binding=BINDING, settings=SETTINGS)

    return build


def reasons(audit: AuditLog) -> list[tuple[str, Any]]:
    return [(event.action, event.payload.get("reason")) for event in audit.events()]


# --- jamais de commande ni de signature, jamais une acceptation -------------------------------------------------------


@pytest.mark.parametrize("broken_audit", [False, True], ids=["audit-written", "audit-failing"])
@pytest.mark.parametrize("place", [None, *PLACES])
@pytest.mark.parametrize("cause", CAUSES)
def test_a_refusal_never_creates_a_command_nor_a_signature(
    cause: str, place: str | None, broken_audit: bool, make: Any
) -> None:
    refused = refusal(cause)
    store, ring = MemoryStore(refused.intent), NoSigning()
    store.breaks_on = None if place is None else PLACES[place]
    refused.sent_to(make(store, ring=ring, broken_audit=broken_audit))
    assert ring.calls == 0
    assert store.of(OrderCommand) == []
    assert store.failures == (0 if place is None else 1)  # la panne voulue a bien eu lieu, une fois
    assert store.decisions() == ([refused.risk, refused.compliance] if place is None else [])  # les deux, ou aucune


@pytest.mark.parametrize("repaired", [False, True], ids=["still-broken", "repaired"])
@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("cause", CAUSES)
def test_the_same_refused_decisions_stay_refused_after_a_failed_write(
    cause: str, place: str, repaired: bool, make: Any
) -> None:
    refused = refusal(cause)
    store, ring = MemoryStore(refused.intent), NoSigning()
    store.breaks_on = PLACES[place]
    issuer = make(store, ring=ring)
    first = refused.sent_to(issuer)
    if repaired:
        store.breaks_on = None
    second = refused.sent_to(issuer)
    assert str(second) == str(first)
    assert ring.calls == 0
    assert store.of(OrderCommand) == []
    assert store.decisions() == ([refused.risk, refused.compliance] if repaired else [])


def test_the_signing_witness_does_see_a_signature(make: Any) -> None:
    """Sans quoi les deux essais précédents ne prouveraient rien : une intention acceptée demande une signature."""
    wanted = intent()
    ring = NoSigning()
    with pytest.raises(AssertionError, match="ne signe rien"):
        make(MemoryStore(wanted), ring=ring).issue(
            intent=wanted, risk=risk(wanted.intent_id), compliance=compliance(wanted.intent_id), now=AT
        )
    assert ring.calls == 1


# --- ce qui s'enregistre ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("cause", CAUSES)
def test_the_two_decisions_of_a_refused_intent_are_stored_without_a_command(
    cause: str, make: Any, audit: AuditLog
) -> None:
    refused = refusal(cause)
    store = MemoryStore(refused.intent)
    refused.sent_to(make(store))
    assert store.decisions() == [refused.risk, refused.compliance]
    assert store.of(OrderCommand) == []
    assert reasons(audit) == [("order_command.refused", "assembly")]


def test_the_same_refused_decisions_seen_twice_are_stored_once(make: Any, audit: AuditLog) -> None:
    refused = refusal()
    store = MemoryStore(refused.intent)
    issuer = make(store)
    with capture_logs() as logs:
        refused.sent_to(issuer)
        refused.sent_to(issuer)
    assert store.decisions() == [refused.risk, refused.compliance]
    assert reasons(audit) == [("order_command.refused", "assembly")] * 2
    assert NOT_STORED not in [log["event"] for log in logs]


@pytest.mark.parametrize("place", PLACES)
def test_a_storing_failure_is_logged_without_the_text_of_the_base(place: str, make: Any, audit: AuditLog) -> None:
    refused = refusal()
    store = MemoryStore(refused.intent)
    store.breaks_on = PLACES[place]
    with capture_logs() as logs:
        refused.sent_to(make(store))
    assert reasons(audit) == [("order_command.refused", "assembly")]
    [told] = [log for log in logs if log["event"] == NOT_STORED]
    assert (told["log_level"], told["error_type"]) == ("error", "OperationalError")
    assert (told["intent_id"], told["account_ref"]) == (str(refused.intent.intent_id), refused.intent.account_ref)
    assert "texte venu de la base" not in str(logs)


def test_a_refused_decision_reusing_a_known_identifier_keeps_the_first_content(make: Any) -> None:
    refused = refusal()
    store = MemoryStore(refused.intent)
    store.rows[(RiskDecision, refused.risk.decision_id)] = refused.risk
    forged = refused.risk.model_copy(update={"mandate_version": refused.risk.mandate_version + 1})
    with capture_logs() as logs:
        refused._replace(risk=forged).sent_to(make(store))
    assert store.decisions() == [refused.risk]
    assert [log["error_type"] for log in logs if log["event"] == NOT_STORED] == ["RecordConflictError"]


# --- ce qui ne s'enregistre pas ---------------------------------------------------------------------------------------


def test_no_decision_is_stored_under_an_intent_absent_or_modified(make: Any) -> None:
    refused = refusal()
    altered = refused.intent.model_copy(update={"rationale": "justification réécrite après coup"})
    for store in (MemoryStore(), MemoryStore(altered)):
        refused.sent_to(make(store))
        assert store.decisions() == []


def test_a_decision_on_another_intent_is_never_stored(make: Any) -> None:
    the_intent, other = intent(), intent()
    store = MemoryStore(the_intent, other)
    pairs = [
        (risk(other.intent_id), compliance(the_intent.intent_id)),
        (risk(the_intent.intent_id), compliance(other.intent_id)),
    ]
    for r, c in pairs:
        Refusal(the_intent, r, c, AT, "autre intention").sent_to(make(store))
    assert store.decisions() == []


def test_the_issuer_of_an_account_stores_nothing_for_another_account(make: Any) -> None:
    refused = refusal(the_intent=intent(account_ref="sim-other"))
    store = MemoryStore(refused.intent)
    refused._replace(match="compte").sent_to(make(store))
    assert store.decisions() == []


# --- une décision sans commande ne consomme rien ----------------------------------------------------------------------


def test_a_stored_refusal_does_not_consume_the_intent(make: Any) -> None:
    refused = refusal()
    issuer = make(MemoryStore(refused.intent))
    refused.sent_to(issuer)
    r, c = risk(refused.intent.intent_id), compliance(refused.intent.intent_id)
    command = issuer.issue(intent=refused.intent, risk=r, compliance=c, now=AT)
    assert (command.risk_decision_id, command.compliance_decision_id) == (r.decision_id, c.decision_id)


def test_a_refusal_after_the_command_of_the_same_intent_adds_nothing(make: Any, audit: AuditLog) -> None:
    refused = refusal()
    store = MemoryStore(refused.intent)
    issuer = make(store)
    r, c = risk(refused.intent.intent_id), compliance(refused.intent.intent_id)
    issuer.issue(intent=refused.intent, risk=r, compliance=c, now=AT)
    refused.sent_to(issuer)
    assert store.decisions() == [r, c]  # celles de la commande, seules
    assert reasons(audit) == [("order_command.issued", None), ("order_command.refused", "assembly")]


def test_a_replay_still_stores_nothing(make: Any, audit: AuditLog) -> None:
    the_intent = intent()
    store = MemoryStore(the_intent)
    issuer = make(store)
    r, c = risk(the_intent.intent_id), compliance(the_intent.intent_id)
    issuer.issue(intent=the_intent, risk=r, compliance=c, now=AT)
    with pytest.raises(CommandReplayError):
        issuer.issue(
            intent=the_intent, risk=risk(the_intent.intent_id), compliance=compliance(the_intent.intent_id), now=AT
        )
    assert store.decisions() == [r, c]
    assert reasons(audit)[-1] == ("order_command.refused", "replay")
