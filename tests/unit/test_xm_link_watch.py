"""Quand une liaison perdue se dit au propriétaire (``control_service.xm_link_watch``, ADR 0058, § 7).

Ici, la règle seule. Que la boucle l'appelle à chaque passage se prouve dans ``test_xm_watched_account.py``. Les durées
sont écrites dans l'essai, jamais lues dans le module : un nombre changé là-bas doit rougir ici."""

from __future__ import annotations

from typing import Any

import pytest
from structlog.testing import capture_logs

from traderia.control_service.xm_link_watch import LinkWatch

pytestmark = pytest.mark.unit

ACCOUNT = "sim-s01"
UNPROVEN = 120
AGAIN = 300


class Bench:
    def __init__(self) -> None:
        self.now = 1000.0
        self.watch = LinkWatch(account_ref=ACCOUNT, monotonic=lambda: self.now)

    def passes(
        self, first: int, last: int, *, proven: bool = False, other: bool = False
    ) -> list[tuple[int, dict[str, Any]]]:
        """Un passage par seconde, bornes comprises ; chaque ligne avec sa seconde."""
        said: list[tuple[int, dict[str, Any]]] = []
        for second in range(first, last + 1):
            self.now = 1000.0 + second
            with capture_logs() as logs:
                self.watch.passed(proven=proven, other_account=other)
            said += [(second, dict(log)) for log in logs]
        return said


def cut(waited: int) -> dict[str, Any]:
    return {
        "event": "xm_connection.unproven",
        "log_level": "critical",
        "account_ref": ACCOUNT,
        "waited_seconds": waited,
    }


BACK = {"event": "xm_connection.proven_again", "log_level": "warning", "account_ref": ACCOUNT}


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_a_cut_is_told_after_two_minutes_then_every_five_until_its_end(bench: Bench) -> None:
    second = UNPROVEN + AGAIN
    assert bench.passes(0, 2 * AGAIN) == [(UNPROVEN, cut(UNPROVEN)), (second, cut(second))]
    assert bench.passes(601, 700, proven=True) == [(601, BACK)]


def test_a_cut_never_told_has_no_end_to_tell(bench: Bench) -> None:
    assert bench.passes(0, UNPROVEN - 1) == []
    assert bench.passes(UNPROVEN, UNPROVEN, proven=True) == []


def test_short_cuts_do_not_add_up(bench: Bench) -> None:
    for start in range(0, 5 * UNPROVEN, UNPROVEN):
        assert bench.passes(start, start + UNPROVEN - 2) == []
        assert bench.passes(start + UNPROVEN - 1, start + UNPROVEN - 1, proven=True) == []


def test_the_duration_starts_at_the_first_pass_without_a_link(bench: Bench) -> None:
    assert bench.passes(0, 1000, proven=True) == []
    assert bench.passes(1001, 1001 + UNPROVEN) == [(1001 + UNPROVEN, cut(UNPROVEN))]


@pytest.mark.parametrize("proven", [True, False])
def test_another_account_says_nothing_here_not_even_an_end(bench: Bench, proven: bool) -> None:
    assert [second for second, _ in bench.passes(0, UNPROVEN)] == [UNPROVEN]
    assert bench.passes(UNPROVEN + 1, UNPROVEN + 2 * AGAIN, proven=proven, other=True) == []
