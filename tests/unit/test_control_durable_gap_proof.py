"""Preuve reconstruite d'un trou de lectures : bornes défavorables de l'équité (blocage durable v2.1, § 3 et § 8).

La preuve ne mesure pas l'équité réelle pendant le trou : elle en démontre une borne qui ne peut pas être plus favorable
que la réalité. Une donnée insuffisante interdit de la déclarer concluante. Aucune preuve ne lève un blocage : la levée
d'un ``EVIDENCE_MISSING`` est un texte séparé, non codé (D6).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from traderia.control.durable.gap_proof import (
    H_XM_BAR_SPREAD_PROVEN,
    ConversionMinute,
    DealNature,
    GapDeal,
    GapEvidence,
    GapPosition,
    GapReason,
    GapStatus,
    GapWindow,
    LimitFloor,
    LossLockBasis,
    MinutePrice,
    PendingOrder,
    PendingOutcome,
    PriceSource,
    RolloverCharge,
    prove_gap,
)
from traderia.core.contracts.enums import DataOrigin, Side

T0 = datetime(2026, 12, 15, 10, 0, 0, tzinfo=UTC)
M0, M1, M2 = T0, T0 + timedelta(minutes=1), T0 + timedelta(minutes=2)
MINUTES = (M0, M1, M2)
LOT = Decimal(100000)
D = Decimal


def _prices(
    symbol: str = "EURUSD", bids: tuple[str, ...] = ("1.0990", "1.0980", "1.0985"), asks: tuple[str, ...] | None = None
) -> tuple[MinutePrice, ...]:
    asks = asks or tuple(str(D(b) + D("0.0002")) for b in bids)
    return tuple(
        MinutePrice(
            symbol=symbol,
            minute=minute,
            source=PriceSource.TICKS,
            bid_low=D(bid),
            ask_high=D(ask),
            data_origin=DataOrigin.SIMULATED,
        )
        for minute, bid, ask in zip(MINUTES, bids, asks, strict=True)
    )


def _buy(ticket: int = 11, **changes: object) -> GapPosition:
    position = GapPosition(
        ticket=ticket,
        symbol="EURUSD",
        side=Side.BUY,
        volume_lots=D("0.01"),
        contract_size=LOT,
        open_price=D("1.1000"),
        held_from=T0 - timedelta(hours=1),
        held_until=None,
        exit_commission=D("0.35"),
        swap_at_start=D(0),
        profit_in_account_currency=True,
    )
    return replace(position, **changes)  # type: ignore[arg-type]


def _evidence(**changes: object) -> GapEvidence:
    prices = _prices()
    evidence = GapEvidence(
        account_ref="xm-demo-a",
        window=GapWindow(
            first_missing_seq=41,
            last_missing_seq=44,
            started_at=T0 + timedelta(seconds=5),
            ended_at=M2 + timedelta(seconds=30),
        ),
        expected_origin=DataOrigin.SIMULATED,
        balance_start=D(100),
        balance_end=D(100),
        deals_first_read=(),
        deals_second_read=(),
        prices_first_read=prices,
        prices_second_read=prices,
        positions=(_buy(),),
        rollovers=(),
        conversions=(),
        closed_minutes=frozenset(),
        pending_orders=(),
        unknown_outcomes=0,
    )
    return replace(evidence, **changes)  # type: ignore[arg-type]


def _deals(*deals: GapDeal) -> dict[str, object]:
    return {"deals_first_read": deals, "deals_second_read": deals}


def _deal(ticket: int, at: datetime, amount: str, nature: DealNature = DealNature.TRADING_RESULT) -> GapDeal:
    return GapDeal(ticket=ticket, broker_time=at, amount=D(amount), nature=nature)


LIMITS = (LimitFloor(name="period", equity_floor=D(90)), LimitFloor(name="identity", equity_floor=D(50)))


# --- Bornes ----------------------------------------------------------------------------------------------------------


def test_a_buy_is_judged_at_the_lowest_bid_of_each_minute() -> None:
    proof = prove_gap(_evidence(), LIMITS)
    # pire minute : offre basse 1.0980 ; (1.0980 - 1.1000) x 0.01 x 100000 = -2.00 ; commission de sortie -0.35
    assert proof.status is GapStatus.WITHIN_LIMITS
    assert proof.worst_bound == D("97.65")
    assert proof.worst_minute == M1


def test_a_sell_is_judged_at_the_highest_ask_which_carries_the_widest_spread() -> None:
    sell = _buy(side=Side.SELL, open_price=D("1.0970"))
    asks = ("1.0975", "1.0990", "1.0980")  # le plus haut de la demande, écart le plus large compris
    proof = prove_gap(_evidence(positions=(sell,), **_prices_pair(asks=asks)), LIMITS)
    # (1.0970 - 1.0990) x 1000 = -2.00 ; -0.35
    assert proof.worst_bound == D("97.65")
    assert proof.worst_minute == M1


def _prices_pair(**kwargs: object) -> dict[str, object]:
    prices = _prices(**kwargs)  # type: ignore[arg-type]
    return {"prices_first_read": prices, "prices_second_read": prices}


def test_the_server_stop_is_never_assumed_to_have_limited_the_loss() -> None:
    # stop à 1.0990, franchi sans transaction lue : la perte est jugée au prix, pas au stop
    proof = prove_gap(_evidence(**_prices_pair(bids=("1.0990", "1.0900", "1.0950"))), LIMITS)
    assert proof.worst_bound == D("100") - D("10.00") - D("0.35")
    assert proof.status is GapStatus.LIMIT_TOUCHED
    assert proof.touched_limits == ("period",)
    assert proof.loss_lock_at == M1


def test_a_bound_exactly_at_a_limit_touches_it() -> None:
    limits = (LimitFloor(name="period", equity_floor=D("97.65")),)
    proof = prove_gap(_evidence(), limits)
    assert proof.status is GapStatus.LIMIT_TOUCHED


def test_a_rollover_swap_inside_the_gap_is_counted_from_its_minute() -> None:
    charge = RolloverCharge(position_ticket=11, at=M2 + timedelta(seconds=1), amount=D("-3.00"))
    proof = prove_gap(_evidence(rollovers=(charge,)), LIMITS)
    # minute 2 : (1.0985 - 1.1000) x 1000 = -1.50 ; swap -3.00 ; commission -0.35 -> 95.15
    assert proof.worst_bound == D("95.15")
    assert proof.worst_minute == M2


def test_a_favourable_swap_never_reduces_a_loss() -> None:
    proof = prove_gap(_evidence(positions=(_buy(swap_at_start=D("5.00")),)), LIMITS)
    assert proof.worst_bound == D("97.65")


def test_conversion_uses_the_most_unfavourable_rate_of_the_minute() -> None:
    position = _buy(symbol="EURJPY", profit_in_account_currency=False, open_price=D("163.00"), contract_size=LOT)
    bids = ("162.90", "162.80", "162.95")
    rates = tuple(
        ConversionMinute(symbol="EURJPY", minute=m, highest_rate=D(r))
        for m, r in zip(MINUTES, ("0.0064", "0.0065", "0.0066"), strict=True)
    )
    proof = prove_gap(
        _evidence(positions=(position,), conversions=rates, **_prices_pair(symbol="EURJPY", bids=bids)), LIMITS
    )
    # minute 1 : (162.80 - 163.00) x 1000 = -200 JPY x 0.0065 = -1.30 ; minute 2 : -50 x 0.0066 = -0.33
    assert proof.worst_bound == D("100") - D("1.30") - D("0.35")
    assert proof.worst_minute == M1


def test_two_positions_one_in_gain_never_compensate() -> None:
    winner = _buy(ticket=12, side=Side.SELL, open_price=D("1.1100"))
    proof = prove_gap(_evidence(positions=(_buy(), winner)), LIMITS)
    # la vente gagne environ 11 USD ; elle compte zéro, coûts compris : sa commission reste comptée
    assert proof.worst_bound == D("97.65") - D("0.35")


# --- Cas ajoutés par la contre-expertise [C] -------------------------------------------------------------------------


def test_several_deals_and_capital_movements_in_the_same_minute() -> None:
    at = M1 + timedelta(seconds=10)
    deals = (
        _deal(101, at, "-5.00"),
        _deal(102, at + timedelta(seconds=1), "8.00"),
        _deal(103, at + timedelta(seconds=2), "1000.00", DealNature.CAPITAL),
        _deal(104, at + timedelta(seconds=3), "-200.00", DealNature.CAPITAL),
    )
    proof = prove_gap(_evidence(balance_end=D("903.00"), **_deals(*deals)), LIMITS)
    # minute 1 : seul le débit compte ; le gain de la même minute et le capital n'y entrent pas
    # 100 - 5.00 - 2.00 - 0.35 = 92.65 ; minute 2 : 100 + 3.00 - 1.50 - 0.35 = 101.15
    assert proof.worst_bound == D("92.65")
    assert proof.worst_minute == M1


def test_events_are_taken_in_chronological_order_whatever_the_reading_order() -> None:
    deals = (_deal(201, M2 + timedelta(seconds=3), "6.00"), _deal(200, M0 + timedelta(seconds=30), "-4.00"))
    shuffled = prove_gap(_evidence(balance_end=D(102), **_deals(*deals)), LIMITS)
    ordered = prove_gap(_evidence(balance_end=D(102), **_deals(*reversed(deals))), LIMITS)
    assert shuffled == ordered
    # le gain de la minute 2 ne profite pas à la minute 1
    assert shuffled.worst_bound == D("100") - D("4.00") - D("2.00") - D("0.35")
    assert shuffled.worst_minute == M1


def test_a_later_deposit_or_gain_never_benefits_an_earlier_bound() -> None:
    base = prove_gap(_evidence(), LIMITS)
    later = (
        _deal(300, M2 + timedelta(seconds=1), "500.00", DealNature.CAPITAL),
        _deal(301, M2 + timedelta(seconds=2), "40.00"),
    )
    after = prove_gap(_evidence(balance_end=D(640), **_deals(*later)), LIMITS)
    assert after.worst_bound == base.worst_bound
    assert after.worst_minute == base.worst_minute


def test_a_favourable_correction_never_raises_the_bound() -> None:
    correction = _deal(310, M0 + timedelta(seconds=10), "20.00", DealNature.CORRECTION)
    proof = prove_gap(_evidence(balance_end=D(120), **_deals(correction)), LIMITS)
    assert proof.worst_bound == D("97.65")


def test_a_position_opened_during_the_interruption_counts_from_its_opening_minute() -> None:
    opened = _buy(ticket=13, held_from=M1 + timedelta(seconds=30), open_price=D("1.0995"))
    entry_fee = _deal(400, M1 + timedelta(seconds=30), "-0.35", DealNature.COSTS)
    proof = prove_gap(_evidence(positions=(_buy(), opened), balance_end=D("99.65"), **_deals(entry_fee)), LIMITS)
    # minute 0 : seule la première (-1.00 - 0.35) ; minute 1 : -2.00 - 0.35 et -1.50 - 0.35, commission d'entrée -0.35
    assert proof.worst_bound == D("100") - D("0.35") - D("2.35") - D("1.85")
    assert proof.worst_minute == M1


def test_a_position_closed_during_the_interruption_stops_counting_after_its_minute() -> None:
    closed = _buy(held_until=M0 + timedelta(seconds=40))
    exit_deal = _deal(500, M0 + timedelta(seconds=40), "-1.35")
    proof = prove_gap(_evidence(positions=(closed,), balance_end=D("98.65"), **_deals(exit_deal)), LIMITS)
    # minute 0 : latent (-1.00 - 0.35) et sortie (-1.35) comptés ensemble, au plus défavorable ; puis la sortie seule
    assert proof.worst_bound == D("100") - D("1.35") - D("1.35")
    assert proof.worst_minute == M0


@pytest.mark.parametrize("outcome", [PendingOutcome.CANCELLED, PendingOutcome.EXPIRED, PendingOutcome.STILL_PENDING])
def test_a_pending_order_with_a_known_outcome_keeps_the_proof_conclusive(outcome: PendingOutcome) -> None:
    order = PendingOrder(order_ticket=900, outcome=outcome, position_ticket=None)
    assert prove_gap(_evidence(pending_orders=(order,)), LIMITS).status is GapStatus.WITHIN_LIMITS


def test_a_pending_order_filled_during_the_gap_needs_its_position() -> None:
    filled = PendingOrder(order_ticket=901, outcome=PendingOutcome.FILLED, position_ticket=11)
    assert prove_gap(_evidence(pending_orders=(filled,)), LIMITS).status is GapStatus.WITHIN_LIMITS
    orphan = PendingOrder(order_ticket=902, outcome=PendingOutcome.FILLED, position_ticket=77)
    proof = prove_gap(_evidence(pending_orders=(orphan,)), LIMITS)
    assert proof.status is GapStatus.NOT_CONCLUSIVE
    assert GapReason.FILL_WITHOUT_POSITION in proof.reasons


def test_a_pending_order_of_unknown_outcome_is_not_conclusive() -> None:
    order = PendingOrder(order_ticket=903, outcome=PendingOutcome.UNKNOWN, position_ticket=None)
    proof = prove_gap(_evidence(pending_orders=(order,)), LIMITS)
    assert proof.reasons == (GapReason.PENDING_ORDER_UNKNOWN,)


def test_an_unknown_command_outcome_is_not_conclusive() -> None:
    proof = prove_gap(_evidence(unknown_outcomes=1), LIMITS)
    assert proof.status is GapStatus.NOT_CONCLUSIVE
    assert proof.reasons == (GapReason.OUTCOME_UNKNOWN,)
    assert proof.worst_bound is None
    assert proof.loss_lock_at is None


# --- Donnée insuffisante : jamais concluante -------------------------------------------------------------------------


def _without(index: int) -> tuple[MinutePrice, ...]:
    prices = _prices()
    return prices[:index] + prices[index + 1 :]


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"prices_first_read": _without(1), "prices_second_read": _without(1)}, GapReason.PRICE_MISSING),
        ({"positions": (_buy(exit_commission=None),)}, GapReason.COST_UNKNOWN),
        ({"positions": (_buy(swap_at_start=None),)}, GapReason.COST_UNKNOWN),
        ({"rollovers": (RolloverCharge(position_ticket=11, at=M1, amount=None),)}, GapReason.COST_UNKNOWN),
        ({"positions": (_buy(contract_size=None),)}, GapReason.SPECIFICATION_UNKNOWN),
        ({"positions": (_buy(profit_in_account_currency=False),)}, GapReason.CONVERSION_UNKNOWN),
        ({"prices_second_read": None}, GapReason.PRICES_READ_ONCE),
        ({"prices_second_read": _prices(bids=("1.0990", "1.0981", "1.0985"))}, GapReason.PRICES_READS_DIFFER),
        ({"deals_second_read": None}, GapReason.DEALS_READ_ONCE),
        ({"deals_second_read": (_deal(1, M1, "-1.00"),)}, GapReason.DEALS_READS_DIFFER),
        ({"balance_end": D("99.99")}, GapReason.UNEXPLAINED_BALANCE),
        (_deals(_deal(9, T0 - timedelta(seconds=1), "0.00")), GapReason.DEAL_OUTSIDE_GAP),
        (
            {**_deals(_deal(8, M1, "-1.00", DealNature.UNIDENTIFIED)), "balance_end": D(99)},
            GapReason.UNCLASSIFIED_OPERATION,
        ),
    ],
)
def test_insufficient_data_is_never_conclusive(changes: dict[str, object], reason: GapReason) -> None:
    proof = prove_gap(_evidence(**changes), LIMITS)
    assert proof.status is GapStatus.NOT_CONCLUSIVE
    assert reason in proof.reasons
    assert proof.worst_bound is None


def test_a_conversion_known_for_some_minutes_only_is_not_conclusive() -> None:
    position = _buy(profit_in_account_currency=False)
    rates = (ConversionMinute(symbol="EURUSD", minute=M0, highest_rate=D(1)),)
    proof = prove_gap(_evidence(positions=(position,), conversions=rates), LIMITS)
    assert proof.reasons == (GapReason.CONVERSION_UNKNOWN,)


def test_prices_of_another_origin_are_refused() -> None:
    foreign = tuple(replace(p, data_origin=DataOrigin.EXTERNAL_HISTORICAL) for p in _prices())
    proof = prove_gap(_evidence(prices_first_read=foreign, prices_second_read=foreign), LIMITS)
    assert GapReason.FOREIGN_ORIGIN in proof.reasons


def test_a_bar_never_bounds_the_ask_while_h_xm_bar_spread_is_not_proven() -> None:
    assert H_XM_BAR_SPREAD_PROVEN is False
    bars = tuple(replace(p, source=PriceSource.BAR) for p in _prices())
    sell = _buy(side=Side.SELL, open_price=D("1.0970"))
    proof = prove_gap(_evidence(positions=(sell,), prices_first_read=bars, prices_second_read=bars), LIMITS)
    assert proof.reasons == (GapReason.ASK_NOT_BOUNDED,)
    # une barre borne l'offre basse : un achat reste jugeable
    assert (
        prove_gap(_evidence(prices_first_read=bars, prices_second_read=bars), LIMITS).status is GapStatus.WITHIN_LIMITS
    )


def test_an_ask_that_is_not_read_leaves_the_spread_unbounded() -> None:
    no_ask = tuple(replace(p, ask_high=None) for p in _prices())
    sell = _buy(side=Side.SELL, open_price=D("1.0970"))
    proof = prove_gap(_evidence(positions=(sell,), prices_first_read=no_ask, prices_second_read=no_ask), LIMITS)
    assert proof.reasons == (GapReason.ASK_NOT_BOUNDED,)


def test_a_minute_of_closed_session_keeps_the_previous_worst_bound() -> None:
    prices = _without(2)
    closed = frozenset({("EURUSD", M2)})
    proof = prove_gap(_evidence(prices_first_read=prices, prices_second_read=prices, closed_minutes=closed), LIMITS)
    assert proof.status is GapStatus.WITHIN_LIMITS
    assert proof.worst_bound == D("97.65")


def test_a_closed_session_with_no_earlier_price_is_not_conclusive() -> None:
    prices = _prices()[1:]
    closed = frozenset({("EURUSD", M0)})
    proof = prove_gap(_evidence(prices_first_read=prices, prices_second_read=prices, closed_minutes=closed), LIMITS)
    assert proof.reasons == (GapReason.PRICE_MISSING,)


def test_a_window_that_does_not_move_forward_is_refused() -> None:
    window = GapWindow(first_missing_seq=5, last_missing_seq=4, started_at=M1, ended_at=M0)
    proof = prove_gap(_evidence(window=window), LIMITS)
    assert proof.reasons == (GapReason.INVALID_WINDOW,)


# --- Empreinte et effet ----------------------------------------------------------------------------------------------


def test_the_proof_fingerprint_is_full_and_follows_the_evidence() -> None:
    first = prove_gap(_evidence(), LIMITS)
    again = prove_gap(_evidence(), LIMITS)
    other = prove_gap(_evidence(window=replace(_evidence().window, last_missing_seq=45)), LIMITS)
    assert len(first.proof_sha256) == 64
    assert first.proof_sha256 == again.proof_sha256
    assert other.proof_sha256 != first.proof_sha256


def test_no_proof_ever_lifts_a_blocking() -> None:
    for evidence in (
        _evidence(),
        _evidence(unknown_outcomes=1),
        _evidence(**_prices_pair(bids=("1.09", "1.08", "1.07"))),
    ):
        assert prove_gap(evidence, LIMITS).lifts_blocking is False


# --- Perte constatée et borne conservatrice (V20-r1) ----------------------------------------------------------------
#
# La borne n'est pas une perte : c'est une borne conservatrice. Le double compte d'une position fermée dans la minute
# (son latent et sa sortie) n'est jamais présenté comme une perte financière réelle ; la perte constatée vient des
# seules transactions relues. Le verrou reste posé sur la borne : son comportement prudent ne change pas.


def _closed_in_minute(exit_amount: str) -> GapEvidence:
    closed = _buy(held_until=M0 + timedelta(seconds=40))
    exit_deal = _deal(500, M0 + timedelta(seconds=40), exit_amount)
    return _evidence(positions=(closed,), balance_end=D(100) + D(exit_amount), **_deals(exit_deal))


def test_a_position_closed_in_the_minute_is_named_a_conservative_bound_not_a_loss() -> None:
    proof = prove_gap(_closed_in_minute("-1.35"), LIMITS)
    assert proof.conservative_minutes == (M0,)
    assert proof.realized_result == D("-1.35")  # perte constatée : la sortie relue, comptée une fois
    assert proof.worst_bound == D("100") - D("1.35") - D("1.35")  # borne conservatrice : comptée deux fois
    assert proof.lock_basis is None  # aucune limite touchée


def test_a_lock_caused_only_by_the_double_count_says_conservative_bound_and_still_locks() -> None:
    limits = (LimitFloor(name="period", equity_floor=D("97.50")),)
    proof = prove_gap(_closed_in_minute("-1.35"), limits)
    assert proof.status is GapStatus.LIMIT_TOUCHED and proof.loss_lock_at == M0  # comportement prudent inchangé
    assert proof.lock_basis is LossLockBasis.CONSERVATIVE_BOUND
    assert proof.realized_result is not None
    assert D(100) + proof.realized_result > D("97.50")  # aucune perte réelle n'atteint la limite


def test_a_lock_reached_by_the_realized_loss_itself_says_realized_loss() -> None:
    proof = prove_gap(_closed_in_minute("-12.00"), LIMITS)
    assert proof.status is GapStatus.LIMIT_TOUCHED
    assert proof.lock_basis is LossLockBasis.REALIZED_LOSS
    assert proof.realized_result == D("-12.00")


def test_the_realized_result_ignores_capital_and_keeps_its_sign() -> None:
    deals = (
        _deal(600, M0 + timedelta(seconds=5), "-4.00"),
        _deal(601, M1 + timedelta(seconds=5), "1.50", DealNature.COSTS),
        _deal(602, M1 + timedelta(seconds=6), "500.00", DealNature.CAPITAL),
        _deal(603, M2 + timedelta(seconds=5), "-0.50", DealNature.CORRECTION),
    )
    proof = prove_gap(_evidence(balance_end=D("597.00"), **_deals(*deals)), LIMITS)
    assert proof.realized_result == D("-3.00")
    assert proof.conservative_minutes == ()


def test_a_latent_bound_without_any_deal_is_never_a_realized_loss() -> None:
    proof = prove_gap(_evidence(**_prices_pair(bids=("1.0990", "1.0900", "1.0950"))), LIMITS)
    assert proof.status is GapStatus.LIMIT_TOUCHED
    assert proof.realized_result == D(0)
    assert proof.lock_basis is LossLockBasis.CONSERVATIVE_BOUND


def test_a_proof_that_is_not_conclusive_states_no_realized_result_and_no_basis() -> None:
    proof = prove_gap(_evidence(deals_second_read=None), LIMITS)
    assert proof.status is GapStatus.NOT_CONCLUSIVE
    assert proof.realized_result is None and proof.lock_basis is None and proof.conservative_minutes == ()


def test_the_fingerprint_follows_the_realized_result_and_the_basis() -> None:
    small = prove_gap(_closed_in_minute("-1.35"), LIMITS)
    large = prove_gap(_closed_in_minute("-12.00"), LIMITS)
    assert small.proof_sha256 != large.proof_sha256
