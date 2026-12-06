"""Contrôle du budget global de perte du réel (jalon 1.1, étape 6 ; ADR 0030). Sans IA, persistant, échec fermé.
Le mode réel reste verrouillé : toute vérification d'entrée réelle lève ``RealTradingLockedError`` en premier."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.factories import NOW
from tests.pg_support import Streams
from traderia.control.global_budget import (
    GlobalBudgetTracker,
    GlobalBudgetUnavailableError,
    LossConsumptionDecreaseError,
    entry_refusals,
)
from traderia.control.registry import global_budget_registry
from traderia.core.contracts import GlobalLossBudget, MandateLossConsumption
from traderia.core.safety import RealTradingLockedError
from traderia.core.signing import seal

OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key()}
DAY = timedelta(hours=24)
BUDGET = "owner-real"


def budget(version: int, total: int) -> GlobalLossBudget:
    return GlobalLossBudget(
        budget_id=BUDGET,
        version=version,
        supersedes_version=version - 1 if version > 1 else None,
        issued_at=NOW - timedelta(days=1),
        valid_from=NOW,
        total_usd=Decimal(total),
    )


def tracker(streams: Streams) -> GlobalBudgetTracker:
    """Rouvert à chaque appel : chaque appel simule un redémarrage du service."""
    return GlobalBudgetTracker(streams("consumption"), global_budget_registry(streams("registry-budgets")))


def sign_budget(streams: Streams, version: int, total: int, now: datetime) -> None:
    global_budget_registry(streams("registry-budgets")).register(
        seal(budget(version, total), OWNER, "owner-2026", NOW), KEYS, now=now
    )


def loss(mandate_id: str, consumed: str, account: str = "xm-real-a", **kw: object) -> MandateLossConsumption:
    return MandateLossConsumption.model_validate(
        {"mandate_id": mandate_id, "account_ref": account, "loss_budget_consumed": consumed, "active": True, **kw}
    )


def test_missing_budget_fails_closed(streams: Streams) -> None:
    with pytest.raises(GlobalBudgetUnavailableError):
        tracker(streams).state(BUDGET, NOW)
    sign_budget(streams, 1, 100, NOW)  # enregistré mais pas encore en vigueur (délai de 24 heures)
    with pytest.raises(GlobalBudgetUnavailableError):
        tracker(streams).state(BUDGET, NOW + timedelta(hours=1))


def test_consumption_is_summed_across_mandates_and_survives_restart(streams: Streams) -> None:
    sign_budget(streams, 1, 100, NOW)
    t = NOW + DAY
    tr = tracker(streams)
    tr.record(BUDGET, loss("m-a", "30"), now=t)
    tr.record(BUDGET, loss("m-b", "25", account="xm-real-b", active=False), now=t)  # mandat clos : toujours compté
    tr.record(BUDGET, loss("m-a", "40"), now=t + timedelta(minutes=1))
    state = tracker(streams).state(BUDGET, t + timedelta(minutes=2))  # redémarrage
    assert state.consumed == Decimal("65") and state.remaining == Decimal("35")
    assert not state.entries_locked


def test_a_mandate_loss_never_decreases(streams: Streams) -> None:
    sign_budget(streams, 1, 100, NOW)
    tr = tracker(streams)
    tr.record(BUDGET, loss("m-a", "30"), now=NOW + DAY)
    with pytest.raises(LossConsumptionDecreaseError):
        tr.record(BUDGET, loss("m-a", "10"), now=NOW + DAY + timedelta(minutes=1))


def test_reaching_the_cap_latches_and_only_a_later_increase_lifts_it(streams: Streams) -> None:
    sign_budget(streams, 1, 100, NOW)
    t = NOW + DAY
    tr = tracker(streams)
    tr.record(BUDGET, loss("m-a", "100"), now=t)
    assert tracker(streams).state(BUDGET, t).exhausted_at == t  # verrou persistant
    sign_budget(streams, 2, 90, t + timedelta(hours=1))  # baisse : immédiate, ne lève rien
    assert tracker(streams).state(BUDGET, t + timedelta(hours=2)).entries_locked
    sign_budget(streams, 3, 150, t + timedelta(hours=3))  # hausse : 24 heures de délai
    assert tracker(streams).state(BUDGET, t + timedelta(hours=4)).entries_locked
    lifted = tracker(streams).state(BUDGET, t + timedelta(hours=3) + DAY)
    assert not lifted.entries_locked and lifted.remaining == Decimal("50")


def test_lowering_the_cap_below_consumption_latches(streams: Streams) -> None:
    sign_budget(streams, 1, 100, NOW)
    t = NOW + DAY
    tr = tracker(streams)
    tr.record(BUDGET, loss("m-a", "60"), now=t)
    sign_budget(streams, 2, 50, t + timedelta(hours=1))
    state = tr.state(BUDGET, t + timedelta(hours=1))
    assert state.entries_locked and state.exhausted_at == t + timedelta(hours=1)


def test_entry_refusals_are_pure_and_conservative(streams: Streams) -> None:
    sign_budget(streams, 1, 100, NOW)
    t = NOW + DAY
    tr = tracker(streams)
    tr.record(BUDGET, loss("m-a", "70", open_risk="20"), now=t)
    state = tr.state(BUDGET, t)
    assert entry_refusals(state, new_risk=Decimal("10")) == ()
    assert entry_refusals(state, new_risk=Decimal("10.01"))  # marge si tous les stops étaient touchés
    tr.record(BUDGET, loss("m-a", "100"), now=t + timedelta(minutes=1))
    assert entry_refusals(tr.state(BUDGET, t + timedelta(minutes=1)), new_risk=Decimal("0.01"))


def test_real_entry_check_hits_the_real_lock_first(streams: Streams) -> None:
    sign_budget(streams, 1, 100, NOW)
    with pytest.raises(RealTradingLockedError):
        tracker(streams).check_real_entry(BUDGET, mandates=(), new_risk=Decimal("1"), now=NOW + DAY)


def test_loss_recorded_before_the_budget_takes_effect_is_kept_and_counted(streams: Streams) -> None:
    sign_budget(streams, 1, 100, NOW)  # en vigueur à NOW + 24 h
    tr = tracker(streams)
    tr.record(BUDGET, loss("m-a", "120"), now=NOW + timedelta(hours=1))  # aucune perte constatée n'est perdue
    state = tr.state(BUDGET, NOW + DAY)
    assert state.consumed == Decimal("120") and state.entries_locked
