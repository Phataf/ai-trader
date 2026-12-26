"""Heure du serveur : un écart ne vaut que sur une période confirmée par deux mesures, et nulle part ailleurs.

Un écart est une mesure, jamais une constante : ces essais en emploient plusieurs, dont aucun n'est celui d'un courtier.
Une période va de la première des deux mesures qui l'ont confirmée à la dernière mesure concordante, plus une marge de
15 minutes. Hors d'une période, rien n'est converti et la valeur brute reste seule. Une mesure discordante ôte sa marge
à la période en cours, pour toujours. Quand l'écart baisse, les valeurs brutes répétées ou possibles des deux côtés du
changement sont ambiguës : elles sont refusées, sur la durée exacte de la baisse mesurée.

Deux points attendent une décision et ne sont pas éprouvés ici : convertir ou non un trou entre deux périodes de même
écart (il est refusé en attendant), et le traitement des transactions dont l'heure n'est pas convertie. L'espacement sur
l'horloge monotone viendra avec l'argument qui la porte.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Final

import pytest

from tests.mt5_support import ACCOUNT_REF
from tests.unit.test_mt5_timestamps import T0, live, msc
from traderia.mt5.timestamps import (
    ClockError,
    LiveTickEvidence,
    OffsetChange,
    OffsetMeasurement,
    ProbeResult,
    ProbeStatus,
    TimestampConvention,
    TimestampNormalizer,
    measure_offset,
)

pytestmark = pytest.mark.unit

SPACING: Final = timedelta(seconds=60)
"""Écart minimal entre deux mesures concordantes, à l'heure du poste."""
MARGIN: Final = timedelta(minutes=15)
"""Marge après la dernière mesure concordante ; au-delà, une première mesure restée seule est oubliée."""
SECOND: Final = T0 + timedelta(seconds=90)
"""Création du second tick de la paire qui confirme un écart."""
OFFSETS: Final = [
    pytest.param(5400, id="ahead"),
    pytest.param(-18_000, id="behind"),
    pytest.param(0, id="same-as-utc"),
]


def measured(created: datetime, offset: int) -> OffsetMeasurement:
    found = measure_offset(live(created, offset))
    assert found is not None
    return found


def server_clock() -> TimestampNormalizer:
    return TimestampNormalizer(ACCOUNT_REF, TimestampConvention.SERVER_LOCAL)


def confirmed(offset: int) -> tuple[TimestampNormalizer, OffsetMeasurement, ProbeResult]:
    """Un écart confirmé par deux ticks vivants, à T0 puis à ``SECOND`` ; rend aussi la seconde mesure."""
    clock = server_clock()
    clock.assess(measured(T0, offset))
    second = measured(SECOND, offset)
    result = clock.assess(second)
    assert result.status is ProbeStatus.CONSISTENT
    return clock, second, result


def raw(utc: datetime, offset: int) -> int:
    return msc(utc, offset) // 1000


# --- R1 : une valeur brute hors de toute période n'est pas convertie --------------------------------------------------

CONVERSIONS: Final[list[Any]] = [
    pytest.param(lambda clock, seconds: clock.to_utc(seconds), id="seconds"),
    pytest.param(lambda clock, seconds: clock.to_utc_msc(seconds * 1000), id="milliseconds"),
    pytest.param(lambda clock, seconds: clock.stamp(seconds * 1000), id="stamp"),
]
type Conversion = Callable[[TimestampNormalizer, int], object]
DOUBTED: Final = [pytest.param(9000, id="higher"), pytest.param(1800, id="lower")]
FALLS: Final = [pytest.param(1800, id="one-hour-lower"), pytest.param(3600, id="half-an-hour-lower")]
DISTANCES: Final = [
    pytest.param(timedelta(seconds=1), id="one-second"),
    pytest.param(timedelta(hours=3), id="three-hours"),
    pytest.param(timedelta(days=200), id="two-hundred-days"),
]


@pytest.mark.parametrize("offset", OFFSETS)
@pytest.mark.parametrize("convert", CONVERSIONS)
@pytest.mark.parametrize("earlier", DISTANCES)
def test_a_raw_time_before_the_first_period_is_refused(convert: Conversion, offset: int, earlier: timedelta) -> None:
    clock, _, _ = confirmed(offset)
    with pytest.raises(ClockError):
        convert(clock, raw(T0 - earlier, offset))


@pytest.mark.parametrize("offset", OFFSETS)
@pytest.mark.parametrize("convert", CONVERSIONS)
@pytest.mark.parametrize("later", DISTANCES)
def test_a_raw_time_after_the_margin_of_the_last_period_is_refused(
    convert: Conversion, offset: int, later: timedelta
) -> None:
    clock, _, _ = confirmed(offset)
    with pytest.raises(ClockError):
        convert(clock, raw(SECOND + MARGIN + later, offset))


@pytest.mark.parametrize("offset", OFFSETS)
@pytest.mark.parametrize(
    "instant", [T0, SECOND, SECOND + MARGIN - timedelta(seconds=1)], ids=["start", "confirmation", "end-of-margin"]
)
def test_a_raw_time_of_the_period_gives_its_utc_and_stays_available(offset: int, instant: datetime) -> None:
    clock, _, _ = confirmed(offset)
    assert clock.to_utc(raw(instant, offset)) == instant
    stamped = clock.stamp(msc(instant, offset) + 123)
    assert stamped.utc == instant + timedelta(milliseconds=123)
    assert stamped.raw_msc == msc(instant, offset) + 123


def test_a_later_measure_of_the_same_offset_extends_the_period() -> None:
    clock, _, _ = confirmed(5400)
    third = SECOND + timedelta(minutes=10)
    clock.assess(measured(third, 5400))
    inside = third + MARGIN - timedelta(seconds=1)
    assert clock.to_utc(raw(inside, 5400)) == inside
    with pytest.raises(ClockError):
        clock.to_utc(raw(third + MARGIN + timedelta(seconds=1), 5400))


def test_one_measure_after_the_end_of_a_period_opens_nothing() -> None:
    """Même écart, vingt minutes après la dernière mesure : aucun pont implicite, il faut de nouveau deux mesures."""
    clock, _, _ = confirmed(5400)
    late = SECOND + timedelta(minutes=20)
    alone = measured(late, 5400)
    result = clock.assess(alone)
    assert result.status is ProbeStatus.INCONCLUSIVE
    with pytest.raises(ClockError):
        clock.sample(alone, result)
    with pytest.raises(ClockError):
        clock.to_utc(raw(late, 5400))
    again = late + timedelta(minutes=2)
    assert clock.assess(measured(again, 5400)).changed
    assert clock.to_utc(raw(late, 5400)) == late and clock.to_utc(raw(SECOND, 5400)) == SECOND


# --- R2 : une borne de requête hors de toute période n'est pas convertie ----------------------------------------------


@pytest.mark.parametrize("offset", OFFSETS)
@pytest.mark.parametrize(
    "instant",
    [
        pytest.param(T0 - timedelta(days=200), id="long-before"),
        pytest.param(T0 - timedelta(seconds=1), id="just-before"),
        pytest.param(SECOND + MARGIN + timedelta(seconds=1), id="just-after"),
        pytest.param(SECOND + timedelta(days=200), id="long-after"),
    ],
)
def test_a_query_bound_outside_the_period_is_refused(offset: int, instant: datetime) -> None:
    clock, _, _ = confirmed(offset)
    with pytest.raises(ClockError):
        clock.to_raw(instant)


@pytest.mark.parametrize("offset", OFFSETS)
def test_a_query_bound_of_the_period_is_converted(offset: int) -> None:
    clock, _, _ = confirmed(offset)
    for instant in (T0, SECOND, SECOND + MARGIN - timedelta(seconds=1)):
        assert clock.to_raw(instant) == raw(instant, offset)


# --- R3 : deux mesures concordantes, jamais une -----------------------------------------------------------------------


@pytest.mark.parametrize("offset", OFFSETS)
def test_one_measure_confirms_nothing(offset: int) -> None:
    clock = server_clock()
    result = clock.assess(measured(T0, offset))
    assert result.status is ProbeStatus.INCONCLUSIVE and not result.changed
    assert clock.history == ()
    with pytest.raises(ClockError):
        clock.to_utc(raw(T0, offset))
    with pytest.raises(ClockError):
        clock.to_raw(T0)


def _same_tick_seen_later(offset: int) -> OffsetMeasurement:
    """Le tick de la première mesure, présenté comme vivant plus d'une minute après : même valeur brute."""
    seen = T0 + SPACING + timedelta(seconds=1)
    found = measure_offset(
        LiveTickEvidence(raw_msc=msc(T0, offset), not_before_utc=seen - timedelta(seconds=0.25), seen_at_utc=seen)
    )
    assert found is not None
    return found


@pytest.mark.parametrize(
    "second",
    [
        pytest.param(lambda: measured(T0 + SPACING - timedelta(seconds=1), 5400), id="too-soon"),
        pytest.param(lambda: measured(T0 + MARGIN + timedelta(seconds=1), 5400), id="too-late"),
        pytest.param(lambda: measured(SECOND, 9000), id="another-offset"),
        pytest.param(lambda: _same_tick_seen_later(5400), id="same-tick"),
    ],
)
def test_a_second_measure_that_does_not_count_confirms_nothing(second: Callable[[], OffsetMeasurement]) -> None:
    clock = server_clock()
    clock.assess(measured(T0, 5400))
    refused = second()
    assert clock.assess(refused).status is ProbeStatus.INCONCLUSIVE
    assert clock.history == ()
    for seconds in (raw(T0, 5400), refused.evidence.raw_msc // 1000):
        with pytest.raises(ClockError):
            clock.to_utc(seconds)


@pytest.mark.parametrize("gap", [SPACING, MARGIN], ids=["shortest", "longest"])
def test_two_measures_open_a_period_from_the_first_one(gap: timedelta) -> None:
    clock = server_clock()
    clock.assess(measured(T0, 5400))
    result = clock.assess(measured(T0 + gap, 5400))
    assert result.status is ProbeStatus.CONSISTENT and result.changed
    assert clock.history == (OffsetChange(from_raw_seconds=raw(T0, 5400), offset_seconds=5400),)
    assert clock.to_utc(raw(T0, 5400)) == T0


def test_a_measure_that_comes_too_late_starts_a_new_pair() -> None:
    clock = server_clock()
    clock.assess(measured(T0, 5400))
    late = T0 + MARGIN + timedelta(minutes=5)
    clock.assess(measured(late, 5400))
    assert clock.assess(measured(late + timedelta(seconds=90), 5400)).status is ProbeStatus.CONSISTENT
    assert clock.history == (OffsetChange(from_raw_seconds=raw(late, 5400), offset_seconds=5400),)
    with pytest.raises(ClockError):
        clock.to_utc(raw(T0, 5400))


def test_a_measure_that_comes_too_soon_leaves_the_first_one_in_place() -> None:
    """Sinon, une sonde trop fréquente ne confirmerait jamais rien."""
    clock = server_clock()
    for seconds in (0, 20, 40):
        assert clock.assess(measured(T0 + timedelta(seconds=seconds), 5400)).status is ProbeStatus.INCONCLUSIVE
    assert clock.assess(measured(T0 + timedelta(seconds=60), 5400)).status is ProbeStatus.CONSISTENT
    assert clock.to_utc(raw(T0, 5400)) == T0


def test_a_different_measure_between_two_equal_ones_breaks_the_pair() -> None:
    clock = server_clock()
    for minutes, offset in ((0, 5400), (2, 9000), (4, 5400)):
        assert clock.assess(measured(T0 + timedelta(minutes=minutes), offset)).status is ProbeStatus.INCONCLUSIVE
    with pytest.raises(ClockError):
        clock.to_raw(T0)
    assert clock.assess(measured(T0 + timedelta(minutes=6), 5400)).status is ProbeStatus.CONSISTENT
    assert clock.history[0].from_raw_seconds == raw(T0 + timedelta(minutes=4), 5400)


@pytest.mark.parametrize("doubted", DOUBTED)
def test_a_different_measure_opens_a_doubt_since_the_last_equal_one(doubted: int) -> None:
    """Une seule mesure discordante ne change pas l'écart ; elle suffit à ne plus croire l'ancien. Le changement a pu
    avoir lieu à tout moment depuis la dernière mesure concordante : la marge tombe."""
    clock, _, _ = confirmed(5400)
    doubtful = SECOND + timedelta(minutes=2)
    assert clock.assess(measured(doubtful, doubted)).status is ProbeStatus.INCONCLUSIVE
    for instant in (SECOND + timedelta(seconds=1), doubtful, doubtful + timedelta(seconds=30)):
        with pytest.raises(ClockError):
            clock.to_utc(raw(instant, 5400))
        with pytest.raises(ClockError):
            clock.to_raw(instant)
    if doubted > 5400:  # avant le doute, l'écart confirmé vaut toujours ; à la baisse, voir plus loin
        assert clock.to_utc(raw(SECOND, 5400)) == SECOND


@pytest.mark.parametrize("doubted", DOUBTED)
def test_a_doubt_never_fades(doubted: int) -> None:
    """Le silence ne rend pas l'ancien écart : après seize minutes, une seule mesure de cet écart ne suffit pas."""
    clock, _, _ = confirmed(5400)
    clock.assess(measured(SECOND + timedelta(minutes=2), doubted))
    back = SECOND + timedelta(minutes=18)
    assert clock.assess(measured(back, 5400)).status is ProbeStatus.INCONCLUSIVE
    for instant in (back, SECOND + timedelta(minutes=5)):
        with pytest.raises(ClockError):
            clock.to_utc(raw(instant, 5400))


@pytest.mark.parametrize("offset", [pytest.param(5400, id="former"), pytest.param(9000, id="new")])
def test_a_doubt_ends_with_two_measures_of_one_offset(offset: int) -> None:
    """Levé par l'ancien écart, le doute laisse un trou : ses heures restent non converties, faute de règle décidée."""
    clock, _, _ = confirmed(5400)
    clock.assess(measured(SECOND + timedelta(minutes=2), 9000))
    first, second = SECOND + timedelta(minutes=4), SECOND + timedelta(minutes=6)
    if offset == 5400:  # la mesure du doute compte pour le nouvel écart, pas pour l'ancien
        clock.assess(measured(first, offset))
        with pytest.raises(ClockError):
            clock.to_utc(raw(first, offset))
    assert clock.assess(measured(second, offset)).status is ProbeStatus.CONSISTENT
    assert clock.to_utc(raw(second, offset)) == second
    with pytest.raises(ClockError):
        clock.to_raw(SECOND + timedelta(minutes=1))


def test_the_margin_lost_in_a_doubt_never_comes_back() -> None:
    """L'écart monte : la nouvelle période rend le nouvel écart, l'ancienne marge reste refusée."""
    clock, _, _ = confirmed(5400)
    first = SECOND + timedelta(minutes=2)
    for minutes in (0, 2):
        clock.assess(measured(first + timedelta(minutes=minutes), 9000))
    inside = first + timedelta(minutes=3)
    assert clock.to_raw(inside) == raw(inside, 9000)
    assert clock.to_utc(raw(SECOND, 5400)) == SECOND
    with pytest.raises(ClockError):
        clock.to_utc(raw(inside, 5400))


def _long(offset: int) -> tuple[TimestampNormalizer, datetime]:
    """Une période de quatre heures ; rend aussi l'instant de sa dernière mesure."""
    clock, _, _ = confirmed(offset)
    last = T0 + timedelta(hours=4)
    moment = SECOND
    while (moment := moment + timedelta(minutes=10)) < last:
        clock.assess(measured(moment, offset))
    clock.assess(measured(last, offset))
    return clock, last


def _changed(before: int, after: int) -> tuple[TimestampNormalizer, datetime, datetime]:
    """Quatre heures à un écart, un trou de quatre minutes, quatre heures à un autre : dernière et première mesures."""
    clock, last = _long(before)
    first = last + timedelta(minutes=4)
    for minutes in range(0, 250, 10):
        clock.assess(measured(first + timedelta(minutes=minutes), after))
    return clock, last, first


@pytest.mark.parametrize("after", FALLS)
def test_a_lower_offset_opens_its_own_period(after: int) -> None:
    """La valeur brute recule : la comparer à celles de l'ancienne période tromperait."""
    clock, last, first = _changed(5400, after)
    assert [change.offset_seconds for change in clock.history] == [5400, after]
    assert clock.history[1].from_raw_seconds == raw(first, after) < raw(last, 5400)
    earlier, later = last - timedelta(hours=2), first + timedelta(hours=2)
    assert clock.to_utc(raw(earlier, 5400)) == earlier and clock.to_raw(earlier) == raw(earlier, 5400)
    assert clock.to_utc(raw(later, after)) == later and clock.to_raw(later) == raw(later, after)


@pytest.mark.parametrize("after", FALLS)
def test_a_raw_time_that_a_lower_offset_makes_ambiguous_is_refused(after: int) -> None:
    """Répétée, ou celle d'une transaction du trou, elle serait convertie avec l'erreur de la baisse, sans aucun signal.
    La durée refusée de chaque côté est la baisse mesurée, jamais une heure écrite d'avance."""
    clock, last, first = _changed(5400, after)
    fall = timedelta(seconds=5400 - after)
    second = timedelta(seconds=1)
    refused = [
        raw(last, 5400),  # couverte par les deux périodes
        raw(first, after),
        raw(last + timedelta(minutes=2), after),  # exécutée dans le trou, déjà au nouvel écart
        raw(last + timedelta(minutes=2), 5400),  # exécutée dans le trou, encore à l'ancien
        raw(last - fall + second, 5400),
        raw(first + fall - second, after),
    ]
    for seconds in refused:
        with pytest.raises(ClockError):
            clock.to_utc(seconds)
    for instant, offset in ((last - fall, 5400), (first + fall, after)):  # les deux bords, sans doute possible
        assert clock.to_utc(raw(instant, offset)) == instant


@pytest.mark.parametrize("after", FALLS)
def test_a_doubt_toward_a_lower_offset_already_refuses_the_ambiguous_times(after: int) -> None:
    """Dès la mesure discordante, et même si la suivante revient à l'ancien écart : le doute n'est pas levé."""
    clock, last = _long(5400)
    fall = timedelta(seconds=5400 - after)
    clock.assess(measured(last + timedelta(minutes=2), after))
    for _ in range(2):
        for instant in (last, last - fall + timedelta(seconds=1)):
            with pytest.raises(ClockError):
                clock.to_utc(raw(instant, 5400))
        assert clock.to_utc(raw(last - fall, 5400)) == last - fall
        clock.assess(measured(last + timedelta(minutes=4), 5400))


def test_a_higher_offset_refuses_nothing_more_than_the_hole() -> None:
    clock, last, first = _changed(5400, 9000)
    for instant in (T0, last - timedelta(minutes=30), last):
        assert clock.to_utc(raw(instant, 5400)) == instant
    for instant in (first, first + timedelta(minutes=30), first + timedelta(hours=4)):
        assert clock.to_utc(raw(instant, 9000)) == instant
    for seconds in (raw(last, 5400) + 1, raw(first, 9000) - 1):
        with pytest.raises(ClockError):
            clock.to_utc(seconds)


def test_a_doubt_lifted_by_the_former_offset_gives_back_the_times_before_it() -> None:
    """Deux mesures de l'ancien écart démentent la baisse : elle ne refuse plus rien. La marge, elle, reste perdue."""
    clock, last = _long(5400)
    clock.assess(measured(last + timedelta(minutes=2), 1800))
    for minutes in (4, 6):
        clock.assess(measured(last + timedelta(minutes=minutes), 5400))
    for instant in (last - timedelta(minutes=30), last, last + timedelta(minutes=5)):
        assert clock.to_utc(raw(instant, 5400)) == instant
    with pytest.raises(ClockError):
        clock.to_utc(raw(last + timedelta(minutes=1), 5400))


def test_a_measure_dated_before_the_last_one_confirms_nothing() -> None:
    """L'horloge du poste recule d'une heure : l'écart mesuré monte d'autant. C'est un doute, jamais une période."""
    clock, last = _long(5400)
    for minutes in (2, 4):
        back = last + timedelta(minutes=minutes) - timedelta(hours=1)
        assert clock.assess(measured(back, 9000)).status is ProbeStatus.INCONCLUSIVE
    assert len(clock.history) == 1
    with pytest.raises(ClockError):
        clock.to_raw(last + timedelta(minutes=1))


def test_a_raw_time_after_a_short_lower_period_is_ambiguous() -> None:
    """La nouvelle période finit avant la durée de la baisse : une transaction plus tardive porte une valeur brute de
    l'ancienne période, et rien d'autre ne le dit."""
    clock, last = _long(5400)
    for minutes in (4, 10):
        clock.assess(measured(last + timedelta(minutes=minutes), 1800))
    later = last + timedelta(minutes=40)
    with pytest.raises(ClockError):
        clock.to_utc(raw(later, 1800))
    clock.assess(measured(last + timedelta(minutes=12), 5400))  # un doute sur le nouvel écart n'y change rien
    with pytest.raises(ClockError):
        clock.to_utc(raw(later, 1800))


def test_a_raw_time_before_a_short_higher_period_is_ambiguous() -> None:
    """Le cas inverse : l'ancienne période a commencé moins longtemps avant la baisse que sa durée."""
    clock, _, _ = confirmed(5400)
    first = SECOND + timedelta(minutes=4)
    for minutes in range(0, 130, 10):
        clock.assess(measured(first + timedelta(minutes=minutes), 1800))
    with pytest.raises(ClockError):
        clock.to_utc(raw(T0 - timedelta(minutes=10), 5400))
    clear = first + timedelta(hours=1)
    assert clock.to_utc(raw(clear, 1800)) == clear


def test_a_measure_dated_before_the_last_one_breaks_a_pair_too() -> None:
    clock, last = _long(5400)
    clock.assess(measured(last + timedelta(minutes=2), 9000))
    clock.assess(measured(last - timedelta(minutes=30), 1800))
    assert clock.assess(measured(last + timedelta(minutes=4), 9000)).status is ProbeStatus.INCONCLUSIVE


def test_a_third_offset_lifts_the_doubt_and_forgets_the_isolated_one() -> None:
    clock, last = _long(5400)
    clock.assess(measured(last + timedelta(minutes=2), 1800))
    for minutes in (4, 6):
        clock.assess(measured(last + timedelta(minutes=minutes), 3600))
    kept = last - timedelta(minutes=45)  # dans l'heure que 1800 refusait, hors de la demi-heure que 3600 refuse
    assert clock.to_utc(raw(kept, 5400)) == kept
    with pytest.raises(ClockError):
        clock.to_utc(raw(last - timedelta(minutes=20), 5400))


# --- R4 : aucun échantillon sans écart confirmé, ni pendant un doute --------------------------------------------------


@pytest.mark.parametrize("offset", OFFSETS)
def test_a_first_measure_gives_no_sample(offset: int) -> None:
    clock = server_clock()
    alone = measured(T0, offset)
    result = clock.assess(alone)
    with pytest.raises(ClockError):
        clock.sample(alone, result)


@pytest.mark.parametrize("doubted", DOUBTED)
def test_a_different_measure_gives_no_sample(doubted: int) -> None:
    clock, _, _ = confirmed(5400)
    doubtful = measured(SECOND + timedelta(minutes=2), doubted)
    result = clock.assess(doubtful)
    assert result.status is ProbeStatus.INCONCLUSIVE
    with pytest.raises(ClockError):
        clock.sample(doubtful, result)


def test_a_confirmed_measure_gives_no_sample_during_a_doubt() -> None:
    clock, second, result = confirmed(5400)
    assert clock.sample(second, result).offset_seconds == 5400
    clock.assess(measured(SECOND + timedelta(minutes=2), 9000))
    with pytest.raises(ClockError):
        clock.sample(second, result)


def test_a_measure_against_the_utc_convention_gives_no_sample() -> None:
    clock = TimestampNormalizer(ACCOUNT_REF, TimestampConvention.UTC)
    against = measured(T0, 5400)
    result = clock.assess(against)
    assert result.status is ProbeStatus.CONTRADICTED
    with pytest.raises(ClockError):
        clock.sample(against, result)


@pytest.mark.parametrize("offset", OFFSETS)
def test_a_confirmed_measure_gives_the_sample_of_its_period(offset: int) -> None:
    clock, second, result = confirmed(offset)
    sample = clock.sample(second, result)
    assert (sample.account_ref, sample.offset_seconds) == (ACCOUNT_REF, offset)
    assert sample.server_time_raw == raw(SECOND, offset)
    assert sample.measured_at_utc == second.evidence.seen_at_utc


@pytest.mark.parametrize("after", FALLS)
def test_a_confirmed_lower_offset_gives_its_sample_at_once(after: int) -> None:
    """La valeur brute est ambiguë pour une transaction, pas l'instant d'une mesure sur tick vivant."""
    clock, last = _long(5400)
    clock.assess(measured(last + timedelta(minutes=2), after))
    second = measured(last + timedelta(minutes=4), after)
    assert clock.sample(second, clock.assess(second)).offset_seconds == after


def test_a_single_confirmation_cannot_be_asked_for() -> None:
    with pytest.raises(ValueError, match="deux mesures"):
        TimestampNormalizer(ACCOUNT_REF, TimestampConvention.SERVER_LOCAL, confirmations=1)


# --- R5 : la convention se dit toujours -------------------------------------------------------------------------------


def test_the_convention_has_no_default() -> None:
    """Sans défaut, un compte non déclaré ne peut pas être lu comme s'il était en UTC."""
    assert inspect.signature(TimestampNormalizer).parameters["convention"].default is inspect.Parameter.empty
    build: Any = TimestampNormalizer
    with pytest.raises(TypeError):
        build(ACCOUNT_REF)
