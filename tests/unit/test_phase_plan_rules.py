"""Règles pures du plan de phase (ADR 0049 et ses amendements 1 et 2) : enregistrement sur les plans déjà enregistrés,
et jugement d'une entrée sur les faits lus au journal."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from tests.phase_plan_support import (
    END,
    SECOND_PLAN_ID,
    START,
    caps,
    next_version,
    plan,
    rank,
    recette_mandate,
    second_phase,
)
from traderia.control.phase_plan import (
    CampaignReading,
    CapFindings,
    EntryRequest,
    EntryVerdict,
    PhaseCounts,
    PhaseJournal,
    entry_verdict,
    plan_registration_refusals,
    request_cap_refusals,
)
from traderia.core.contracts import Mandate, OrderType, RecettePhasePlan, Side, TradingMode

pytestmark = pytest.mark.unit

IN_RANK_1 = START + timedelta(hours=1, minutes=10)
CAMPAIGN_END = START + timedelta(days=14)


def register(
    candidate: RecettePhasePlan,
    registered: Sequence[RecettePhasePlan] = (),
    *,
    mandate: Mandate | None = None,
    now: datetime = START,
    reading: CampaignReading | None = None,
) -> tuple[str, ...]:
    return plan_registration_refusals(
        candidate, registered, mandate=mandate or recette_mandate(), now=now, open_campaign=reading
    )


def assert_refused(refusals: tuple[str, ...], match: str) -> None:
    assert any(match in refusal for refusal in refusals), refusals


# --- enregistrement -----------------------------------------------------------------------------------------------


def test_the_first_plan_of_a_campaign_is_registered() -> None:
    assert register(plan()) == ()


@pytest.mark.parametrize(
    ("over", "mandate", "match"),
    [
        ({"mandate_id": "m2-demo"}, recette_mandate(), "version du mandat en vigueur"),
        ({"mandate_version": 2}, recette_mandate(), "version du mandat en vigueur"),
        ({"account_ref": "xm-demo-b"}, recette_mandate(), "compte du mandat"),
        ({}, recette_mandate(allowed_symbols=("XAUUSD",)), "symbole"),
        ({}, recette_mandate(None), "sans budget total"),
        ({}, recette_mandate("59"), "au-dessus du budget total"),
    ],
)
def test_the_plan_is_bound_to_the_mandate_in_force(over: dict[str, Any], mandate: Mandate, match: str) -> None:
    assert_refused(register(plan(**over), mandate=mandate), match)


def test_a_campaign_starts_with_version_1_and_no_previous_phase() -> None:
    assert_refused(register(plan(previous_phase_id="phase-0")), "première phase")
    assert_refused(register(plan(version=2, supersedes_version=1)), "première phase")


def test_a_phase_takes_only_its_next_tightening_version() -> None:
    first = plan()
    assert register(next_version(first, phase_loss_budget_usd=Decimal("20")), [first]) == ()
    assert_refused(register(next_version(first, phase_loss_budget_usd=Decimal("31")), [first]), "resserrer")
    assert_refused(register(plan(version=3, supersedes_version=2), [first]), "version attendue : 2")
    assert_refused(register(first, [first]), "version attendue : 2")


def test_a_plan_id_belongs_to_one_phase() -> None:
    first = plan()
    assert_refused(register(second_phase(first, plan_id=first.plan_id), [first]), "plan_id")


def test_the_next_phase_follows_the_last_one() -> None:
    first = plan()
    assert register(second_phase(first), [first]) == ()
    assert_refused(register(second_phase(first, previous_phase_id="phase-9"), [first]), "phase précédente")
    assert_refused(register(second_phase(first, previous_phase_id=None), [first]), "phase précédente")
    window = rank(1, window_start=END, window_end=END + timedelta(minutes=30))
    early = second_phase(first, valid_from=END - timedelta(seconds=1), ranks=(window,))
    assert_refused(register(early, [first]), "chevauchent")
    later = second_phase(first, version=2, supersedes_version=1)
    assert_refused(register(later, [first]), "version 1")
    raised = second_phase(first, caps=caps(TRADE_REQUESTS__CAMPAIGN=1001))
    assert_refused(register(raised, [first]), "relève")


def test_a_followed_phase_takes_no_more_version() -> None:
    first = plan()
    second = second_phase(first)
    assert_refused(register(next_version(first), [first, second]), "déjà suivie")
    assert register(next_version(second), [first, second]) == ()


def test_no_plan_ends_after_the_campaign() -> None:
    first = plan()
    late_start = CAMPAIGN_END - timedelta(days=2)
    late = second_phase(
        first,
        valid_from=late_start,
        valid_until=CAMPAIGN_END + timedelta(days=1),
        ranks=(rank(1, window_start=late_start, window_end=late_start + timedelta(minutes=30)),),
    )
    assert_refused(register(late, [first]), "durée de la campagne")


def campaign_b(start: datetime, **over: Any) -> RecettePhasePlan:
    fields: dict[str, Any] = dict(
        plan_id="0199a000-0000-7000-8000-0000000000b1",
        campaign_id="recette-b",
        valid_from=start,
        valid_until=start + timedelta(days=3),
        issued_at=start - timedelta(hours=1),
        ranks=(rank(1, window_start=start, window_end=start + timedelta(minutes=30)),),
    )
    fields.update(over)
    return plan(**fields)


def test_one_open_campaign_per_account_until_its_end_date() -> None:
    first = plan()
    before = CAMPAIGN_END - timedelta(seconds=1)
    assert_refused(register(campaign_b(before), [first], now=before), "n'est pas close")
    assert register(campaign_b(CAMPAIGN_END), [first], now=CAMPAIGN_END) == ()


def test_a_lowered_duration_does_not_close_the_campaign_earlier() -> None:
    first = plan()
    shorter = next_version(first, max_campaign_calendar_days=5)
    now = START + timedelta(days=6)
    assert_refused(register(campaign_b(now), [first, shorter], now=now), "n'est pas close")


def test_a_campaign_without_any_request_does_not_block_the_next_one() -> None:
    first = plan()
    now = START + timedelta(days=1)
    empty = CampaignReading(campaign_id="recette-a", requests=0)
    assert register(campaign_b(now), [first], now=now, reading=empty) == ()


@pytest.mark.parametrize(
    "reading",
    [
        None,
        CampaignReading(campaign_id="recette-a", requests=1),
        CampaignReading(campaign_id="recette-b", requests=0),
    ],
)
def test_only_a_proven_empty_campaign_is_replaced(reading: CampaignReading | None) -> None:
    first = plan()
    now = START + timedelta(days=1)
    assert_refused(register(campaign_b(now), [first], now=now, reading=reading), "n'est pas close")


def test_a_replaced_campaign_is_closed_for_good() -> None:
    first = plan()
    replacement = campaign_b(START + timedelta(days=1))
    registered = [first, replacement]
    assert_refused(register(next_version(first), registered), "remplacée")
    assert_refused(register(second_phase(first), registered), "remplacée")


def test_a_closed_campaign_takes_no_more_plan() -> None:
    first = plan()
    assert_refused(register(next_version(first), [first], now=CAMPAIGN_END), "close")


def test_a_next_phase_cannot_drop_a_campaign_cap() -> None:
    first = plan(caps=caps(OPENS__CAMPAIGN=100))
    assert_refused(register(second_phase(first), [first]), "relève")


def test_a_second_version_1_of_the_same_phase_is_refused() -> None:
    first = plan()
    other = plan(plan_id=SECOND_PLAN_ID, caps=caps(TRADE_REQUESTS__CAMPAIGN=2000))
    refusals = register(other, [first])
    assert_refused(refusals, "version attendue : 2")
    assert_refused(refusals, "resserrer")


def test_a_duration_lowered_by_the_next_phase_does_not_close_earlier() -> None:
    first = plan()
    second = second_phase(first, max_campaign_calendar_days=8)
    assert register(second, [first]) == ()
    now = START + timedelta(days=9)
    assert_refused(register(campaign_b(now), [first, second], now=now), "n'est pas close")


def test_a_real_mode_mandate_neither_registers_nor_admits() -> None:
    real_mode = recette_mandate(mode=TradingMode.REAL)  # compte de démo : aucun compte réel n'est visé
    assert_refused(register(plan(), mandate=real_mode), "pas un mandat de démo")
    assert_no_entry(judge(mandate=real_mode), "autre mandat")


# --- usage --------------------------------------------------------------------------------------------------------


def request(**over: Any) -> EntryRequest:
    base: dict[str, Any] = dict(
        account_ref="xm-demo-a",
        symbol="EURUSD",
        side=Side.BUY,
        order_type=OrderType.MARKET,
        reference_price=Decimal("1.10000"),
        point=Decimal("0.00001"),
        stop_loss=Decimal("1.09950"),  # 50 points sous le prix
        take_profit=Decimal("1.10500"),  # 500 points au-dessus
        volume_lots=Decimal("0.01"),
        symbol_min_lots=Decimal("0.01"),
        stop_loss_usd=Decimal("2"),
    )
    base.update(over)
    return EntryRequest(**base)


def journal(**over: Any) -> PhaseJournal:
    base: dict[str, Any] = dict(
        phase=PhaseCounts(),
        campaign=PhaseCounts(),
        consumed_ranks=frozenset(),
        phase_loss_usd=Decimal("0"),
        campaign_loss_usd=Decimal("0"),
        open_positions=0,
        phase_trading_days=1,
        ceilings_posted=frozenset(),
    )
    base.update(over)
    return PhaseJournal(**base)


def judge(
    candidate: RecettePhasePlan | None = None,
    entry: EntryRequest | None = None,
    facts: PhaseJournal | None = None,
    *,
    registered: Sequence[RecettePhasePlan] | None = None,
    mandate: Mandate | None = None,
    now: datetime = IN_RANK_1,
) -> EntryVerdict:
    candidate = candidate or plan()
    return entry_verdict(
        candidate,
        entry or request(),
        facts or journal(),
        mandate=mandate or recette_mandate(),
        registered=[candidate] if registered is None else registered,
        now=now,
    )


def test_an_entry_on_an_open_rank_is_admitted() -> None:
    verdict = judge()
    assert (verdict.rank, verdict.refusals, verdict.ceilings, verdict.admitted) == (1, (), frozenset(), True)
    assert judge(now=START + timedelta(hours=2)).rank == 2  # bornes de la fenêtre comprises


def assert_no_entry(verdict: EntryVerdict, match: str) -> None:
    assert not verdict.admitted and verdict.rank is None
    assert_refused(verdict.refusals, match)


@pytest.mark.parametrize(
    "over",
    [
        {"symbol": "GBPUSD"},
        {"side": Side.SELL},
        {"order_type": OrderType.LIMIT},
        {"stop_loss": Decimal("1.09949")},  # un point trop loin
        {"stop_loss": Decimal("1.09956")},  # un point sous la tolérance
        {"stop_loss": Decimal("1.10050")},  # du mauvais côté
        {"take_profit": None},
        {"take_profit": Decimal("1.10501")},
        {"take_profit": Decimal("1.10494")},
        {"reference_price": Decimal("1.10001")},  # le prix a bougé : 51 points de stop
        {"volume_lots": Decimal("0.02"), "symbol_min_lots": Decimal("0.02")},
    ],
)
def test_an_intent_that_differs_from_the_rank_is_refused(over: dict[str, Any]) -> None:
    assert_no_entry(judge(entry=request(**over)), "aucun rang")


@pytest.mark.parametrize(
    "over",
    [
        {"stop_loss": Decimal("1.09955")},  # 45 points : la plus courte admise
        {"take_profit": Decimal("1.10495")},
        {"reference_price": Decimal("1.09998"), "take_profit": Decimal("1.10496")},  # le prix a un peu bougé
    ],
)
def test_a_distance_within_the_tolerance_is_admitted(over: dict[str, Any]) -> None:
    assert judge(entry=request(**over)).rank == 1


@pytest.mark.parametrize(
    ("stop", "target", "admitted"),
    [
        ("1.10050", "1.09500", True),
        ("1.10045", "1.09505", True),
        ("1.10051", "1.09500", False),
        ("1.09950", "1.10500", False),  # les niveaux d'un achat
    ],
)
def test_a_sell_measures_its_distances_from_the_bid(stop: str, target: str, admitted: bool) -> None:
    sell = plan(ranks=(rank(1, side=Side.SELL),))
    entry = request(side=Side.SELL, stop_loss=Decimal(stop), take_profit=Decimal(target))
    assert judge(sell, entry).admitted is admitted


def test_a_rank_without_target_refuses_an_order_with_one() -> None:
    bare = plan(ranks=(rank(1, target_distance_points=None),))
    assert judge(bare, request(take_profit=None)).rank == 1
    assert_no_entry(judge(bare), "aucun rang")


@pytest.mark.parametrize("over", [{"point": Decimal("0")}, {"reference_price": Decimal("0")}])
def test_a_missing_reference_price_admits_nothing(over: dict[str, Any]) -> None:
    assert_no_entry(judge(entry=request(**over)), "prix de référence")


@pytest.mark.parametrize(
    ("over", "match"),
    [
        ({"close_after_seconds": 120}, "fermeture après une durée"),
        ({"tightened_stop_distance_points": 30}, "stop resserré"),
    ],
)
def test_a_planned_exit_is_refused_at_registration_and_at_use(over: dict[str, Any], match: str) -> None:
    signed = plan(ranks=(rank(1, **over),))
    assert_refused(register(signed), match)
    assert_no_entry(judge(signed), match)


def test_an_entry_outside_the_signed_window_is_refused() -> None:
    assert_no_entry(judge(now=START + timedelta(hours=1, minutes=31)), "aucun rang")


def test_the_volume_is_the_symbol_minimum() -> None:
    assert_no_entry(judge(entry=request(symbol_min_lots=Decimal("0.02"))), "taille")


def test_a_consumed_rank_is_refused() -> None:
    assert_no_entry(judge(facts=journal(consumed_ranks=frozenset({1}))), "déjà consommé")


@pytest.mark.parametrize("loss", [Decimal("3.01"), Decimal("0")])
def test_the_loss_at_stop_stays_within_the_rank(loss: Decimal) -> None:
    assert_no_entry(judge(entry=request(stop_loss_usd=loss)), "perte au stop")


def test_a_superseded_version_admits_nothing() -> None:
    first = plan()
    newer = next_version(first, ranks=(rank(2),))
    assert_no_entry(judge(first, registered=[first, newer]), "en vigueur")
    assert_no_entry(judge(first, registered=[]), "en vigueur")


def test_a_replaced_campaign_admits_nothing() -> None:
    first = plan()
    replacement = campaign_b(START + timedelta(days=1))
    assert_no_entry(judge(first, registered=[first, replacement]), "remplacée")


@pytest.mark.parametrize("now", [START - timedelta(seconds=1), END])
def test_no_entry_outside_the_validity(now: datetime) -> None:
    assert_no_entry(judge(now=now), "validité")


@pytest.mark.parametrize(
    ("mandate", "match"),
    [
        (recette_mandate(mandate_id="m2-demo"), "autre mandat"),
        (recette_mandate("59"), "au-dessus du budget total"),
        (recette_mandate(None), "sans budget total"),
        (recette_mandate(account_refs=("xm-demo-b",)), "compte"),
    ],
)
def test_the_mandate_in_force_is_checked_at_each_use(mandate: Mandate, match: str) -> None:
    assert_no_entry(judge(mandate=mandate), match)


def test_a_newer_mandate_version_keeps_the_plan() -> None:
    assert judge(mandate=recette_mandate(version=2, supersedes_version=1)).admitted


def test_the_account_of_the_order_is_the_plan_account() -> None:
    assert_no_entry(judge(entry=request(account_ref="xm-demo-b")), "compte")


def test_a_simulated_plan_never_admits_an_order_of_a_demo_account() -> None:
    simulated = plan(account_ref="sim-s01")
    session = recette_mandate(account_refs=("sim-s01",))
    assert judge(simulated, request(account_ref="sim-s01"), mandate=session).admitted
    assert_no_entry(judge(simulated, request(), mandate=session), "compte de l'ordre")
    assert_no_entry(judge(simulated, request()), "compte du plan")
    assert_refused(register(simulated), "compte du mandat")


@pytest.mark.parametrize(
    ("over", "match"),
    [
        ({"open_positions": 1}, "position"),
        ({"ceilings_posted": frozenset({"PHASE"})}, "PHASE_CEILING, PHASE"),
        ({"ceilings_posted": frozenset({"CAMPAIGN"})}, "PHASE_CEILING, CAMPAIGN"),
        ({"phase_trading_days": 4}, "durée de la phase"),
    ],
)
def test_the_phase_facts_can_stop_an_entry(over: dict[str, Any], match: str) -> None:
    assert_no_entry(judge(facts=journal(**over)), match)


@pytest.mark.parametrize(
    "counts",
    [
        PhaseCounts(requests=28),  # 28 + 1 + réserve 2 > 30
        PhaseCounts(open_attempts=18),
        PhaseCounts(opens=11, unknown_opens=1),
        PhaseCounts(acceptance_orders=24, unknown_acceptance_orders=1),
    ],
)
def test_a_phase_cap_refuses_and_stops_the_phase(counts: PhaseCounts) -> None:
    verdict = judge(facts=journal(phase=counts, campaign=counts))
    assert not verdict.admitted
    assert verdict.ceilings == {"PHASE"}


@pytest.mark.parametrize(
    ("phase", "campaign", "scopes"),
    [
        (PhaseCounts(requests=28), PhaseCounts(), {"PHASE"}),
        (PhaseCounts(), PhaseCounts(requests=998), {"CAMPAIGN"}),
        (PhaseCounts(open_attempts=18), PhaseCounts(open_attempts=450), {"PHASE", "CAMPAIGN"}),
    ],
    ids=["phase", "campaign", "both"],
)
def test_the_verdict_names_each_scope_to_stop(phase: PhaseCounts, campaign: PhaseCounts, scopes: set[str]) -> None:
    assert judge(facts=journal(phase=phase, campaign=campaign)).ceilings == scopes


def test_one_below_each_cap_still_passes() -> None:
    counts = PhaseCounts(requests=27, open_attempts=17, opens=11, acceptance_orders=24)
    assert judge(facts=journal(phase=counts, campaign=counts)).admitted


def test_the_campaign_cap_counts_the_earlier_phases() -> None:
    first = plan()
    second = second_phase(first)
    facts = journal(campaign=PhaseCounts(requests=998))
    verdict = judge(second, facts=facts, registered=[first, second], now=END + timedelta(minutes=10))
    assert not verdict.admitted
    assert verdict.ceilings == {"CAMPAIGN"}


def test_an_entry_that_would_exceed_the_budget_is_refused_without_ceiling() -> None:
    verdict = judge(facts=journal(phase_loss_usd=Decimal("29"), campaign_loss_usd=Decimal("29")))
    assert (verdict.admitted, verdict.ceilings) == (False, frozenset())
    assert judge(facts=journal(phase_loss_usd=Decimal("28"), campaign_loss_usd=Decimal("28"))).admitted
    verdict = judge(facts=journal(campaign_loss_usd=Decimal("59")))
    assert (verdict.admitted, verdict.ceilings) == (False, frozenset())


@pytest.mark.parametrize(
    ("over", "scopes"),
    [
        ({"phase_loss_usd": Decimal("30")}, {"PHASE"}),
        ({"campaign_loss_usd": Decimal("60")}, {"CAMPAIGN"}),
        ({"phase_loss_usd": Decimal("30"), "campaign_loss_usd": Decimal("60")}, {"PHASE", "CAMPAIGN"}),
    ],
    ids=["phase", "campaign", "both"],
)
def test_a_reached_budget_stops_its_scope(over: dict[str, Any], scopes: set[str]) -> None:
    verdict = judge(facts=journal(**over))
    assert not verdict.admitted
    assert verdict.ceilings == scopes


def test_a_campaign_stop_is_never_lifted_by_a_later_gain() -> None:
    first = plan()
    second = second_phase(first)
    stopped = judge(facts=journal(campaign_loss_usd=Decimal("60")))  # position ouverte, perte au stop comprise
    assert stopped.ceilings == {"CAMPAIGN"}
    # la position se ferme ensuite en gain : la perte retombe sous le budget, l'arrêt enregistré reste
    later: dict[str, Any] = dict(registered=[first, second], now=END + timedelta(minutes=10))
    recovered = journal(campaign_loss_usd=Decimal("10"), ceilings_posted=stopped.ceilings)
    assert_no_entry(judge(second, facts=recovered, **later), "PHASE_CEILING, CAMPAIGN")
    # sans l'arrêt enregistré, l'entrée passerait : il ne se recalcule pas, il se relit
    assert judge(second, facts=journal(campaign_loss_usd=Decimal("10")), **later).admitted


def test_a_change_that_keeps_exposure_counts_against_the_request_cap() -> None:
    counts = PhaseCounts(requests=28)
    assert request_cap_refusals(plan(), journal(phase=counts, campaign=counts)).ceilings == {"PHASE"}
    below = journal(phase=replace(counts, requests=27))
    assert request_cap_refusals(plan(), below) == CapFindings((), frozenset())
