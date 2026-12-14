"""Enveloppes traders et laboratoire : l'épuisement de l'une ne bloque jamais l'autre ; tout vaut zéro aujourd'hui."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from traderia.core.contracts.models import ALL_ROLES, ModelBudgetPolicy
from traderia.models_gateway.budget import BudgetScope, InMemoryBudgetLedger
from traderia.models_gateway.caps import ModelSpendAuthorization, effective_caps, load_authorization, read_policy
from traderia.models_gateway.envelopes import (
    ENVELOPE_OF_ROLE,
    ZERO_ENVELOPES,
    BudgetEnvelopes,
    EnvelopeError,
    check_envelopes,
    check_scope,
)

pytestmark = pytest.mark.unit

MODELS = Path(__file__).parents[2] / "config" / "models"
DAY = date(2026, 12, 14)
CENT = Decimal("0.01")
SPLIT = BudgetEnvelopes(Decimal("0.05"), Decimal("0.02"))
FAKE_CAPS = {f"role:{r}": CENT for r in ENVELOPE_OF_ROLE} | {"role:CONVERSATION": Decimal(0), "global": Decimal("0.07")}


def test_the_shipped_configuration_is_all_zero_and_accepted() -> None:
    caps = effective_caps(
        read_policy(MODELS / "budget.example.yaml")[0], load_authorization(MODELS / "authorization.yaml")
    )
    check_envelopes(caps, ZERO_ENVELOPES)
    assert set(caps.values()) == {Decimal(0)}
    assert ZERO_ENVELOPES.traders_daily_usd == ZERO_ENVELOPES.lab_daily_usd == 0


def test_every_role_is_placed_or_knowingly_left_out() -> None:
    assert set(ALL_ROLES) - set(ENVELOPE_OF_ROLE) == {"CONVERSATION"}


def test_caps_that_exactly_fill_the_envelopes_are_accepted() -> None:
    check_envelopes(FAKE_CAPS, SPLIT)


@pytest.mark.parametrize(
    ("caps", "envelopes", "message"),
    [
        (FAKE_CAPS | {"global": Decimal("0.06")}, SPLIT, "global"),
        (FAKE_CAPS | {"role:RESEARCH": 2 * CENT}, SPLIT, "LAB"),
        (FAKE_CAPS | {"role:MARKET_SCAN": 2 * CENT}, SPLIT, "TRADERS"),
        (FAKE_CAPS | {"role:CONVERSATION": CENT}, SPLIT, "CONVERSATION"),
        ({k: v for k, v in FAKE_CAPS.items() if k != "role:RESEARCH"}, SPLIT, "sans plafond"),
        (FAKE_CAPS, ZERO_ENVELOPES, "enveloppe"),
    ],
)
def test_any_possible_leak_is_refused(caps: dict[str, Decimal], envelopes: BudgetEnvelopes, message: str) -> None:
    with pytest.raises(EnvelopeError, match=message):
        check_envelopes(caps, envelopes)


@pytest.mark.parametrize("amount", ["-0.01", "NaN", "Infinity"])
def test_an_envelope_is_a_finite_amount(amount: str) -> None:
    with pytest.raises(EnvelopeError):
        BudgetEnvelopes(Decimal(amount))


def test_a_call_belongs_to_one_envelope() -> None:
    assert check_scope(BudgetScope(DAY, "RESEARCH", lab_experiment_id=uuid4())) == "LAB"
    assert check_scope(BudgetScope(DAY, "TRADE_DECISION", experiment_id="trader-b")) == "TRADERS"
    for wrong in (
        BudgetScope(DAY, "TRADE_DECISION", lab_experiment_id=uuid4()),
        BudgetScope(DAY, "RESEARCH", experiment_id="trader-b"),
        BudgetScope(DAY, "CONVERSATION"),
    ):
        with pytest.raises(EnvelopeError):
            check_scope(wrong)


def _ledger() -> InMemoryBudgetLedger:
    """Grand livre en mémoire, montants fictifs d'un centime par rôle : aucun appel, aucune dépense."""
    policy = ModelBudgetPolicy(
        policy_version=1,
        per_request_max_usd=CENT,
        global_daily_usd=7 * CENT,
        per_role_daily_usd=dict.fromkeys(ENVELOPE_OF_ROLE, CENT),
    )
    amount = ModelSpendAuthorization(paid_daily_usd_authorized=7 * CENT, decided_on=DAY, decided_by="OWNER")
    return InMemoryBudgetLedger(policy, amount)


@pytest.mark.parametrize(("exhausted", "other"), [("LAB", "TRADERS"), ("TRADERS", "LAB")])
def test_an_exhausted_envelope_refuses_while_the_other_still_reserves(exhausted: str, other: str) -> None:
    book = _ledger()
    for role, envelope in ENVELOPE_OF_ROLE.items():
        if envelope == exhausted:
            assert book.reserve(uuid4(), BudgetScope(DAY, role), CENT) is None
            assert book.reserve(uuid4(), BudgetScope(DAY, role), CENT) is not None  # épuisée
    for role, envelope in ENVELOPE_OF_ROLE.items():
        if envelope == other:
            assert book.reserve(uuid4(), BudgetScope(DAY, role), CENT) is None  # intacte
