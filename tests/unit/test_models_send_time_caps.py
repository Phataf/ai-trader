"""Corrections de la n°96 (texte du propriétaire du 17/12, 15:42, §4) :

1. les montants signés sont revus à l'envoi : une autorisation changée entre la réservation et l'envoi ne laisse partir
   l'appel que si ses montants couvrent encore ceux de la réservation ;
2. aucun appel distant estimé à coût nul ne contourne la porte signée.

Grand livre en mémoire et fournisseur factice ; aucun réseau, aucune clé réelle, aucune dépense.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.unit.test_models_gateway import DAY, KEY_NAME, KEY_VALUE, ONE_ATTEMPT, Harness, entry, request
from tests.unit.test_models_signed_bound import bound
from tests.unit.test_models_spend_authorization import gateway_world
from traderia.models_gateway.budget import BudgetScope, SpendBound
from traderia.models_gateway.spend_gate import SignedSpendGate

pytestmark = pytest.mark.unit

LOWERED = "budget:send-caps-lowered"
SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"


@dataclass
class ChangingGate:
    """Porte factice : un montant signé à la réservation, un autre (ou un refus) à l'envoi."""

    at_reservation: SpendBound
    at_send: SpendBound | str
    asked: list[str] = field(default_factory=list)

    def authorize(self, scope: BudgetScope) -> SpendBound | str:
        self.asked.append("authorize")
        return self.at_reservation if len(self.asked) % 2 == 1 else self.at_send

    def admit(self, scope: BudgetScope) -> str | None:
        self.asked.append("admit")
        return None


def changed(at_send: SpendBound | str) -> tuple[Harness, ChangingGate]:
    h = Harness(settings=ONE_ATTEMPT)
    gate = ChangingGate(bound(), at_send)
    h.gateway = h.build(spend_gate=gate)
    return h, gate


def assert_nothing_left(h: Harness) -> None:
    assert h.fake.sent == []
    assert h.ledger.pending_reservations() == 0 and h.spent("global", DAY) == 0
    assert h.calls.records[-1].cost_usd == 0 and h.costs.entries == []


# --- SpendBound.covers ----------------------------------------------------------------------------------------------


def test_equal_amounts_cover_the_reservation() -> None:
    assert bound().covers(bound())


@pytest.mark.parametrize("now", [bound(daily="2.00"), bound(traders="2.00"), bound(daily="2.00", traders="2.00")])
def test_higher_amounts_cover_the_reservation(now: SpendBound) -> None:
    assert now.covers(bound())


@pytest.mark.parametrize("now", [bound(daily="0.99"), bound(traders="0.99"), bound(daily="0.50", traders="0.50")])
def test_a_lower_amount_does_not_cover_the_reservation(now: SpendBound) -> None:
    assert not now.covers(bound())


def test_another_envelope_or_other_roles_never_cover_the_reservation() -> None:
    reserved = bound()
    assert not bound(daily="9", traders="9", lab="9", envelope="LAB").covers(reserved)
    fewer_roles = SpendBound(
        daily_usd=Decimal("9"), envelope="TRADERS", envelope_usd=Decimal("9"), envelope_roles=("TRADE_DECISION",)
    )
    assert not fewer_roles.covers(reserved)
    renamed = SpendBound(
        daily_usd=Decimal("9"), envelope="LAB", envelope_usd=Decimal("9"), envelope_roles=reserved.envelope_roles
    )
    assert not renamed.covers(reserved)  # l'engagé signé se compte par enveloppe : un autre nom, un autre compte


# --- (1) montants revus à l'envoi -----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "at_send",
    [bound(daily="0.99"), bound(traders="0.99"), bound(daily="0.50", traders="0.50")],
    ids=["daily", "envelope", "both"],
)
def test_lowered_amounts_at_send_time_send_nothing_and_release_the_reservation(at_send: SpendBound) -> None:
    h, gate = changed(at_send)
    response = h.gateway.complete(request())
    assert response.status == "BUDGET_REFUSED" and "rien n'est parti" in (response.error or "")
    assert h.calls.records[-1].error_class == LOWERED
    assert gate.asked == ["authorize", "authorize"]
    assert_nothing_left(h)


@pytest.mark.parametrize(
    "at_send",
    [bound(), bound(daily="2.00"), bound(traders="2.00"), bound(daily="2.00", traders="2.00")],
    ids=["equal", "daily-higher", "envelope-higher", "both-higher"],
)
def test_equal_or_higher_amounts_at_send_time_let_the_call_go(at_send: SpendBound) -> None:
    h, gate = changed(at_send)
    assert h.gateway.complete(request()).status == "OK" and len(h.fake.sent) == 1
    assert gate.asked == ["authorize", "authorize"]


def test_another_envelope_at_send_time_is_refused() -> None:
    h, _ = changed(bound(daily="9", traders="9", lab="9", envelope="LAB"))
    assert h.gateway.complete(request()).status == "BUDGET_REFUSED"
    assert h.calls.records[-1].error_class == LOWERED
    assert_nothing_left(h)


def test_lower_amounts_in_another_envelope_give_one_refusal_with_the_same_reason() -> None:
    lowered, _ = changed(bound(daily="0.50", traders="0.50"))
    both, _ = changed(bound(daily="0.10", lab="0.10", envelope="LAB"))
    first, second = lowered.gateway.complete(request()), both.gateway.complete(request())
    assert first.status == second.status == "BUDGET_REFUSED"
    assert first.error == second.error  # motif stable, quelle que soit la cause
    refusals = [r for r in both.calls.records if r.error_class.startswith("budget:")]
    assert [r.error_class for r in refusals] == [LOWERED]  # un seul refus, jamais deux motifs pour un appel
    assert_nothing_left(both)


def test_a_refusal_at_send_time_keeps_its_own_class() -> None:
    h, _ = changed("autorisation révoquée")
    assert h.gateway.complete(request()).status == "BUDGET_REFUSED"
    assert h.calls.records[-1].error_class == "budget:send-authorization"
    assert_nothing_left(h)


@dataclass
class Relay:
    """La vraie porte ; ``after_reservation`` s'exécute juste après la réservation, avant l'envoi."""

    gate: SignedSpendGate
    after_reservation: Callable[[], None]
    calls: int = 0

    def authorize(self, scope: BudgetScope) -> SpendBound | str:
        granted = self.gate.authorize(scope)
        self.calls += 1
        if self.calls == 1:
            self.after_reservation()
        return granted

    def admit(self, scope: BudgetScope) -> str | None:
        return self.gate.admit(scope)


LOWER: dict[str, Any] = {
    "daily_usd": "0.50",
    "envelopes": {"traders_daily_usd": "0.20", "lab_daily_usd": "0.20", "common_daily_usd": "0.10"},
}
HIGHER: dict[str, Any] = {
    "daily_usd": "2",
    "envelopes": {"traders_daily_usd": "0.80", "lab_daily_usd": "0.80", "common_daily_usd": "0.40"},
}


def test_a_lower_authorization_signed_between_reservation_and_send_stops_the_send(tmp_path: Path) -> None:
    world, h = gateway_world(tmp_path)
    h.gateway = h.build(spend_gate=Relay(world.gate, lambda: world.write(**LOWER)))
    response = h.gateway.complete(request(created_at=world.clock.now()))
    assert response.status == "BUDGET_REFUSED" and h.fake.sent == []
    assert h.calls.records[-1].error_class == LOWERED
    assert h.ledger.pending_reservations() == 0
    assert h.spent("global", world.clock.now().date().isoformat()) == 0


def test_a_higher_authorization_signed_between_reservation_and_send_lets_the_call_go(tmp_path: Path) -> None:
    world, h = gateway_world(tmp_path)
    h.gateway = h.build(spend_gate=Relay(world.gate, lambda: world.write(**HIGHER)))
    assert h.gateway.complete(request(created_at=world.clock.now())).status == "OK"
    assert len(h.fake.sent) == 1


# --- (2) un appel distant estimé à coût nul -------------------------------------------------------------------------


@dataclass
class RecordingGate:
    refusal: str | None = None
    asked: list[str] = field(default_factory=list)

    def authorize(self, scope: BudgetScope) -> SpendBound | str:
        self.asked.append("authorize")
        return self.refusal if self.refusal is not None else bound()

    def admit(self, scope: BudgetScope) -> str | None:
        self.asked.append("admit")
        return self.refusal


def remote_harness(gate: RecordingGate) -> Harness:
    remote = entry("anthropic/claude-test", endpoint_family="anthropic", secret_ref=KEY_NAME)
    h = Harness(entries=(remote,), secrets={KEY_NAME: KEY_VALUE}, settings=ONE_ATTEMPT)
    h.gateway = h.build(spend_gate=gate)
    return h


def _zero_estimate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("traderia.models_gateway.gateway.reservation_for", lambda *_: Decimal(0))


def test_a_remote_call_estimated_at_zero_is_refused_before_anything(monkeypatch: pytest.MonkeyPatch) -> None:
    _zero_estimate(monkeypatch)
    gate = RecordingGate()
    h = remote_harness(gate)
    response = h.gateway.complete(request())
    assert response.status == "BUDGET_REFUSED" and h.fake.sent == []
    assert h.calls.records[-1].error_class == "budget:remote-zero-estimate"
    assert h.ledger.pending_reservations() == 0


def test_without_the_first_refusal_a_zero_remote_estimate_still_asks_the_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    _zero_estimate(monkeypatch)
    monkeypatch.setattr("traderia.models_gateway.gateway.zero_remote_estimate", lambda *_: False)
    gate = RecordingGate(refusal="fournisseur interdit")
    h = remote_harness(gate)
    assert h.gateway.complete(request()).status == "BUDGET_REFUSED" and h.fake.sent == []
    assert gate.asked == ["authorize"]
    assert h.calls.records[-1].error_class == "budget:authorization"


def test_without_the_first_refusal_a_zero_remote_estimate_is_checked_again_at_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _zero_estimate(monkeypatch)
    monkeypatch.setattr("traderia.models_gateway.gateway.zero_remote_estimate", lambda *_: False)
    h = remote_harness(RecordingGate())
    h.gateway = h.build(spend_gate=ChangingGate(bound(), "fournisseur interdit"))
    assert h.gateway.complete(request()).status == "BUDGET_REFUSED" and h.fake.sent == []
    assert h.calls.records[-1].error_class == "budget:send-authorization"


def test_a_free_local_model_still_asks_nothing() -> None:
    free = entry(price_input_per_mtok_usd=Decimal(0), price_output_per_mtok_usd=Decimal(0))
    h = Harness(entries=(free,), settings=ONE_ATTEMPT)
    gate = RecordingGate(refusal="fournisseur interdit")
    h.gateway = h.build(spend_gate=gate)
    assert h.gateway.complete(request()).status == "OK" and gate.asked == []


# --- admit n'est appelé par aucun module à l'envoi -------------------------------------------------------------------


def test_no_module_of_src_calls_admit_on_a_gate() -> None:
    callers = []
    for path in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "admit":
                target = ast.unparse(node.func.value)
                if "gate" in target.lower():
                    callers.append(f"{path.relative_to(SRC)}:{node.lineno} {target}.admit")
    assert callers == []
