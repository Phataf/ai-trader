"""ADR 0041 révisée, premier mode, étape N7-1 : contenu signé de l'autorisation et contrôle avant chaque appel payant.

Le registre et le témoin (N7-2) sont ici réduits à une liste tenue par l'essai, publiée à chaque écriture : ils ont
leurs propres tests. Clés éphémères seulement. Aucun appel, aucune clé réelle, aucun fichier dans ``config/``.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from pydantic import ValidationError

from tests.spend_authorization_support import (
    BASE_ROLE,
    DEPLOYMENT,
    GATEWAY,
    ISSUED,
    EphemeralSigner,
    EphemeralVerifier,
    cap,
    payload,
)
from tests.unit.test_models_gateway import ONE_ATTEMPT, RESERVATION, Harness, entry, request
from traderia.config.loading import ConfigError
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.models_gateway.budget import BudgetScope, SpendBound
from traderia.models_gateway.spend_authorization import (
    CLOSED_SPEND_GATE,
    SpendAuthorizationPayload,
    SpendExpectations,
    SpendRefusedError,
    month_end,
)
from traderia.models_gateway.spend_gate import SignedSpendGate
from traderia.models_gateway.spend_register import (
    CheckedIdentity,
    IdentityRow,
    InMemoryWitness,
    RegisterEntry,
    authorization_entry,
)

pytestmark = pytest.mark.unit

SECOND = timedelta(seconds=1)


class SettableClock(FixedClock):
    def set(self, instant: datetime) -> None:
        self._now = instant


ZERO_FILE = b'paid_daily_usd_authorized: "0"\ndecided_on: 2026-12-07\ndecided_by: OWNER\n'


def valid(**over: Any) -> SpendAuthorizationPayload:
    return SpendAuthorizationPayload.model_validate(payload(**over))


def refused(**over: Any) -> None:
    with pytest.raises(ValidationError):
        valid(**over)


# --- contenu signé -------------------------------------------------------------------------------------------------


def test_a_complete_positive_authorization_is_accepted() -> None:
    assert valid().daily_usd == 1


def test_thirty_days_from_issuance_is_the_hard_maximum() -> None:
    start = datetime(2027, 3, 1, tzinfo=UTC)
    seen = date(2027, 3, 1)
    caps = [cap("ORGANIZATION", "10", seen), cap("WORKSPACE", "8", seen)]
    fields = {"issued_at": start, "valid_from": start, "provider_caps": caps, "auto_reload_seen_on": seen}
    valid(**fields, valid_until=start + timedelta(days=30))
    refused(**fields, valid_until=start + timedelta(days=30) + SECOND)


def test_the_duration_counts_from_issuance_not_from_the_start() -> None:
    issued = datetime(2027, 3, 1, tzinfo=UTC)
    seen = issued.date()
    fields = {
        "issued_at": issued,
        "auto_reload_seen_on": seen,
        "provider_caps": [cap("ORGANIZATION", "10", seen), cap("WORKSPACE", "8", seen)],
        "valid_from": datetime(2027, 3, 25, tzinfo=UTC),  # six jours seulement, mais signés trop tôt
    }
    valid(**fields, valid_until=issued + timedelta(days=30))
    refused(**fields, valid_until=issued + timedelta(days=30) + SECOND)
    refused(valid_from=ISSUED - SECOND)
    refused(valid_until=ISSUED)


@pytest.mark.parametrize(
    ("issued", "end"),
    [
        (datetime(2027, 3, 25, tzinfo=UTC), datetime(2027, 4, 1, tzinfo=UTC)),
        (datetime(2027, 2, 22, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)),
        (datetime(2027, 12, 26, tzinfo=UTC), datetime(2028, 1, 1, tzinfo=UTC)),
    ],
)
def test_no_authorization_crosses_into_the_next_utc_month(issued: datetime, end: datetime) -> None:
    seen = issued.date()
    period = f"{issued:%Y-%m}"
    fields = {
        "issued_at": issued,
        "valid_from": issued,
        "auto_reload_seen_on": seen,
        "provider_caps": [cap("ORGANIZATION", "10", seen, period=period), cap("WORKSPACE", "8", seen, period=period)],
    }
    assert month_end(issued) == end
    valid(**fields, valid_until=end)
    refused(**fields, valid_until=end + SECOND)
    refused(**fields, valid_until=end + SECOND, sequence=2)  # pas seulement la première


@pytest.mark.parametrize(
    "caps",
    [
        [cap("ORGANIZATION", "10", date(2027, 3, 8))],  # un seul niveau
        [cap("WORKSPACE", "8", date(2027, 3, 8)), cap("WORKSPACE", "8", date(2027, 3, 8))],
        [
            cap("ORGANIZATION", "10", date(2027, 3, 8)),
            cap("WORKSPACE", "12", date(2027, 3, 8)),
        ],  # espace > organisation
        [cap("ORGANIZATION", "10", date(2027, 3, 2)), cap("WORKSPACE", "8", date(2027, 3, 8))],  # relevé de 8 jours
        [cap("ORGANIZATION", "10", date(2027, 3, 11)), cap("WORKSPACE", "8", date(2027, 3, 8))],  # relevé futur
        [cap("ORGANIZATION", "10", date(2027, 2, 28)), cap("WORKSPACE", "8", date(2027, 3, 8))],  # autre mois
        [cap("ORGANIZATION", "10", date(2027, 3, 8), period="2027-04"), cap("WORKSPACE", "8", date(2027, 3, 8))],
        [
            cap("ORGANIZATION", "10", date(2027, 3, 8), refusal=date(2026, 12, 9)),
            cap("WORKSPACE", "8", date(2027, 3, 8)),
        ],
        [
            cap("ORGANIZATION", "10", date(2027, 3, 8), refusal=date(2027, 3, 11)),
            cap("WORKSPACE", "8", date(2027, 3, 8)),
        ],
        [],
    ],
)
def test_a_positive_authorization_needs_both_caps_seen_blocking(caps: list[dict[str, Any]]) -> None:
    refused(provider_caps=caps)


def test_a_refusal_seen_ninety_days_before_is_still_accepted() -> None:
    seen = date(2027, 3, 8)
    valid(provider_caps=[cap("ORGANIZATION", "10", seen, refusal=date(2026, 12, 10)), cap("WORKSPACE", "8", seen)])


@pytest.mark.parametrize(
    "over",
    [
        {"auto_reload_disabled": False},
        {"auto_reload_seen_on": None},
        {"auto_reload_seen_on": date(2027, 3, 2)},
        {"auto_reload_seen_on": date(2027, 3, 11)},
    ],
)
def test_a_positive_authorization_needs_auto_reload_seen_off(over: dict[str, Any]) -> None:
    refused(**over)


def test_the_three_envelopes_fit_in_the_daily_amount() -> None:
    refused(envelopes={"traders_daily_usd": "0.60", "lab_daily_usd": "0.40", "common_daily_usd": "0.01"})


def test_a_zero_authorization_needs_no_cap_statement() -> None:
    zero = {"traders_daily_usd": "0", "lab_daily_usd": "0", "common_daily_usd": "0"}
    assert valid(daily_usd="0", envelopes=zero, provider_caps=[], auto_reload_disabled=False).daily_usd == 0


# --- contrôle avant chaque appel -----------------------------------------------------------------------------------


class ListRegister:
    def __init__(self, entries: list[RegisterEntry]) -> None:
        self._entries = entries

    def entries(self) -> tuple[RegisterEntry, ...]:
        return tuple(self._entries)


class World:
    """Fichiers, horloge, clés et gardien d'un essai. Chaque document écrit est inscrit et publié, sans les règles du
    registre, pour que chaque contrôle du gardien reste atteignable seul."""

    def __init__(self, tmp: Path, **expect: Any) -> None:
        self.policy = tmp / "budget.yaml"
        self.policy.write_text("policy_version: 1\n", encoding="utf-8")
        self.file = tmp / "authorization.json"
        self.clock = SettableClock(ISSUED)
        self.signer = EphemeralSigner()
        self.owner = EphemeralSigner("owner-2026")  # connue du vérificateur, mais pas une clé de dépense
        self.verifier = EphemeralVerifier({"aispend-2027-03": self.signer.public, "owner-2026": self.owner.public})
        self.entries: list[RegisterEntry] = []
        self.witness = InMemoryWitness(DEPLOYMENT)
        identity = CheckedIdentity(
            rows=[IdentityRow(DEPLOYMENT, "pg-a", 16384)],
            host_deployment_id=DEPLOYMENT,
            live_server_id="pg-a",
            live_oid=16384,
        )
        fields: dict[str, Any] = {"deployment_id": DEPLOYMENT, "gateway_ref": GATEWAY, "base_role": BASE_ROLE}
        self.gate = SignedSpendGate(
            authorization_path=self.file,
            policy_path=self.policy,
            verifier=self.verifier,
            register=ListRegister(self.entries),
            witness=self.witness,
            identity=identity,
            clock=self.clock,
            expected=SpendExpectations(**(fields | expect)),
        )
        self._sequence = 0
        self.write()

    def at(self, instant: datetime) -> None:
        """Avance l'horloge, et le témoin est republié à cet instant."""
        self.clock.set(instant)
        self.witness.publish(self.entries, at=instant)

    @property
    def policy_sha256(self) -> str:
        return hashlib.sha256(self.policy.read_bytes()).hexdigest()

    def write(self, *, signer: EphemeralSigner | None = None, **over: Any) -> None:
        self._sequence += 1
        fields = {"document_id": uuid7(), "sequence": self._sequence} | over
        raw = (signer or self.signer).sign(payload(self.policy_sha256, **fields))
        self.file.write_bytes(raw)
        try:
            verified = self.verifier.verify(raw)
        except SpendRefusedError:
            return  # signature étrangère : rien à inscrire, le gardien la refuse lui-même
        self.entries.append(authorization_entry(raw, verified, received_at=self.clock.now()))
        self.witness.publish(self.entries, at=self.clock.now())

    def admit(self, role: str = "TRADE_DECISION", **scope: Any) -> str | None:
        return self.gate.admit(BudgetScope(day=self.clock.now().date(), role=role, **scope))


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


@pytest.mark.parametrize("role", ["TRADE_DECISION", "RESEARCH", "NEWS_TRIAGE"])
def test_a_valid_signed_authorization_admits_each_envelope(world: World, role: str) -> None:
    assert world.admit(role) is None


@pytest.mark.parametrize("content", [ZERO_FILE, b"", b"{not json", b'{"key_id": "aispend-2027-03"}'])
def test_a_zero_unsigned_or_unreadable_file_cuts(world: World, content: bytes) -> None:
    world.file.write_bytes(content)
    assert world.admit() is not None


def test_a_missing_file_cuts(world: World) -> None:
    world.file.unlink()
    assert world.admit() is not None


def test_one_changed_byte_breaks_the_signature(world: World) -> None:
    raw = world.file.read_bytes()
    world.file.write_bytes(raw.replace(b'"daily_usd": "1"', b'"daily_usd": "9"'))
    assert raw != world.file.read_bytes() and world.admit() is not None


def test_an_owner_key_never_authorizes_spending(world: World) -> None:
    world.write(signer=world.owner)
    assert world.admit() is not None


def test_another_key_under_the_spend_name_is_refused(world: World) -> None:
    world.write(signer=EphemeralSigner())  # même identifiant, autres octets
    assert world.admit() is not None


def test_a_zero_signed_authorization_cuts(world: World) -> None:
    zero = {"traders_daily_usd": "0", "lab_daily_usd": "0", "common_daily_usd": "0"}
    world.write(daily_usd="0", envelopes=zero, provider_caps=[], auto_reload_disabled=False)
    assert world.admit() is not None


def test_the_window_is_half_open(world: World) -> None:
    assert world.admit() is None
    world.at(ISSUED + timedelta(days=7) - SECOND)
    assert world.admit() is None
    world.at(ISSUED + timedelta(days=7))
    assert world.admit() is not None


def test_a_document_signed_ahead_of_the_clock_is_refused(world: World) -> None:
    world.clock.set(ISSUED - SECOND)
    assert world.admit() is not None


def test_a_clock_that_steps_back_cuts_until_it_catches_up(world: World) -> None:
    assert world.admit() is None
    later = world.clock.now()
    world.clock.set(later - SECOND)
    assert world.admit() is not None
    world.clock.set(later)
    assert world.admit() is None


def test_the_last_second_of_the_month_is_admitted_and_the_first_of_the_next_is_not(world: World) -> None:
    issued = datetime(2027, 3, 25, tzinfo=UTC)
    seen = issued.date()
    world.at(datetime(2027, 3, 31, 23, 59, 59, tzinfo=UTC))
    world.write(
        issued_at=issued,
        valid_from=issued,
        valid_until=datetime(2027, 4, 1, tzinfo=UTC),
        auto_reload_seen_on=seen,
        provider_caps=[cap("ORGANIZATION", "10", seen), cap("WORKSPACE", "8", seen)],
    )
    assert world.admit() is None
    world.at(datetime(2027, 4, 1, tzinfo=UTC))
    assert world.admit() is not None


@pytest.mark.parametrize(
    "over",
    [
        {"deployment_id": UUID("01960000-0000-7000-8000-00000000d3a2")},
        {"gateway_ref": "other-gateway"},
        {"base_role": "tia_lab"},
    ],
)
def test_an_authorization_for_another_installation_gateway_or_role_is_refused(world: World, over: Any) -> None:
    world.write(**over)
    assert world.admit() is not None


def test_a_changed_or_missing_policy_is_refused(world: World) -> None:
    world.policy.write_text("policy_version: 2\n", encoding="utf-8")
    assert world.admit() is not None
    world.policy.unlink()
    assert world.admit() is not None


def test_an_empty_envelope_closes_only_its_roles(world: World) -> None:
    world.write(envelopes={"traders_daily_usd": "0.80", "lab_daily_usd": "0", "common_daily_usd": "0.20"})
    assert world.admit("RESEARCH") is not None
    assert world.admit("TRADE_DECISION") is None


def test_a_role_outside_any_envelope_or_a_crossed_scope_is_refused(world: World) -> None:
    assert world.admit("SHADOW_ONLY") is not None
    assert world.admit("TRADE_DECISION", lab_experiment_id=UUID(int=1)) is not None


@pytest.mark.parametrize("days", [0, 31])
def test_the_configured_duration_lies_between_one_and_thirty_days(tmp_path: Path, days: int) -> None:
    with pytest.raises(ConfigError):
        World(tmp_path, max_validity_calendar_days=days)


def test_the_configured_duration_can_only_shorten(tmp_path: Path) -> None:
    assert World(tmp_path, max_validity_calendar_days=5).admit() is not None


def test_the_closed_gate_refuses_every_paid_call() -> None:
    scope = BudgetScope(day=ISSUED.date(), role="TRADE_DECISION")
    assert CLOSED_SPEND_GATE.admit(scope) is not None


# --- branché dans la passerelle ------------------------------------------------------------------------------------


def gateway_world(tmp_path: Path) -> tuple[World, Harness]:
    world = World(tmp_path)
    harness = Harness(settings=ONE_ATTEMPT, clock=world.clock)
    harness.gateway = harness.build(spend_gate=world.gate)
    return world, harness


def test_the_gateway_asks_the_gate_before_each_paid_call(tmp_path: Path) -> None:
    world, h = gateway_world(tmp_path)
    assert h.gateway.complete(request(created_at=world.clock.now())).status == "OK"
    assert len(h.fake.sent) == 1


def test_a_file_set_to_zero_right_after_a_success_stops_the_next_call(tmp_path: Path) -> None:
    world, h = gateway_world(tmp_path)
    assert h.gateway.complete(request(created_at=world.clock.now())).status == "OK"
    spent = h.spent("global", world.clock.now().date().isoformat())
    world.file.write_bytes(ZERO_FILE)
    response = h.gateway.complete(request(created_at=world.clock.now()))
    assert response.status == "BUDGET_REFUSED" and len(h.fake.sent) == 1
    assert h.spent("global", world.clock.now().date().isoformat()) == spent  # aucune réservation


def test_the_closed_gate_keeps_the_provider_untouched(tmp_path: Path) -> None:
    h = Harness(settings=ONE_ATTEMPT)
    h.gateway = h.build(spend_gate=CLOSED_SPEND_GATE)
    assert h.gateway.complete(request()).status == "BUDGET_REFUSED" and h.fake.sent == []


def test_a_free_local_model_does_not_need_an_authorization() -> None:
    free = entry(price_input_per_mtok_usd=Decimal(0), price_output_per_mtok_usd=Decimal(0))
    h = Harness(entries=(free,), settings=ONE_ATTEMPT)
    h.gateway = h.build(spend_gate=CLOSED_SPEND_GATE)
    assert h.gateway.complete(request()).status == "OK"


# --- montant signé et porte revue à l'envoi (V17-k) ------------------------------------------------------------------


def test_the_signed_gate_hands_out_the_signed_amounts(world: World) -> None:
    signed = world.gate.authorize(BudgetScope(day=world.clock.now().date(), role="RESEARCH"))
    assert isinstance(signed, SpendBound)
    assert (signed.daily_usd, signed.envelope, signed.envelope_usd) == (Decimal("1"), "LAB", Decimal("0.40"))
    assert signed.envelope_roles == ("RESEARCH", "EVALUATION")


def test_a_refused_authorization_hands_out_no_amount(world: World) -> None:
    world.file.write_bytes(ZERO_FILE)
    assert isinstance(world.gate.authorize(BudgetScope(day=world.clock.now().date(), role="TRADE_DECISION")), str)


def test_the_gateway_spends_no_more_than_the_signed_daily_amount(tmp_path: Path) -> None:
    world, h = gateway_world(tmp_path)
    one_call = str(RESERVATION)  # la première réservation tient tout juste ; son coût réel imputé, plus rien ne tient
    world.write(
        daily_usd=one_call,
        envelopes={"traders_daily_usd": one_call, "lab_daily_usd": "0", "common_daily_usd": "0"},
    )
    assert h.gateway.complete(request(created_at=world.clock.now())).status == "OK"
    second = h.gateway.complete(request(created_at=world.clock.now()))
    assert second.status == "BUDGET_REFUSED" and len(h.fake.sent) == 1
    assert h.calls.records[-1].error_class == "budget:signed"


def test_an_authorization_withdrawn_between_reservation_and_send_stops_the_send(tmp_path: Path) -> None:
    world, h = gateway_world(tmp_path)

    class Withdrawing:
        """La vraie porte ; le fichier est remis à zéro juste après la réservation, avant l'envoi."""

        def authorize(self, scope: BudgetScope) -> SpendBound | str:
            granted = world.gate.authorize(scope)
            world.file.write_bytes(ZERO_FILE)
            return granted

        def admit(self, scope: BudgetScope) -> str | None:
            return world.gate.admit(scope)

    h.gateway = h.build(spend_gate=Withdrawing())
    response = h.gateway.complete(request(created_at=world.clock.now()))
    assert response.status == "BUDGET_REFUSED" and h.fake.sent == []
    assert h.calls.records[-1].error_class == "budget:send-authorization"
    assert h.ledger.pending_reservations() == 0
    assert h.spent("global", world.clock.now().date().isoformat()) == 0
