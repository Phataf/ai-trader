"""Contrat du plan de phase de recette (ADR 0049 et ses amendements 1 et 2) : refus à la validation, resserrement,
document signé et applicabilité."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError

from tests.factories import NOW
from tests.phase_plan_support import END, START, caps, next_version, plan, rank, second_phase
from traderia.config.signed import DocumentRefusedError, check_applicable, verify_document
from traderia.core.contracts import (
    FROZEN_V1,
    KNOWN_SIGNED_VERSIONS,
    OrderType,
    RecetteCap,
    RecettePhasePlan,
    RecetteRank,
    SignedEnvelope,
    campaign_change_is_tightening,
    campaign_end,
    phase_plan_change_is_tightening,
    unsupported_exit_refusals,
)
from traderia.core.contracts.documents import SIGNER_ROLE_BY_DOC_TYPE
from traderia.core.provenance import EnvironmentKind
from traderia.core.signing import seal

pytestmark = pytest.mark.contract


def refused(match: str, **over: Any) -> None:
    with pytest.raises(ValidationError, match=match):
        plan(**over)


def test_a_complete_plan_is_accepted() -> None:
    accepted = plan()
    assert accepted.max_positions == 1
    assert [r.rank for r in accepted.ranks] == [1, 2]
    assert campaign_end(accepted) == START + timedelta(days=14)


def test_only_demo_accounts_and_the_demo_mode() -> None:
    refused("compte réel", account_ref="xm-real-a")
    refused("mode", mode="REAL")


@pytest.mark.parametrize(
    ("over", "match"),
    [
        ({"valid_until": START}, "valid_until doit suivre"),
        ({"issued_at": END + timedelta(seconds=1)}, "émis après sa fin"),
        ({"valid_until": START + timedelta(days=15)}, "durée maximale de la campagne"),
        ({"max_phase_trading_days": 15}, "jours de trading"),
        ({"version": 2}, "version 1"),
        ({"supersedes_version": 1}, "version 1"),
        ({"version": 3, "supersedes_version": 1}, "précédente"),
    ],
)
def test_time_and_version_refusals(over: dict[str, Any], match: str) -> None:
    refused(match, **over)


@pytest.mark.parametrize(
    ("limits", "match"),
    [
        ({"TRADE_REQUESTS__CAMPAIGN": 0}, "TRADE_REQUESTS de portée CAMPAIGN"),
        ({"OPEN_ATTEMPTS__CAMPAIGN": 0}, "OPEN_ATTEMPTS de portée CAMPAIGN"),
        ({"OPENS__PHASE": 0}, "plafond OPENS absent"),
        ({"ACCEPTANCE_ORDERS__PHASE": 0}, "plafond ACCEPTANCE_ORDERS absent"),
        ({"TRADE_REQUESTS__PHASE": 1001}, "phase dépasse celui de la campagne"),
        ({"OPENS__PHASE": 19}, "OPENS dépasse OPEN_ATTEMPTS"),
        ({"OPEN_ATTEMPTS__PHASE": 31}, "OPEN_ATTEMPTS dépasse TRADE_REQUESTS"),
        ({"ACCEPTANCE_ORDERS__PHASE": 31}, "ACCEPTANCE_ORDERS dépasse TRADE_REQUESTS"),
        # inversés à la portée de campagne, cachés par les plafonds de phase (relecture C3)
        ({"OPENS__CAMPAIGN": 500}, "CAMPAIGN incohérents : OPENS dépasse OPEN_ATTEMPTS"),
        ({"ACCEPTANCE_ORDERS__CAMPAIGN": 1001}, "CAMPAIGN incohérents : ACCEPTANCE_ORDERS"),
    ],
)
def test_cap_refusals(limits: dict[str, int], match: str) -> None:
    refused(match, caps=caps(**limits))


def test_caps_are_sorted_and_unique() -> None:
    ordered = caps()
    refused("triés par mesure puis portée", caps=tuple(reversed(ordered)))
    refused("triés par mesure puis portée", caps=(ordered[0], *ordered))


def test_reserve_and_rank_count_stay_under_the_effective_limits() -> None:
    refused("réserve de fermeture", closing_reserve_requests=30)
    refused("plus de rangs", caps=caps(OPEN_ATTEMPTS__PHASE=1, OPENS__PHASE=1))


def test_budget_refusals() -> None:
    refused("budget de la campagne", campaign_loss_budget_usd=Decimal("29"))
    refused("au-dessus du budget de phase", ranks=(rank(1, estimated_stop_risk_usd=Decimal("31")),))


@pytest.mark.parametrize(
    ("ranks", "match"),
    [
        ((rank(2),), "numérotés de 1 à n"),
        ((rank(2), rank(1)), "numérotés de 1 à n"),
        ((rank(1, window_end=START + timedelta(hours=1)),), "fenêtre vide ou inversée"),
        ((rank(1, window_start=START - timedelta(seconds=1)),), "hors de la validité"),
        ((rank(1, window_end=END + timedelta(seconds=1)),), "hors de la validité"),
        ((rank(1, distance_tolerance_points=50),), "tolérance atteint"),
        ((rank(1, target_distance_points=5),), "tolérance atteint"),
        ((rank(1, tightened_stop_distance_points=50),), "pas plus proche"),
        ((rank(1), rank(2, window_start=START + timedelta(hours=1, minutes=30))), "fenêtres partagées"),
        (
            (rank(1), rank(2, window_start=START + timedelta(hours=1, minutes=30), stop_distance_points=80)),
            "fenêtres partagées",
        ),
    ],
)
def test_rank_refusals(ranks: tuple[dict[str, Any], ...], match: str) -> None:
    refused(match, ranks=ranks)


@pytest.mark.parametrize(
    "over",
    [
        {"distance_tolerance_points": 0},
        {"stop_distance_points": 0},
        {"target_distance_points": 0},
        {"close_after_seconds": 0},
        {"tightened_stop_distance_points": 0},
        {"stop_loss": Decimal("1.0500")},  # un rang ne signe aucun prix
    ],
)
def test_a_rank_signs_positive_distances_and_no_price(over: dict[str, Any]) -> None:
    refused("ranks", ranks=(rank(1, **over),))


def test_two_sides_may_share_a_window() -> None:
    other = rank(2, side="SELL", window_start=START + timedelta(hours=1), window_end=START + timedelta(hours=2))
    assert len(plan(ranks=(rank(1), other)).ranks) == 2


@pytest.mark.parametrize("horizon", ["SWING", "POSITION", None])
def test_the_plan_names_a_scalp_or_intraday_horizon(horizon: str | None) -> None:
    refused("horizon", horizon=horizon)


def test_a_next_phase_may_change_the_horizon() -> None:
    first = plan()
    assert campaign_change_is_tightening(first, second_phase(first, horizon="INTRADAY"))


@pytest.mark.parametrize(
    ("over", "match"),
    [
        ({"close_after_seconds": 120}, "fermeture après une durée"),
        ({"tightened_stop_distance_points": 30}, "stop resserré"),
    ],
)
def test_a_planned_exit_is_a_valid_field_but_never_applicable(over: dict[str, Any], match: str) -> None:
    signed = plan(ranks=(rank(1, **over),))
    assert [match in refusal for refusal in unsupported_exit_refusals(signed)] == [True]
    with pytest.raises(DocumentRefusedError, match=match):
        check_applicable(signed, NOW)
    assert unsupported_exit_refusals(plan()) == []


def test_identical_ranks_may_follow_each_other_without_overlap() -> None:
    later = rank(2, window_start=START + timedelta(hours=1, minutes=31), window_end=START + timedelta(hours=2))
    assert len(plan(ranks=(rank(1), later)).ranks) == 2


def test_a_later_version_may_skip_numbers_but_never_reorder() -> None:
    assert plan(version=2, supersedes_version=1, ranks=(rank(2), rank(5))).ranks[0].rank == 2
    refused("strictement croissants", version=2, supersedes_version=1, ranks=(rank(5), rank(2)))


def test_only_market_ranks_are_admitted() -> None:
    refused("order_type", ranks=(rank(1, order_type=OrderType.LIMIT),))


def test_a_note_is_never_blank() -> None:
    assert plan(ranks=(rank(1, note="essai"),)).ranks[0].note == "essai"
    refused("note", ranks=(rank(1, note="   "),))


# --- resserrement -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "over",
    [
        {},
        {"caps": caps(TRADE_REQUESTS__PHASE=29)},
        {"caps": caps(OPENS__CAMPAIGN=100)},  # un plafond ajouté resserre
        {"phase_loss_budget_usd": Decimal("20")},
        {"campaign_loss_budget_usd": Decimal("50")},
        {"closing_reserve_requests": 3},
        {"ranks": (rank(2),)},
        {"valid_until": END - timedelta(hours=1)},
        {"max_phase_trading_days": 2},
        {"max_campaign_calendar_days": 13},
    ],
)
def test_a_version_may_only_tighten(over: dict[str, Any]) -> None:
    first = plan()
    assert phase_plan_change_is_tightening(first, next_version(first, **over))


@pytest.mark.parametrize(
    "over",
    [
        {"caps": caps(TRADE_REQUESTS__PHASE=31)},
        {"caps": caps(TRADE_REQUESTS__PHASE=0)},  # plafond retiré
        {"phase_loss_budget_usd": Decimal("31")},
        {"campaign_loss_budget_usd": Decimal("61")},
        {"closing_reserve_requests": 1},
        {"ranks": (rank(1, estimated_stop_risk_usd=Decimal("4")),)},
        {"ranks": (rank(1, stop_distance_points=60),)},
        {"ranks": (rank(1, distance_tolerance_points=6),)},
        {"horizon": "INTRADAY"},
        {"ranks": (rank(1), rank(2), rank(3))},
        {"valid_until": END + timedelta(hours=1)},
        {"max_phase_trading_days": 4},
        {"max_campaign_calendar_days": 15},
        {"account_ref": "xm-demo-b"},
        {"campaign_id": "recette-b"},
        {"phase_id": "phase-9"},
        {"previous_phase_id": "phase-0"},
        {"mandate_id": "m2-demo"},
    ],
)
def test_any_loosening_is_not_a_tightening(over: dict[str, Any]) -> None:
    first = plan()
    assert not phase_plan_change_is_tightening(first, next_version(first, **over))


def test_a_lower_mandate_version_is_not_a_tightening() -> None:
    first = plan(mandate_version=2)
    assert not phase_plan_change_is_tightening(first, next_version(first, mandate_version=1))
    assert phase_plan_change_is_tightening(first, next_version(first, mandate_version=3))


class _ExtendedPlan(RecettePhasePlan):
    surprise: int = 0


def test_an_unclassified_field_is_never_a_tightening() -> None:
    first = plan()
    extended = _ExtendedPlan.model_validate(next_version(first).model_dump())
    assert not phase_plan_change_is_tightening(first, extended)
    assert not campaign_change_is_tightening(first, _ExtendedPlan.model_validate(second_phase(first).model_dump()))


@pytest.mark.parametrize(
    "over",
    [
        {},
        {"caps": caps(TRADE_REQUESTS__PHASE=40)},  # un plafond de phase est libre
        {"phase_loss_budget_usd": Decimal("40")},
        {"closing_reserve_requests": 3},
    ],
)
def test_a_next_phase_keeps_the_campaign_limits(over: dict[str, Any]) -> None:
    first = plan()
    assert campaign_change_is_tightening(first, second_phase(first, **over))


@pytest.mark.parametrize(
    "over",
    [
        {"caps": caps(TRADE_REQUESTS__CAMPAIGN=1001)},
        {"caps": caps(OPEN_ATTEMPTS__CAMPAIGN=451)},
        {"campaign_loss_budget_usd": Decimal("61")},
        {"max_campaign_calendar_days": 15},
        {"closing_reserve_requests": 1},
        {"account_ref": "xm-demo-b"},
        {"campaign_id": "recette-b"},
        {"mandate_id": "m2-demo"},
    ],
)
def test_a_next_phase_never_raises_a_campaign_limit(over: dict[str, Any]) -> None:
    first = plan()
    assert not campaign_change_is_tightening(first, second_phase(first, **over))


def test_a_next_phase_never_removes_a_campaign_cap() -> None:
    first = plan(caps=caps(OPENS__CAMPAIGN=100))
    assert not campaign_change_is_tightening(first, second_phase(first))


# --- document signé -----------------------------------------------------------------------------------------------


def test_the_plan_is_a_frozen_signed_document() -> None:
    assert RecettePhasePlan in FROZEN_V1 and RecettePhasePlan.CONTRACT_VERSION == 1
    assert RecetteCap not in FROZEN_V1 and RecetteRank not in FROZEN_V1  # imbriqués
    assert SIGNER_ROLE_BY_DOC_TYPE["RecettePhasePlan"] == "owner"
    assert KNOWN_SIGNED_VERSIONS["RecettePhasePlan"] == frozenset({1})


def test_the_owner_key_signs_and_the_document_reads_back() -> None:
    private = Ed25519PrivateKey.generate()
    envelope = seal(plan(), private, "owner-2026", NOW)
    assert isinstance(envelope, SignedEnvelope) and envelope.doc_type == "RecettePhasePlan"
    verified = verify_document(envelope, RecettePhasePlan, {"owner-2026": private.public_key()}, now=NOW)
    assert verified.document == plan()


def test_applicability_refuses_an_expired_plan_and_foreign_accounts() -> None:
    check_applicable(plan(), START - timedelta(hours=1))  # plan futur : admis, en attente
    with pytest.raises(DocumentRefusedError, match="expiré"):
        check_applicable(plan(), END)
    with pytest.raises(DocumentRefusedError, match="xm-demo"):
        check_applicable(plan(account_ref="sim-s01"), NOW)
    check_applicable(plan(account_ref="sim-s01"), NOW, environment=EnvironmentKind.SIMULATION)
    with pytest.raises(DocumentRefusedError, match="compte de session"):
        check_applicable(plan(), NOW, environment=EnvironmentKind.SIMULATION)
