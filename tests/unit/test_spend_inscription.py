"""Commande d'inscription au registre des dépenses d'IA (ADR 0041 révisée, n°7) : un document signé est vérifié,
contrôlé contre le registre, puis inscrit par les seules fonctions d'écriture limitées de la base
(``ai_spend_inscribe`` et ``ai_spend_create_identity``, rôle ``tia_spend_admin``).

Faux écrivain seulement : aucune base, aucune connexion sous le rôle d'écriture (elle attend l'authentification par
fichier et un créneau PostgreSQL), aucune clé réelle. Les clés sont éphémères.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from typer.testing import CliRunner

from tests.spend_authorization_support import (
    DEPLOYMENT,
    ISSUED,
    EphemeralSigner,
    EphemeralVerifier,
    payload,
    revocation,
)
from traderia.cli import models as cli_models
from traderia.cli.app import app
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.models_gateway.spend_authorization import SpendRefusedError
from traderia.models_gateway.spend_inscription import (
    RAW_MAX_BYTES,
    SQL_PARAMETERS,
    InscriptionBindings,
    InscriptionCall,
    InscriptionReport,
    create_identity,
    inscribe_document,
)
from traderia.models_gateway.spend_register import InMemorySpendRegister, authorization_entry, sha256
from traderia.storage.db import roles

pytestmark = pytest.mark.unit

RECEIVED = ISSUED + timedelta(minutes=5)
OTHER = UUID("01960000-0000-7000-8000-00000000d3a2")


class FakeWriter:
    """Imite les deux fonctions d'écriture : il note chaque appel et inscrit dans un registre en mémoire."""

    def __init__(self, register: InMemorySpendRegister, verifier: EphemeralVerifier, refuse: str | None = None) -> None:
        self.register, self.verifier, self.refuse = register, verifier, refuse
        self.calls: list[InscriptionCall] = []
        self.identities: list[UUID] = []

    def create_identity(self, deployment_id: UUID) -> None:
        if self.refuse:
            raise SpendRefusedError(self.refuse)
        self.identities.append(deployment_id)

    def inscribe(self, call: InscriptionCall) -> int:
        self.calls.append(call)
        if self.refuse:
            raise SpendRefusedError(self.refuse)
        if call.kind == "AUTHORIZATION":
            self.register.inscribe_authorization(call.raw, self.verifier.verify(call.raw), received_at=call.recorded_at)
        else:
            self.register.inscribe_revocation(
                call.raw, self.verifier.verify_revocation(call.raw), received_at=call.recorded_at
            )
        return len(self.register.entries())


class Rig:
    def __init__(self, *, refuse: str | None = None, now: datetime = RECEIVED) -> None:
        self.spender = EphemeralSigner("aispend-2027-03")
        self.owner = EphemeralSigner("owner-2027")
        self.verifier = EphemeralVerifier({"aispend-2027-03": self.spender.public, "owner-2027": self.owner.public})
        self.register = InMemorySpendRegister()
        self.writer = FakeWriter(self.register, self.verifier, refuse)
        self.clock = FixedClock(now)

    def authorization(self, **over: Any) -> bytes:
        return self.spender.sign(payload(**over))

    def run(self, raw: bytes, kind: str = "AUTHORIZATION", *, write: bool = True, **kw: Any) -> InscriptionReport:
        return inscribe_document(
            raw,
            kind=kind,  # type: ignore[arg-type]
            verifier=self.verifier,
            register=self.register,
            clock=self.clock,
            writer=self.writer if write else None,
            **kw,
        )


# --- vérification seule, puis écriture --------------------------------------------------------------------------------


def test_without_a_writer_the_document_is_checked_and_nothing_is_written() -> None:
    rig = Rig()
    raw = rig.authorization()
    report = rig.run(raw, write=False)
    assert report.rank is None and report.raw_sha256 == sha256(raw)
    assert rig.writer.calls == [] and rig.register.entries() == ()


def test_a_written_authorization_goes_once_through_the_limited_function() -> None:
    rig = Rig()
    raw = rig.authorization()
    report = rig.run(raw)
    (call,) = rig.writer.calls
    assert report.rank == 1 and call.raw == raw and call.recorded_at == RECEIVED
    document = rig.verifier.verify(raw).payload
    assert call.arguments() == (
        "AUTHORIZATION",
        "aispend-2027-03",
        document.document_id,
        raw,
        RECEIVED,
        DEPLOYMENT,
        1,
        document.issued_at,
        document.valid_until,
        None,
        None,
    )
    assert rig.register.entries() == (authorization_entry(raw, rig.verifier.verify(raw), received_at=RECEIVED),)


def test_a_written_revocation_carries_only_its_target() -> None:
    rig = Rig()
    rig.run(rig.authorization())
    target = rig.verifier.verify(rig.authorization()).payload.document_id
    raw = rig.owner.sign_revocation(revocation(ISSUED, revoked_document_id=target))
    report = rig.run(raw, "REVOCATION")
    call = rig.writer.calls[-1]
    assert report.rank == 2 and call.kind == "REVOCATION" and call.key_id == "owner-2027"
    assert (call.deployment_id, call.sequence, call.issued_at, call.valid_until) == (None, None, None, None)
    assert (call.revoked_document_id, call.revoked_key_id) == (target, None)


# --- les arguments suivent la signature SQL accordée au rôle d'écriture -----------------------------------------------

SQL_TYPES = {"text": str, "uuid": UUID, "bytea": bytes, "timestamptz": datetime, "integer": int}


def _signature(name: str) -> list[str]:
    (granted,) = [s for s in roles.SPEND_FUNCTION_GRANTS if s.startswith(f"{name}(")]
    return [t.strip() for t in granted[len(name) + 1 : -1].split(",") if t.strip()]


def test_the_call_follows_the_sql_signature_granted_to_the_writer() -> None:
    types = _signature("ai_spend_inscribe")
    assert len(SQL_PARAMETERS) == len(types) == 11
    rig = Rig()
    rig.run(rig.authorization())
    for value, sql_type in zip(rig.writer.calls[0].arguments(), types, strict=True):
        assert value is None or isinstance(value, SQL_TYPES[sql_type])
    assert _signature("ai_spend_create_identity") == ["uuid"]
    assert roles.SPEND_FUNCTION_GRANTS[f"ai_spend_inscribe({', '.join(types)})"] == (roles.SPEND_WRITER,)


def test_the_size_bound_is_the_one_of_the_table() -> None:
    assert RAW_MAX_BYTES == roles.SPEND_RAW_MAX_BYTES


# --- refus avant toute écriture ---------------------------------------------------------------------------------------


def _refused(rig: Rig, raw: bytes, kind: str = "AUTHORIZATION", **kw: Any) -> str:
    before = len(rig.writer.calls)
    with pytest.raises(SpendRefusedError) as caught:
        rig.run(raw, kind, **kw)
    assert len(rig.writer.calls) == before, "un document refusé ne doit jamais atteindre la base"
    return str(caught.value)


def test_a_tampered_or_unsigned_document_is_refused() -> None:
    rig = Rig()
    raw = rig.authorization()
    envelope = json.loads(raw)
    envelope["payload"]["daily_usd"] = "5"
    _refused(rig, json.dumps(envelope).encode())
    _refused(rig, b"{}")


def test_an_empty_or_oversized_document_is_refused_before_verification() -> None:
    rig = Rig()
    assert "octets" in _refused(rig, b"")
    assert "octets" in _refused(rig, b"x" * (RAW_MAX_BYTES + 1))


def test_only_a_spend_key_authorizes_and_only_an_owner_key_revokes() -> None:
    rig = Rig()
    rig.verifier = EphemeralVerifier({"owner-2027": rig.owner.public, "aispend-2027-03": rig.spender.public})
    owner_signed = rig.owner.sign(payload())
    _refused(rig, owner_signed)
    spender_revokes = rig.spender.sign_revocation(revocation(ISSUED, revoked_key_id="aispend-2027-03"))
    _refused(rig, spender_revokes, "REVOCATION")


def test_an_authorization_sent_as_a_revocation_is_refused() -> None:
    rig = Rig()
    _refused(rig, rig.authorization(), "REVOCATION")


def test_a_replayed_document_is_refused() -> None:
    rig = Rig()
    raw = rig.authorization()
    rig.run(raw)
    _refused(rig, raw)


def test_a_sequence_must_grow() -> None:
    rig = Rig()
    rig.run(rig.authorization())
    _refused(rig, rig.authorization(document_id=uuid7(), sequence=1))


def test_a_first_authorization_lasts_seven_days_at_most() -> None:
    rig = Rig()
    _refused(rig, rig.authorization(valid_until=ISSUED + timedelta(days=8)))


def test_a_deadline_more_than_thirty_days_after_reception_is_refused() -> None:
    rig = Rig(now=ISSUED - timedelta(days=10))  # reçue dix jours avant l'émission : l'échéance s'éloigne d'autant
    rig.run(rig.authorization())
    late = rig.authorization(document_id=uuid7(), sequence=2, valid_until=ISSUED + timedelta(days=21))
    assert "30 jours" in _refused(rig, late)


def test_a_clock_behind_the_last_inscription_is_refused() -> None:
    rig = Rig()
    rig.run(rig.authorization())
    rig.clock = FixedClock(RECEIVED - timedelta(seconds=1))
    _refused(rig, rig.authorization(document_id=uuid7(), sequence=2))


def test_a_revoked_key_never_authorizes_again() -> None:
    rig = Rig()
    rig.run(rig.owner.sign_revocation(revocation(ISSUED, revoked_key_id="aispend-2027-03")), "REVOCATION")
    assert "révoqué" in _refused(rig, rig.authorization())


def test_an_authorization_for_another_installation_is_refused_when_one_is_expected() -> None:
    rig = Rig()
    _refused(rig, rig.authorization(), deployment_id=OTHER)
    assert rig.run(rig.authorization(), deployment_id=DEPLOYMENT).rank == 1


def test_a_refusal_of_the_base_is_reported_and_nothing_is_kept() -> None:
    rig = Rig(refuse="inscription refusée : autorisation pour une autre installation que la courante")
    with pytest.raises(SpendRefusedError, match="autre installation"):
        rig.run(rig.authorization())
    assert rig.register.entries() == ()


def test_the_report_names_the_document_never_its_content_or_signature() -> None:
    rig = Rig()
    raw = rig.authorization()
    text = "\n".join(rig.run(raw).lines())
    envelope = json.loads(raw)
    assert sha256(raw) in text and str(envelope["payload"]["document_id"]) in text and "rang 1" in text
    assert envelope["signature"] not in text and "daily_usd" not in text and "provider_caps" not in text


# --- identité de l'installation ---------------------------------------------------------------------------------------


def test_an_identity_is_created_only_when_writing() -> None:
    rig = Rig()
    assert create_identity(DEPLOYMENT, writer=None) == ("Identité vérifiée ; rien n'est inscrit (ajoutez --write).",)
    assert rig.writer.identities == []
    create_identity(DEPLOYMENT, writer=rig.writer)
    assert rig.writer.identities == [DEPLOYMENT]


# --- commande ``traderia models inscribe`` ----------------------------------------------------------------------------

runner = CliRunner()


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch) -> Iterator[Rig]:
    rig = Rig()
    monkeypatch.setattr(
        cli_models,
        "INSCRIPTION_BINDINGS",
        lambda: InscriptionBindings(verifier=rig.verifier, register=rig.register, writer=rig.writer, clock=rig.clock),
    )
    yield rig


def _file(tmp_path: Path, raw: bytes) -> str:
    path = tmp_path / "document.json"
    path.write_bytes(raw)
    return str(path)


def test_the_shipped_command_is_closed_until_its_verifier_and_writer_are_bound(tmp_path: Path) -> None:
    raw = EphemeralSigner().sign(payload())
    result = runner.invoke(app, ["models", "inscribe", "--document", _file(tmp_path, raw), "--write"])
    assert result.exit_code == 1 and "non branché" in result.output
    result = runner.invoke(app, ["models", "create-identity", "--deployment-id", str(DEPLOYMENT), "--write"])
    assert result.exit_code == 1 and "non branché" in result.output


def test_the_command_checks_by_default_and_writes_only_with_write(bound: Rig, tmp_path: Path) -> None:
    path = _file(tmp_path, bound.authorization())
    checked = runner.invoke(app, ["models", "inscribe", "--document", path])
    assert checked.exit_code == 0 and "rien n'est inscrit" in checked.output and bound.writer.calls == []
    written = runner.invoke(app, ["models", "inscribe", "--document", path, "--write"])
    assert written.exit_code == 0 and "rang 1" in written.output and len(bound.writer.calls) == 1


def test_the_command_reports_a_refusal_with_code_one(bound: Rig, tmp_path: Path) -> None:
    path = _file(tmp_path, b"{}")
    result = runner.invoke(app, ["models", "inscribe", "--document", path, "--write"])
    assert result.exit_code == 1 and "Refus" in result.output and bound.writer.calls == []


def test_the_command_inscribes_a_revocation(bound: Rig, tmp_path: Path) -> None:
    raw = bound.owner.sign_revocation(revocation(ISSUED, revoked_key_id="aispend-2027-03"))
    result = runner.invoke(
        app, ["models", "inscribe", "--document", _file(tmp_path, raw), "--kind", "revocation", "--write"]
    )
    assert result.exit_code == 0 and bound.writer.calls[0].kind == "REVOCATION"


def test_the_command_creates_an_identity_only_with_write(bound: Rig) -> None:
    checked = runner.invoke(app, ["models", "create-identity", "--deployment-id", str(DEPLOYMENT)])
    assert checked.exit_code == 0 and bound.writer.identities == []
    written = runner.invoke(app, ["models", "create-identity", "--deployment-id", str(DEPLOYMENT), "--write"])
    assert written.exit_code == 0 and bound.writer.identities == [DEPLOYMENT]


def test_a_missing_document_is_refused(bound: Rig, tmp_path: Path) -> None:
    result = runner.invoke(app, ["models", "inscribe", "--document", str(tmp_path / "absent.json")])
    assert result.exit_code == 1 and "Refus" in result.output
