"""Aucune entrée sans preuve que les alertes marchent (``traderia.control.alerts_gate`` ; ADR 0058, question 7).

Chaque raison seule, chaque borne, puis l'horloge du poste qui recule. La lecture du fichier se prouve dans
``test_notify_alerts_file.py``. Que rien ne parte, et qu'aucune sortie n'attende, se prouve avec le service.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta

import pytest

from tests.factories import NOW
from traderia.control.alerts_gate import (
    CLOCK_MARGIN,
    FAILING_LIMIT,
    REMOTE_LIMIT,
    WATCH_LIMIT,
    AlertsAbsent,
    AlertsFacts,
    AlertsMemory,
    AlertsReason,
    alerts_step,
)
from traderia.core.contracts.enums import DataOrigin

pytestmark = pytest.mark.unit

ACCOUNT, OTHER = "sim-s01", "sim-s02"
R = AlertsReason
SECOND = timedelta(seconds=1)


def facts(
    *,
    checked: timedelta = SECOND,
    accepted: timedelta | None = timedelta(hours=1),
    failing: timedelta | None = None,
    account_ref: str = ACCOUNT,
    data_origin: DataOrigin = DataOrigin.SIMULATED,
) -> AlertsFacts:
    """Un fichier dont chaque heure est donnée par son âge à ``NOW``."""
    return AlertsFacts(
        account_ref=account_ref,
        data_origin=data_origin,
        checked_at=NOW - checked,
        remote_accepted_at=None if accepted is None else NOW - accepted,
        remote_failing_since=None if failing is None else NOW - failing,
    )


class Reader:
    """Les deux horloges, tenues à la main, et la mémoire gardée d'une lecture à l'autre."""

    def __init__(self) -> None:
        self.now, self.monotonic, self.memory = NOW, 500.0, AlertsMemory()

    def passes(self, elapsed: timedelta, *, wall: timedelta | None = None) -> None:
        """``wall`` : ce dont l'heure du poste avance, si ce n'est pas la durée écoulée."""
        self.monotonic += elapsed.total_seconds()
        self.now += elapsed if wall is None else wall

    def read(self, found: AlertsFacts | AlertsAbsent) -> tuple[AlertsReason, ...]:
        step = alerts_step(
            found,
            self.memory,
            account_ref=ACCOUNT,
            data_origin=DataOrigin.SIMULATED,
            now=self.now,
            monotonic=self.monotonic,
        )
        self.memory = step.memory
        return step.reasons

    def fresh(self) -> AlertsFacts:
        """Ce qu'écrirait maintenant un chien de garde vivant."""
        return replace(facts(), checked_at=self.now, remote_accepted_at=self.now)


@pytest.fixture
def reader() -> Reader:
    return Reader()


def test_the_limits_are_the_accepted_ones() -> None:
    limits = WATCH_LIMIT, REMOTE_LIMIT, FAILING_LIMIT, CLOCK_MARGIN
    assert limits == (timedelta(minutes=2), timedelta(hours=13), timedelta(minutes=10), timedelta(seconds=2))


def test_alerts_that_work_hold_nothing(reader: Reader) -> None:
    assert reader.read(facts()) == ()


@pytest.mark.parametrize(
    ("found", "reason"),
    [
        (AlertsAbsent.MISSING, R.FILE_MISSING),
        (AlertsAbsent.UNREADABLE, R.FILE_UNREADABLE),
        (facts(account_ref=OTHER), R.OTHER_ACCOUNT),
        (facts(account_ref=OTHER, checked=timedelta(minutes=5), accepted=None), R.OTHER_ACCOUNT),
        (facts(data_origin=DataOrigin.EXTERNAL_HISTORICAL), R.OTHER_ACCOUNT),
        (facts(checked=timedelta(seconds=-3)), R.CLOCK),
        (facts(accepted=timedelta(seconds=-3)), R.CLOCK),
        (facts(failing=timedelta(seconds=-3)), R.CLOCK),
        (facts(checked=timedelta(minutes=5)), R.WATCH_STALE),
        (facts(accepted=None), R.NEVER_ACCEPTED),
        (facts(accepted=timedelta(hours=20)), R.REMOTE_STALE),
        (facts(failing=timedelta(minutes=30)), R.REMOTE_FAILING),
    ],
)
def test_each_reason_comes_alone(reader: Reader, found: AlertsFacts | AlertsAbsent, reason: AlertsReason) -> None:
    assert reader.read(found) == (reason,)


def test_every_reason_is_told_at_once(reader: Reader) -> None:
    found = facts(
        checked=timedelta(minutes=5),
        accepted=timedelta(hours=20),
        failing=timedelta(minutes=30),
    )
    assert reader.read(found) == (R.WATCH_STALE, R.REMOTE_STALE, R.REMOTE_FAILING)


@pytest.mark.parametrize(
    ("found", "reasons"),
    [
        (facts(checked=timedelta(seconds=119)), ()),
        (facts(checked=timedelta(seconds=120)), (R.WATCH_STALE,)),
        (facts(accepted=timedelta(hours=13) - SECOND), ()),
        (facts(accepted=timedelta(hours=13)), (R.REMOTE_STALE,)),
        (facts(failing=timedelta(minutes=10) - SECOND), ()),
        (facts(failing=timedelta(minutes=10)), (R.REMOTE_FAILING,)),
        (facts(checked=timedelta(seconds=-2)), ()),
        (facts(checked=timedelta(seconds=-3)), (R.CLOCK,)),
    ],
)
def test_the_exact_bounds(reader: Reader, found: AlertsFacts, reasons: tuple[AlertsReason, ...]) -> None:
    assert reader.read(found) == reasons


def test_good_at_the_judgment_and_bad_before_the_send(reader: Reader) -> None:
    found = facts(checked=timedelta(seconds=119))
    assert reader.read(found) == ()
    reader.passes(SECOND)
    assert reader.read(found) == (R.WATCH_STALE,)


def test_a_file_good_again_opens_by_itself(reader: Reader) -> None:
    assert reader.read(AlertsAbsent.MISSING) == (R.FILE_MISSING,)
    assert reader.read(facts(checked=timedelta(minutes=5))) == (R.WATCH_STALE,)
    assert reader.read(facts()) == ()


# --- l'horloge du poste -----------------------------------------------------------------------------------------------


def test_a_frozen_wall_clock_does_not_keep_a_file_young(reader: Reader) -> None:
    """L'heure du poste traîne d'une seconde par lecture : chaque retard est sous la marge, le fichier vieillit."""
    found = facts(checked=timedelta(0))
    for _ in range(60):
        assert reader.read(found) == ()
        reader.passes(2 * SECOND, wall=SECOND)
    assert reader.read(found) == (R.WATCH_STALE,)


def test_the_last_accepted_message_ages_on_the_steady_clock_too(reader: Reader) -> None:
    accepted = facts(accepted=timedelta(hours=12))
    assert reader.read(accepted) == ()
    reader.passes(timedelta(hours=1), wall=timedelta(0))
    assert R.REMOTE_STALE in reader.read(accepted)


def test_a_failure_of_every_channel_ages_on_the_steady_clock_too(reader: Reader) -> None:
    failing = facts(failing=timedelta(minutes=9))
    assert reader.read(failing) == ()
    reader.passes(timedelta(minutes=1), wall=timedelta(0))
    assert R.REMOTE_FAILING in reader.read(failing)


def test_a_clock_that_goes_back_closes_until_a_later_check_is_read(reader: Reader) -> None:
    old = facts()
    assert reader.read(old) == ()
    reader.passes(SECOND, wall=timedelta(seconds=-2))
    for _ in range(3):
        assert R.CLOCK in reader.read(old)
        reader.passes(SECOND)
    assert reader.read(reader.fresh()) == ()


def test_a_step_back_seen_without_a_file_doubts_the_next_check(reader: Reader) -> None:
    assert reader.read(facts()) == ()
    reader.passes(SECOND, wall=timedelta(hours=-1))
    assert reader.read(AlertsAbsent.UNREADABLE) == (R.FILE_UNREADABLE,)
    first = reader.fresh()  # rien ne dit qu'il a été écrit après le recul
    assert reader.read(first) == (R.CLOCK,)
    reader.passes(10 * SECOND)
    assert reader.read(reader.fresh()) == ()


@pytest.mark.parametrize(("late", "reasons"), [(2, ()), (3, (R.CLOCK,))])
def test_the_margin_between_the_two_clocks(reader: Reader, late: int, reasons: tuple[AlertsReason, ...]) -> None:
    assert reader.read(facts()) == ()
    reader.passes(10 * SECOND, wall=(10 - late) * SECOND)
    assert reader.read(facts()) == reasons


def test_a_clock_that_jumps_forward_only_ages_the_file(reader: Reader) -> None:
    assert reader.read(facts()) == ()
    reader.passes(SECOND, wall=timedelta(hours=1))
    assert reader.read(facts()) == (R.WATCH_STALE,)
    assert reader.read(reader.fresh()) == ()


def test_a_message_accepted_in_the_future_closes_until_another_is_accepted(reader: Reader) -> None:
    """Après un recul, un relevé neuf ne suffit pas : l'âge du dernier message accepté ne se connaît plus."""
    recent = facts(accepted=timedelta(minutes=1))
    assert reader.read(recent) == ()
    reader.passes(SECOND, wall=timedelta(hours=-1))
    assert R.CLOCK in reader.read(recent)
    reader.passes(10 * SECOND)
    assert reader.read(replace(recent, checked_at=reader.now)) == (R.CLOCK,)
    reader.passes(10 * SECOND)
    assert reader.read(reader.fresh()) == ()


def test_a_message_accepted_in_the_future_is_trusted_again_once_the_hour_is_past(reader: Reader) -> None:
    recent = facts(accepted=timedelta(minutes=1))
    assert reader.read(recent) == ()
    reader.passes(SECOND, wall=timedelta(hours=-1))
    assert R.CLOCK in reader.read(recent)
    reader.passes(timedelta(hours=1))
    assert reader.read(replace(recent, checked_at=reader.now)) == ()


@pytest.mark.parametrize("between", [facts(accepted=None), facts(account_ref=OTHER)], ids=["vide", "autre-compte"])
def test_an_hour_that_leaves_the_file_and_comes_back_keeps_its_age(reader: Reader, between: AlertsFacts) -> None:
    """Sinon, un recul pendant son absence la ferait paraître plus jeune : ici, 13 heures passeraient pour 8."""
    known = facts(accepted=timedelta(hours=12))
    assert reader.read(known) == ()
    reader.passes(SECOND, wall=timedelta(hours=-5))
    assert reader.read(between) != ()
    reader.passes(timedelta(hours=1))
    assert R.REMOTE_STALE in reader.read(replace(known, checked_at=reader.now))


def test_the_file_of_another_account_lifts_no_doubt(reader: Reader) -> None:
    old = facts()
    assert reader.read(old) == ()
    reader.passes(SECOND, wall=timedelta(seconds=-2))
    assert R.CLOCK in reader.read(old)
    assert reader.read(replace(reader.fresh(), account_ref=OTHER)) == (R.OTHER_ACCOUNT,)
    assert R.CLOCK in reader.read(old)


def test_a_channel_that_works_again_is_not_judged_on_its_past_failure(reader: Reader) -> None:
    assert reader.read(facts(failing=timedelta(minutes=30))) == (R.REMOTE_FAILING,)
    assert reader.read(facts()) == ()
    assert reader.read(facts(failing=SECOND)) == ()
