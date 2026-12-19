"""ADR 0041 révisée, premier mode, étape N7-2 : registre en ajout seul, anti-rejeu, révocations, témoin hors du poste et
identité de l'installation. Critères du n°8 : registre absent, illisible ou incohérent = refus ; une clé révoquée ne
revit jamais ; insertion concurrente protégée ; aucune réactivation après restauration.

Implémentations en mémoire et clés éphémères seulement. Aucun appel, aucune base, aucune clé réelle.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from tests.spend_authorization_support import (
    BASE_ROLE,
    DEPLOYMENT,
    GATEWAY,
    ISSUED,
    EphemeralSigner,
    EphemeralVerifier,
    cap,
    payload,
    revocation,
)
from tests.unit.test_models_gateway import ONE_ATTEMPT, Harness, request
from tests.unit.test_models_spend_authorization import SettableClock
from traderia.core.ids import uuid7
from traderia.models_gateway.budget import BudgetScope
from traderia.models_gateway.spend_authorization import (
    ProviderCapStatement,
    SpendAuthorizationPayload,
    SpendEnvelopes,
    SpendExpectations,
    SpendRefusedError,
    SpendRevocationPayload,
)
from traderia.models_gateway.spend_gate import SignedSpendGate
from traderia.models_gateway.spend_register import (
    CheckedIdentity,
    IdentityRow,
    InMemorySpendRegister,
    InMemoryWitness,
    RegisterEntry,
    SpendRegister,
    SpendWitness,
    WitnessState,
)

pytestmark = pytest.mark.unit

SECOND = timedelta(seconds=1)
OTHER = UUID("01960000-0000-7000-8000-00000000d3a2")


class Chain:
    """Registre, témoin, identité et gardien réels, en mémoire."""

    def __init__(self, tmp: Path, *, identity: CheckedIdentity | None = None) -> None:
        self.policy = tmp / "budget.yaml"
        self.policy.write_text("policy_version: 1\n", encoding="utf-8")
        self.file = tmp / "authorization.json"
        self.clock = SettableClock(ISSUED)
        self.signer = EphemeralSigner()
        self.second = EphemeralSigner("aispend-2027-04")
        self.owner = EphemeralSigner("owner-2026")
        self.verifier = EphemeralVerifier(
            {s.key_id: s.public for s in (self.signer, self.second, self.owner)},
        )
        self.register = InMemorySpendRegister()
        self.witness = InMemoryWitness(DEPLOYMENT)
        self.identity = identity or identity_with()
        self.gate = self.new_gate()

    def new_gate(
        self, *, register: SpendRegister | None = None, witness: SpendWitness | None = None
    ) -> SignedSpendGate:
        """Un gardien neuf, comme après un redémarrage : rien en mémoire ; ``register`` ou ``witness`` le remplace."""
        return SignedSpendGate(
            authorization_path=self.file,
            policy_path=self.policy,
            verifier=self.verifier,
            register=register or self.register,
            witness=witness or self.witness,
            identity=self.identity,
            clock=self.clock,
            expected=SpendExpectations(deployment_id=DEPLOYMENT, gateway_ref=GATEWAY, base_role=BASE_ROLE),
        )

    def sign(self, sequence: int, *, signer: EphemeralSigner | None = None, **over: Any) -> bytes:
        policy = hashlib.sha256(self.policy.read_bytes()).hexdigest()
        fields = {"document_id": uuid7(), "sequence": sequence} | over
        return (signer or self.signer).sign(payload(policy, **fields))

    def inscribe(self, raw: bytes) -> None:
        self.register.inscribe_authorization(raw, self.verifier.verify(raw), received_at=self.clock.now())

    def authorize(self, sequence: int = 1, **over: Any) -> bytes:
        """Signe, inscrit, publie et pose le fichier : le parcours normal du propriétaire."""
        raw = self.sign(sequence, **over)
        self.inscribe(raw)
        self.publish()
        self.file.write_bytes(raw)
        return raw

    def revoke(self, *, publish: bool = True, **target: Any) -> None:
        raw = self.owner.sign_revocation(revocation(self.clock.now(), **target))
        self.register.inscribe_revocation(raw, self.verifier.verify_revocation(raw), received_at=self.clock.now())
        if publish:
            self.publish()

    def publish(self) -> None:
        self.witness.publish(self.register.entries(), at=self.clock.now())

    def admit(self, gate: SignedSpendGate | None = None) -> str | None:
        return (gate or self.gate).admit(BudgetScope(day=self.clock.now().date(), role="TRADE_DECISION"))


def identity_with(
    rows: tuple[IdentityRow, ...] = (IdentityRow(DEPLOYMENT, "pg-a", 16384),),
    host: UUID | None = DEPLOYMENT,
    live: tuple[str, int] = ("pg-a", 16384),
) -> CheckedIdentity:
    return CheckedIdentity(rows=rows, host_deployment_id=host, live_server_id=live[0], live_oid=live[1])


@pytest.fixture
def chain(tmp_path: Path) -> Chain:
    return Chain(tmp_path)


# --- inscription ---------------------------------------------------------------------------------------------------


def test_a_complete_chain_admits(chain: Chain) -> None:
    chain.authorize()
    assert chain.admit() is None


def test_a_first_authorization_lasts_seven_days_at_most(chain: Chain) -> None:
    with pytest.raises(SpendRefusedError, match="7 jours"):
        chain.inscribe(chain.sign(1, valid_until=ISSUED + timedelta(days=7) + SECOND))
    chain.inscribe(chain.sign(1))


def test_a_later_authorization_may_run_to_the_end_of_the_month(chain: Chain) -> None:
    chain.authorize(1)
    chain.authorize(2, valid_until=datetime(2027, 4, 1, tzinfo=UTC))
    assert chain.admit() is None


@pytest.mark.parametrize("sequence", [1, 2])
def test_a_replayed_or_lower_sequence_is_refused(chain: Chain, sequence: int) -> None:
    chain.authorize(1)
    chain.authorize(2)
    with pytest.raises(SpendRefusedError, match="rejeu"):
        chain.inscribe(chain.sign(sequence))


def test_the_same_document_is_never_inscribed_twice(chain: Chain) -> None:
    raw = chain.authorize(1)
    with pytest.raises(SpendRefusedError):
        chain.inscribe(raw)


def test_a_new_spend_key_starts_again_with_a_short_first_authorization(chain: Chain) -> None:
    chain.authorize(5)
    with pytest.raises(SpendRefusedError, match="7 jours"):
        chain.inscribe(chain.sign(6, signer=chain.second, valid_until=datetime(2027, 4, 1, tzinfo=UTC)))
    chain.inscribe(chain.sign(1, signer=chain.second))


def test_an_expiry_more_than_thirty_days_after_reception_is_refused(chain: Chain) -> None:
    chain.clock.set(datetime(2027, 3, 1, tzinfo=UTC) - timedelta(hours=1))  # reçu avant son émission
    issued = datetime(2027, 3, 24, tzinfo=UTC)
    seen = issued.date() - timedelta(days=1)
    raw = chain.sign(
        1,
        issued_at=issued,
        valid_from=issued,
        valid_until=datetime(2027, 3, 31, tzinfo=UTC),
        auto_reload_seen_on=seen,
        provider_caps=[cap("ORGANIZATION", "10", seen), cap("WORKSPACE", "8", seen)],
    )
    with pytest.raises(SpendRefusedError, match="30 jours"):
        chain.inscribe(raw)


def test_an_inscription_behind_the_last_one_is_refused(chain: Chain) -> None:
    chain.authorize(1)
    chain.clock.set(ISSUED - SECOND)
    with pytest.raises(SpendRefusedError, match="horloge"):
        chain.inscribe(chain.sign(2))


def test_only_a_spend_key_authorizes(chain: Chain) -> None:
    with pytest.raises(SpendRefusedError, match="clé de dépense"):
        chain.inscribe(chain.sign(1, signer=chain.owner))


def test_only_an_owner_key_revokes(chain: Chain) -> None:
    raw = chain.signer.sign_revocation(revocation(ISSUED, revoked_key_id="aispend-2027-03"))
    with pytest.raises(SpendRefusedError, match="propriétaire"):
        chain.register.inscribe_revocation(raw, chain.verifier.verify_revocation(raw), received_at=ISSUED)


@pytest.mark.parametrize(
    "target",
    [{}, {"revoked_document_id": UUID(int=1), "revoked_key_id": "aispend-2027-03"}],
)
def test_a_revocation_names_exactly_one_target(chain: Chain, target: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="un document ou une clé"):
        chain.owner.sign_revocation(revocation(ISSUED, **target))


def test_concurrent_inscriptions_of_one_sequence_let_exactly_one_through(chain: Chain) -> None:
    chain.authorize(1)
    candidates = [chain.sign(2) for _ in range(8)]
    start = threading.Barrier(len(candidates))
    outcomes: list[bool] = []
    lock = threading.Lock()

    def attempt(raw: bytes) -> None:
        verified = chain.verifier.verify(raw)
        start.wait()
        try:
            chain.register.inscribe_authorization(raw, verified, received_at=chain.clock.now())
            ok = True
        except SpendRefusedError:
            ok = False
        with lock:
            outcomes.append(ok)

    threads = [threading.Thread(target=attempt, args=(raw,)) for raw in candidates]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(outcomes) == [False] * 7 + [True]
    assert [e.sequence for e in chain.register.entries()] == [1, 2]


# --- révocations -----------------------------------------------------------------------------------------------------


def _document_id(raw: bytes, chain: Chain) -> UUID:
    return chain.verifier.verify(raw).payload.document_id


def test_a_revoked_document_cuts_at_once_and_never_comes_back(chain: Chain) -> None:
    raw = chain.authorize(1)
    chain.revoke(revoked_document_id=_document_id(raw, chain))
    assert chain.admit() is not None
    chain.clock.set(ISSUED + timedelta(days=1))
    chain.publish()
    assert chain.admit() is not None
    with pytest.raises(SpendRefusedError):
        chain.inscribe(raw)


def test_a_revoked_key_never_signs_again(chain: Chain) -> None:
    chain.authorize(1)
    chain.revoke(revoked_key_id=chain.signer.key_id)
    assert chain.admit() is not None
    with pytest.raises(SpendRefusedError, match="révoqué"):
        chain.inscribe(chain.sign(99))


def test_another_key_still_works_after_a_key_is_revoked(chain: Chain) -> None:
    chain.authorize(1)
    chain.revoke(revoked_key_id=chain.signer.key_id)
    raw = chain.sign(1, signer=chain.second)
    chain.inscribe(raw)
    chain.publish()
    chain.file.write_bytes(raw)
    assert chain.admit() is None


def test_a_revocation_is_never_inscribed_twice(chain: Chain) -> None:
    chain.authorize(1)
    raw = chain.owner.sign_revocation(revocation(ISSUED, revoked_key_id=chain.signer.key_id))
    verified = chain.verifier.verify_revocation(raw)
    chain.register.inscribe_revocation(raw, verified, received_at=ISSUED)
    with pytest.raises(SpendRefusedError, match="déjà inscrit"):
        chain.register.inscribe_revocation(raw, verified, received_at=ISSUED)


@pytest.mark.parametrize("known_by", ["base", "witness"])
def test_a_revocation_known_by_one_side_only_cuts(tmp_path: Path, known_by: str) -> None:
    chain = Chain(tmp_path)
    raw = chain.authorize(1)
    before = chain.register.entries()
    chain.revoke(revoked_document_id=_document_id(raw, chain), publish=known_by == "witness")
    gate = chain.new_gate(register=FrozenRegister(before)) if known_by == "witness" else chain.gate
    assert chain.admit(gate) is not None  # côté témoin : base restaurée d'avant la révocation


# --- ancien fichier remis en place, horloge, redémarrage ----------------------------------------------------------


def test_an_older_authorization_file_put_back_is_refused(chain: Chain) -> None:
    first = chain.authorize(1)
    chain.authorize(2)
    chain.file.write_bytes(first)
    assert chain.admit() is not None


def test_an_authorization_signed_but_never_inscribed_is_refused(chain: Chain) -> None:
    chain.authorize(1)
    chain.file.write_bytes(chain.sign(2))
    assert chain.admit() is not None


def test_a_restarted_gate_with_a_clock_behind_the_register_cuts(chain: Chain) -> None:
    chain.clock.set(ISSUED + timedelta(hours=2))
    chain.authorize(1)
    chain.clock.set(ISSUED + timedelta(hours=1))
    assert chain.admit(chain.new_gate()) is not None


def test_a_later_authorization_for_another_installation_cuts(chain: Chain) -> None:
    raw = chain.authorize(1)
    chain.inscribe(chain.sign(1, deployment_id=OTHER))
    chain.publish()
    chain.file.write_bytes(raw)
    assert chain.admit() is not None


def test_the_history_of_a_previous_installation_does_not_cut(chain: Chain) -> None:
    chain.inscribe(chain.sign(1, deployment_id=OTHER))  # avant une restauration et une nouvelle identité
    chain.authorize(1)
    assert chain.admit() is None


def test_a_clock_behind_the_last_inscription_cuts_even_with_an_older_witness(chain: Chain) -> None:
    chain.clock.set(ISSUED + timedelta(hours=2))
    chain.authorize(1)
    early = FixedWitness(WitnessState(DEPLOYMENT, ISSUED, chain.register.entries()))  # horloges différentes
    chain.clock.set(ISSUED + timedelta(hours=1))
    assert chain.admit(chain.new_gate(witness=early)) is not None
    chain.clock.set(ISSUED + timedelta(hours=2))
    assert chain.admit(chain.new_gate(witness=early)) is None


# --- témoin --------------------------------------------------------------------------------------------------------


class FrozenRegister:
    def __init__(self, entries: tuple[RegisterEntry, ...]) -> None:
        self._entries = entries

    def entries(self) -> tuple[RegisterEntry, ...]:
        return self._entries


class UnreadableRegister:
    def entries(self) -> tuple[RegisterEntry, ...]:
        raise SpendRefusedError("registre illisible")


class FixedWitness:
    def __init__(self, state: WitnessState) -> None:
        self.state = state

    def read(self) -> WitnessState:
        return self.state


def test_a_missing_witness_cuts(chain: Chain) -> None:
    raw = chain.sign(1)
    chain.inscribe(raw)
    chain.file.write_bytes(raw)
    assert chain.admit() is not None


def test_a_witness_is_trusted_for_twenty_six_hours(chain: Chain) -> None:
    chain.authorize(1)
    chain.clock.set(ISSUED + timedelta(hours=26))
    assert chain.admit() is None
    chain.clock.set(ISSUED + timedelta(hours=26) + SECOND)
    assert chain.admit() is not None
    chain.publish()
    assert chain.admit() is None


def test_a_witness_from_another_installation_cuts(chain: Chain) -> None:
    chain.authorize(1)
    gate = chain.new_gate(witness=FixedWitness(WitnessState(OTHER, ISSUED, chain.register.entries())))
    assert chain.admit(gate) is not None


def test_a_base_ahead_of_the_witness_cuts_until_published(chain: Chain) -> None:
    chain.authorize(1)
    raw = chain.sign(2)
    chain.inscribe(raw)
    chain.file.write_bytes(raw)
    assert chain.admit() is not None
    chain.publish()
    assert chain.admit() is None


def test_a_restored_base_shorter_than_the_witness_cuts(chain: Chain) -> None:
    first = chain.authorize(1)
    restored = chain.register.entries()
    chain.authorize(2)
    chain.file.write_bytes(first)
    assert chain.admit(chain.new_gate(register=FrozenRegister(restored))) is not None


def test_a_base_that_differs_from_the_witness_cuts(tmp_path: Path) -> None:
    chain = Chain(tmp_path)
    chain.authorize(1)
    (tmp_path / "other").mkdir()
    other = Chain(tmp_path / "other")
    other.authorize(1)
    gate = chain.new_gate(witness=FixedWitness(WitnessState(DEPLOYMENT, ISSUED, other.register.entries())))
    assert chain.admit(gate) is not None


def test_a_witness_publication_never_goes_back(chain: Chain) -> None:
    chain.authorize(1)
    chain.authorize(2)
    with pytest.raises(SpendRefusedError):
        chain.witness.publish(chain.register.entries()[:1], at=chain.clock.now())
    with pytest.raises(SpendRefusedError):
        chain.witness.publish(chain.register.entries(), at=chain.clock.now() - SECOND)


def test_an_unreadable_register_cuts(chain: Chain) -> None:
    chain.authorize(1)
    assert chain.admit(chain.new_gate(register=UnreadableRegister())) is not None


# --- identité de l'installation ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "identity",
    [
        identity_with(rows=()),
        identity_with(rows=(IdentityRow(DEPLOYMENT, "pg-a", 16384), IdentityRow(OTHER, "pg-b", 20000))),
        identity_with(host=None),
        identity_with(host=OTHER),
        identity_with(live=("pg-b", 16384)),
        identity_with(live=("pg-a", 99999)),
        identity_with(rows=(IdentityRow(OTHER, "pg-a", 16384),), host=OTHER),
    ],
    ids=["no-row", "superseded", "no-host", "host-differs", "other-server", "restored-database", "other-installation"],
)
def test_an_identity_that_does_not_match_cuts(tmp_path: Path, identity: CheckedIdentity) -> None:
    chain = Chain(tmp_path, identity=identity)
    chain.authorize(1)
    assert chain.admit() is not None


def test_a_new_identity_after_a_restoration_needs_a_new_authorization(tmp_path: Path) -> None:
    restored = IdentityRow(DEPLOYMENT, "pg-a", 16384)
    renewed = identity_with(rows=(restored, IdentityRow(OTHER, "pg-a", 20000)), host=OTHER, live=("pg-a", 20000))
    chain = Chain(tmp_path, identity=renewed)
    chain.authorize(1)  # signée pour l'ancienne installation
    assert chain.admit() is not None


# --- un rôle d'écriture qui inscrit n'importe quoi n'ouvre jamais une dépense ----------------------------------------
# La base ne vérifie aucune signature : un rôle d'écriture compromis peut inscrire n'importe quel document. Le gardien
# revérifie à l'usage le fichier présenté ; une révocation inscrite, même fausse, ne fait que couper (prudent).


def forged_entries(*entries: tuple[str, bytes], at: datetime = ISSUED) -> list[RegisterEntry]:
    """Inscriptions sans aucune vérification, comme les ferait un rôle d'écriture compromis."""
    made = []
    for kind, raw in entries:
        content = json.loads(raw)
        body = content["payload"]
        made.append(
            RegisterEntry(
                kind="AUTHORIZATION" if kind == "authorization" else "REVOCATION",
                key_id=content["key_id"],
                document_id=UUID(body["document_id"]),
                raw_sha256=hashlib.sha256(raw).hexdigest(),
                raw=raw,
                recorded_at=at,
                deployment_id=UUID(body["deployment_id"]) if kind == "authorization" else None,
                sequence=body.get("sequence"),
                revoked_document_id=UUID(body["revoked_document_id"]) if body.get("revoked_document_id") else None,
                revoked_key_id=body.get("revoked_key_id"),
            )
        )
    return made


def forged_signature(raw: bytes) -> bytes:
    envelope = json.loads(raw)
    envelope["signature"] = base64.b64encode(b"\x00" * 64).decode()
    return json.dumps(envelope).encode()


def served_through_the_gateway(chain: Chain, entries: list[RegisterEntry], presented: bytes) -> Harness:
    """Le registre et le témoin portent ``entries`` ; le fichier présenté est ``presented`` ; un appel est tenté."""
    chain.file.write_bytes(presented)
    gate = chain.new_gate(
        register=FrozenRegister(tuple(entries)),
        witness=FixedWitness(WitnessState(DEPLOYMENT, chain.clock.now(), tuple(entries))),
    )
    harness = Harness(settings=ONE_ATTEMPT, clock=chain.clock)
    harness.gateway = harness.build(spend_gate=gate)
    harness.gateway.complete(request(created_at=chain.clock.now()))
    return harness


@pytest.mark.parametrize("forgery", ["false-signature", "owner-key", "unknown-spend-key", "unsigned-key-name"])
def test_an_authorization_inscribed_without_checks_never_opens_spending(chain: Chain, forgery: str) -> None:
    genuine = chain.sign(1)
    raw = {
        "false-signature": lambda: forged_signature(genuine),
        "owner-key": lambda: chain.sign(1, signer=chain.owner),  # signature valable, mais clé du propriétaire
        "unknown-spend-key": lambda: EphemeralSigner().sign(json.loads(genuine)["payload"]),  # même nom, autre clé
        "unsigned-key-name": lambda: chain.sign(1, signer=EphemeralSigner("aispend-forged")),  # clé inconnue
    }[forgery]()
    harness = served_through_the_gateway(chain, forged_entries(("authorization", raw)), raw)
    assert harness.fake.sent == []


def test_a_forged_revocation_cuts_and_never_reopens(chain: Chain) -> None:
    genuine = chain.sign(1)
    document_id = UUID(json.loads(genuine)["payload"]["document_id"])
    fake_revocation = forged_signature(chain.owner.sign_revocation(revocation(ISSUED, revoked_document_id=document_id)))
    cut = served_through_the_gateway(
        chain, forged_entries(("authorization", genuine), ("revocation", fake_revocation)), genuine
    )
    assert cut.fake.sent == []  # prudent : une révocation inscrite coupe, même mal signée
    unrelated = forged_signature(chain.owner.sign_revocation(revocation(ISSUED, revoked_document_id=uuid7())))
    still_shut = served_through_the_gateway(
        chain,
        forged_entries(("authorization", forged_signature(genuine)), ("revocation", unrelated)),
        forged_signature(genuine),
    )
    assert still_shut.fake.sent == []  # une révocation ne rouvre jamais une autorisation refusée


def test_the_same_genuine_authorization_without_forgery_does_reach_the_provider(chain: Chain) -> None:
    """Témoin de l'essai : sans falsification, le même chemin appelle bien le fournisseur factice."""
    genuine = chain.sign(1)
    harness = served_through_the_gateway(chain, forged_entries(("authorization", genuine)), genuine)
    assert len(harness.fake.sent) == 1


# --- document conservé en base et chez le témoin ------------------------------------------------------------------

SENSITIVE = re.compile(r"login|account|compte|password|secret|private|token|cookie|server|balance|equity|vault", re.I)


def test_the_signed_authorization_holds_exactly_these_fields() -> None:
    """Toute nouvelle donnée signée, donc conservée en clair, passe par ce test."""
    assert set(SpendAuthorizationPayload.model_fields) == {
        "document_id", "issued_at", "valid_from", "valid_until", "daily_usd", "envelopes", "deployment_id",
        "policy_sha256", "gateway_ref", "base_role", "sequence", "provider_caps", "auto_reload_disabled",
        "auto_reload_seen_on", "note",
    }  # fmt: skip
    assert set(SpendRevocationPayload.model_fields) == {
        "document_id", "issued_at", "revoked_document_id", "revoked_key_id", "reason",
    }  # fmt: skip


@pytest.mark.parametrize(
    "model", [SpendAuthorizationPayload, SpendRevocationPayload, ProviderCapStatement, SpendEnvelopes]
)
def test_no_signed_field_names_an_account_a_server_or_a_secret(model: type[Any]) -> None:
    assert [name for name in model.model_fields if SENSITIVE.search(name)] == []


def test_the_stored_document_carries_the_key_name_the_content_and_the_signature_only(chain: Chain) -> None:
    raw = chain.sign(1)
    assert set(json.loads(raw)) == {"key_id", "payload", "signature"}
    private = chain.signer.private.private_bytes_raw()
    assert base64.b64encode(private) not in raw and private.hex().encode() not in raw


# --- dans la passerelle --------------------------------------------------------------------------------------------


def test_a_revocation_between_two_calls_stops_the_second_before_the_provider(tmp_path: Path) -> None:
    chain = Chain(tmp_path)
    raw = chain.authorize(1)
    harness = Harness(settings=ONE_ATTEMPT, clock=chain.clock)
    harness.gateway = harness.build(spend_gate=chain.gate)
    assert harness.gateway.complete(request(created_at=chain.clock.now())).status == "OK"
    chain.revoke(revoked_document_id=_document_id(raw, chain))
    assert harness.gateway.complete(request(created_at=chain.clock.now())).status == "BUDGET_REFUSED"
    assert len(harness.fake.sent) == 1
