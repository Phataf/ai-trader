"""Flux chaînés PostgreSQL : falsification, concurrence, rejeu (jalon 1.2 ; ADR 0023, 0030, 0033).

Les falsifications se font avec le rôle d'administration, déclencheurs désactivés : c'est l'attaquant le plus fort du
poste. La chaîne locale détecte la modification et la suppression ; seule la copie extérieure (point de contrôle signé)
détecte la réécriture cohérente ou la restauration d'un état antérieur (voir les tests de sauvegarde).
"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from functools import partial

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import text

from tests.factories import mandate
from tests.pg_support import PgTestDatabase
from traderia.control.global_budget import GlobalBudgetTracker, LossConsumptionDecreaseError
from traderia.control.registry import RegistryRefusedError, global_budget_registry, mandate_registry
from traderia.core.contracts import MandateLossConsumption
from traderia.core.ports import FixedClock
from traderia.core.signing import seal
from traderia.storage.audit import AuditLog, verify_audit
from traderia.storage.chained_log import ChainIntegrityError, Record
from traderia.storage.db.streams import PgChainedStream

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key()}


def stream(db: PgTestDatabase, table: str, role: str = "tia_control") -> PgChainedStream:
    return PgChainedStream(db.as_role(role), table, "t" + uuid.uuid4().hex[:12])


@contextmanager
def triggers_off(db: PgTestDatabase, table: str) -> Iterator[None]:
    with db.engine.begin() as connection:
        connection.execute(text(f"ALTER TABLE tia.{table} DISABLE TRIGGER USER"))
    try:
        yield
    finally:
        with db.engine.begin() as connection:
            connection.execute(text(f"ALTER TABLE tia.{table} ENABLE TRIGGER USER"))


def fill(s: PgChainedStream, n: int) -> None:
    for i in range(n):
        s.append(partial(_numbered, i=i))


def _numbered(records: Sequence[Record], *, i: int) -> dict[str, int]:
    return {"i": i, "n": len(records)}


def test_body_is_stored_exactly_and_reread_identically(pg_db: PgTestDatabase) -> None:
    s = stream(pg_db, "document_registry")
    record = s.append(lambda _: {"amount": "12.30", "text": "élève", "nested": {"b": 1, "a": [1, 2]}})
    with pg_db.engine.connect() as connection:
        stored = connection.execute(
            text("SELECT body_json FROM tia.document_registry WHERE stream = :s"), {"s": s.stream}
        ).scalar_one()
    assert json.loads(stored) == record.body and "élève" in stored
    assert s.read() == [record]


@pytest.mark.parametrize("tamper", ["modify", "delete_middle", "delete_last_and_relink", "reorder"])
def test_tampering_by_the_administrator_is_detected(pg_db: PgTestDatabase, tamper: str) -> None:
    s = stream(pg_db, "loss_budget_journal")
    fill(s, 4)
    checkpoint = s.checkpoint()
    where = {"s": s.stream}
    with triggers_off(pg_db, "loss_budget_journal"), pg_db.engine.begin() as connection:
        if tamper == "modify":
            connection.execute(
                text("UPDATE tia.loss_budget_journal SET body_json = :b WHERE stream = :s AND seq = 1"),
                {**where, "b": json.dumps({"i": 9, "n": 1})},
            )
        elif tamper == "delete_middle":
            connection.execute(text("DELETE FROM tia.loss_budget_journal WHERE stream = :s AND seq = 2"), where)
        elif tamper == "delete_last_and_relink":
            connection.execute(text("DELETE FROM tia.loss_budget_journal WHERE stream = :s AND seq = 3"), where)
        else:
            for old, new in ((1, 100), (2, 1), (100, 2)):
                connection.execute(
                    text("UPDATE tia.loss_budget_journal SET seq = :new WHERE stream = :s AND seq = :old"),
                    {**where, "old": old, "new": new},
                )
    if tamper == "delete_last_and_relink":  # chaîne locale cohérente : seule la copie extérieure le voit
        assert len(s.read()) == 3
        with pytest.raises(ChainIntegrityError, match="point de contrôle"):
            s.read(checkpoint)
    else:
        with pytest.raises(ChainIntegrityError):
            s.read()
        with pytest.raises(ChainIntegrityError):
            s.append(lambda records: {"after": len(list(records))})


def _seen(records: Sequence[Record], *, k: int, i: int) -> dict[str, int]:
    return {"worker": k, "i": i, "seen": len(records)}


def test_concurrent_appends_from_many_sessions_never_fork(pg_db: PgTestDatabase) -> None:
    s = stream(pg_db, "audit_events")
    errors: list[BaseException] = []

    def worker(k: int) -> None:
        try:
            for i in range(10):
                s.append(partial(_seen, k=k, i=i))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(k,)) for k in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert errors == []
    records = s.read()
    assert [record.seq for record in records] == list(range(60))
    assert all(record.body["seen"] == record.seq for record in records)  # chaque ajout a vu la tête exacte


def test_a_failing_builder_writes_nothing(pg_db: PgTestDatabase) -> None:
    s = stream(pg_db, "document_registry")
    fill(s, 1)

    def boom(_: object) -> dict[str, int]:
        raise RuntimeError("refus")

    with pytest.raises(RuntimeError):
        s.append(boom)
    assert len(s.read()) == 1


def test_concurrent_sessions_register_a_replayed_envelope_only_once(pg_db: PgTestDatabase) -> None:
    s = stream(pg_db, "document_registry")
    envelope = seal(mandate(version=1), OWNER, "owner-2026", NOW - timedelta(hours=1))
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        try:
            mandate_registry(s).register(envelope, KEYS, now=NOW)
            result = "ACCEPTED"
        except RegistryRefusedError:
            result = "REFUSED"
        with lock:
            outcomes.append(result)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    assert sorted(outcomes) == ["ACCEPTED"] + ["REFUSED"] * 5
    assert len(mandate_registry(s).entries()) == 1


def test_concurrent_loss_records_never_decrease_a_mandate_loss(pg_db: PgTestDatabase) -> None:
    budgets = stream(pg_db, "document_registry")
    consumption = stream(pg_db, "loss_budget_journal")
    tracker = GlobalBudgetTracker(consumption, global_budget_registry(budgets))
    refused: list[str] = []

    def worker(amount: int) -> None:
        loss = MandateLossConsumption.model_validate(
            {"mandate_id": "m-a", "account_ref": "xm-real-a", "loss_budget_consumed": str(amount), "active": True}
        )
        try:
            tracker.record("owner-real", loss, now=NOW + timedelta(seconds=amount))
        except LossConsumptionDecreaseError:
            refused.append(str(amount))

    threads = [threading.Thread(target=worker, args=(amount,)) for amount in (10, 20, 30, 40, 50)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=120)
    from decimal import Decimal  # noqa: PLC0415

    bodies = [record.body for record in consumption.read() if record.body.get("kind") == "consumption"]
    numbers = [Decimal(str(body["consumption"]["loss_budget_consumed"])) for body in bodies]
    assert len(numbers) + len(refused) == 5 and numbers
    assert numbers == sorted(numbers)  # jamais de baisse dans l'ordre de la chaîne, quel que soit l'ordre d'arrivée
    assert numbers[-1] == Decimal(50)


def test_audit_on_postgres_keeps_secrets_out_and_verifies(pg_db: PgTestDatabase) -> None:
    from traderia.core.ports import SecretValue  # noqa: PLC0415
    from traderia.observability.logging import SecretScrubber  # noqa: PLC0415

    secret = "fake-secret-" + "z9" * 12  # valeur factice injectée (AC1-03)
    scrubber = SecretScrubber()
    scrubber.register(SecretValue(secret))
    s = stream(pg_db, "audit_events", role="tia_exec")
    log = AuditLog(s, FixedClock(NOW), actor="exec", scrubber=scrubber)
    log.record("SECURITY", "vault.secret_set", payload={"token": secret, "note": f"value={secret}"})
    with pg_db.engine.connect() as connection:
        dump = connection.execute(
            text("SELECT string_agg(body_json, '') FROM tia.audit_events WHERE stream = :s"), {"s": s.stream}
        ).scalar_one()
    assert secret not in dump
    assert verify_audit(s).events == 1
