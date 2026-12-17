"""Le montant signé borne la dépense (ADR 0041 révisée, n°7 ; décision V17-k du propriétaire) : il borne, dans la même
opération atomique que la réservation, l'engagé du jour, total et par enveloppe, quels que soient les plafonds écrits en
base (que ``tia_ops`` peut relever). La porte signée est revue juste avant l'envoi effectif.

Grand livre en mémoire et passerelle avec un fournisseur factice ; aucun réseau, aucune clé, aucune dépense.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import uuid4

import pytest

from tests.unit.test_models_gateway import DAY, NOW, ONE_ATTEMPT, RESERVATION, Harness, request
from traderia.models_gateway.budget import BudgetScope, InMemoryBudgetLedger, SpendBound
from traderia.models_gateway.envelopes import BudgetEnvelopes, Envelope, signed_bound

pytestmark = pytest.mark.unit

CENT10 = Decimal("0.10")


def bound(daily: str = "1.00", traders: str = "1.00", lab: str = "0.50", envelope: Envelope = "TRADERS") -> SpendBound:
    envelopes = BudgetEnvelopes(
        traders_daily_usd=Decimal(traders), lab_daily_usd=Decimal(lab), common_daily_usd=Decimal("0.50")
    )
    return signed_bound(envelopes, daily_usd=Decimal(daily), envelope=envelope)


def wide_ledger() -> InMemoryBudgetLedger:
    """Plafonds en base très au-dessus du montant signé : seul ce dernier peut refuser."""
    return Harness(global_daily=Decimal("1000")).ledger


def scope(role: str = "TRADE_DECISION") -> BudgetScope:
    return BudgetScope(day=NOW.date(), role=role)


# --- grand livre ----------------------------------------------------------------------------------------------------


def test_the_signed_envelope_lists_exactly_the_roles_of_its_envelope() -> None:
    traders = bound()
    assert traders.envelope == "TRADERS" and traders.envelope_usd == Decimal("1.00")
    assert set(traders.envelope_roles) == {"MARKET_SCAN", "TRADE_DECISION", "POSITION_MANAGEMENT", "PERIODIC_REVIEW"}
    assert bound(envelope="LAB").envelope_roles == ("RESEARCH", "EVALUATION")


def test_the_signed_daily_amount_bounds_the_reservations_below_higher_caps() -> None:
    ledger = wide_ledger()
    signed = bound(daily="0.30", traders="5")
    for _ in range(3):
        assert ledger.reserve(uuid4(), scope(), CENT10, signed) is None
    refused = ledger.reserve(uuid4(), scope(), CENT10, signed)
    assert refused is not None and refused.key == ("signed", "global", DAY)
    assert refused.cap == Decimal("0.30") and refused.committed == Decimal("0.30")
    assert ledger.committed(("global", DAY)) == Decimal("0.30") and ledger.pending_reservations() == 3


def test_the_signed_envelope_amount_is_shared_by_the_roles_of_the_envelope() -> None:
    ledger = wide_ledger()
    assert ledger.reserve(uuid4(), scope("TRADE_DECISION"), Decimal("0.15"), bound(traders="0.20")) is None
    refused = ledger.reserve(uuid4(), scope("MARKET_SCAN"), CENT10, bound(traders="0.20"))
    assert refused is not None and refused.key == ("signed", "TRADERS", DAY)
    assert ledger.reserve(uuid4(), scope("RESEARCH"), CENT10, bound(traders="0.20", envelope="LAB")) is None


def test_a_role_outside_the_signed_envelope_is_refused_and_reserves_nothing() -> None:
    ledger = wide_ledger()
    refused = ledger.reserve(uuid4(), scope("RESEARCH"), CENT10, bound(envelope="TRADERS"))
    assert refused is not None and refused.key == ("signed", "TRADERS", DAY)
    assert ledger.pending_reservations() == 0 and ledger.committed(("global", DAY)) == 0


def test_a_settled_overshoot_counts_against_the_signed_amount() -> None:
    ledger = wide_ledger()
    signed = bound(daily="0.30")
    first = uuid4()
    assert ledger.reserve(first, scope(), CENT10, signed) is None
    ledger.settle(first, Decimal("0.25"))  # dépassement imputé tel quel, jamais masqué
    assert ledger.reserve(uuid4(), scope(), CENT10, signed) is not None


def test_a_released_reservation_frees_the_signed_amount() -> None:
    ledger = wide_ledger()
    signed = bound(daily="0.10")
    first = uuid4()
    assert ledger.reserve(first, scope(), CENT10, signed) is None
    assert ledger.reserve(uuid4(), scope(), CENT10, signed) is not None
    ledger.settle(first, Decimal(0), "NOT_BILLED")
    assert ledger.reserve(uuid4(), scope(), CENT10, signed) is None


def test_a_zero_signed_amount_refuses_any_positive_reservation() -> None:
    assert wide_ledger().reserve(uuid4(), scope(), Decimal("0.01"), bound(daily="0")) is not None


def test_concurrent_reservations_never_pass_the_signed_amount() -> None:
    ledger = wide_ledger()
    signed = bound(daily="1.00", traders="5")
    start = threading.Barrier(40)

    def one(_: int) -> bool:
        start.wait()
        return ledger.reserve(uuid4(), scope(), CENT10, signed) is None

    with ThreadPoolExecutor(max_workers=40) as pool:
        accepted = sum(pool.map(one, range(40)))
    assert accepted == 10 and ledger.committed(("global", DAY)) == Decimal("1.00")


def test_without_a_signed_amount_the_caps_alone_apply() -> None:
    ledger = Harness(global_daily=Decimal("0.20")).ledger
    assert ledger.reserve(uuid4(), scope(), CENT10) is None
    assert ledger.reserve(uuid4(), scope(), CENT10) is None
    refused = ledger.reserve(uuid4(), scope(), CENT10)
    assert refused is not None and refused.key == ("global", DAY)


# --- passerelle -----------------------------------------------------------------------------------------------------


@dataclass
class BoundGate:
    """Porte factice : admet à la réservation avec un montant signé ; peut refuser juste avant l'envoi."""

    signed: SpendBound
    refuse_at_send: bool = False
    asked: list[str] = field(default_factory=list)

    def authorize(self, scope: BudgetScope) -> SpendBound | str:
        self.asked.append("authorize")
        at_send = len(self.asked) % 2 == 0  # chaque appel payant demande deux fois : à la réservation, puis à l'envoi
        return "autorisation révoquée" if self.refuse_at_send and at_send else self.signed

    def admit(self, scope: BudgetScope) -> str | None:
        self.asked.append("admit")
        return "autorisation révoquée" if self.refuse_at_send else None


@pytest.mark.parametrize("caps", [Decimal("10"), Decimal("1000")])
def test_raising_the_caps_never_raises_what_the_gateway_spends(caps: Decimal) -> None:
    h = Harness(global_daily=caps, settings=ONE_ATTEMPT)
    one_call = str(RESERVATION)  # la première réservation tient tout juste ; son coût réel imputé, plus rien ne tient
    h.gateway = h.build(spend_gate=BoundGate(bound(daily=one_call, traders=one_call)))
    assert h.gateway.complete(request()).status == "OK"
    second = h.gateway.complete(request())
    assert second.status == "BUDGET_REFUSED" and len(h.fake.sent) == 1
    assert h.calls.records[-1].error_class == "budget:signed"
    assert h.ledger.pending_reservations() == 0


def test_the_gate_is_asked_again_just_before_the_send() -> None:
    h = Harness(settings=ONE_ATTEMPT)
    gate = BoundGate(bound())
    h.gateway = h.build(spend_gate=gate)
    assert h.gateway.complete(request()).status == "OK"
    assert gate.asked == ["authorize", "authorize"]


def test_a_gate_that_refuses_at_send_time_sends_nothing_and_releases_the_reservation() -> None:
    h = Harness(settings=ONE_ATTEMPT)
    gate = BoundGate(bound(), refuse_at_send=True)
    h.gateway = h.build(spend_gate=gate)
    response = h.gateway.complete(request())
    assert response.status == "BUDGET_REFUSED" and h.fake.sent == []
    assert "rien n'est parti" in (response.error or "")
    assert h.calls.records[-1].error_class == "budget:send-authorization" and h.calls.records[-1].cost_usd == 0
    assert h.ledger.pending_reservations() == 0 and h.spent("global", DAY) == 0


def test_a_free_call_neither_asks_the_gate_nor_needs_a_signed_amount() -> None:
    from tests.unit.test_models_gateway import entry  # noqa: PLC0415 - même aide que les autres tests de la passerelle

    free = entry(price_input_per_mtok_usd=Decimal(0), price_output_per_mtok_usd=Decimal(0))
    h = Harness(entries=(free,), settings=ONE_ATTEMPT)
    gate = BoundGate(bound(daily="0"), refuse_at_send=True)
    h.gateway = h.build(spend_gate=gate)
    assert h.gateway.complete(request()).status == "OK" and gate.asked == []
