"""``SendQuota`` : aucun envoi n'endort la boucle, et l'attente demandée ne retient que ce qu'elle concerne."""

from __future__ import annotations

from collections.abc import Callable
from typing import cast

import pytest

from tests.factories import command as entry
from tests.factories import management
from traderia.core.contracts.enums import ManagementAction, RequestCategory
from traderia.mt5.dispatch import Call, Command
from traderia.mt5.quota_patience import BRIEF, QuotaBusyError, QuotaPatience
from traderia.runtime.xm_quota import SendQuota

pytestmark = pytest.mark.unit

SENT = cast(Call, object())


class Quota:
    """``free_in`` : ce que montrent les compteurs du programme. ``asked`` : ce que l'envoi doit attendre."""

    def __init__(self) -> None:
        self.now, self.free_in, self.asked = 0.0, 0.0, 0.0
        self.sleeps: list[float] = []
        self.patience = QuotaPatience(self.sleeps.append)
        self.place = SendQuota(self, self.patience, monotonic=lambda: self.now)

    def wait_seconds(self, category: RequestCategory, symbol: str | None = None, *, for_exit: bool = False) -> float:
        assert category is RequestCategory.TRADE and for_exit
        return self.free_in

    def prepare(self, command: Command) -> Call:
        if self.asked:
            self.patience(self.asked)
        return SENT

    def send(self, command: Command) -> Call:
        return self.place.within(self.prepare)(command)


@pytest.fixture
def quota() -> Quota:
    return Quota()


def closing() -> Command:
    return management(action=ManagementAction.CLOSE, new_stop_loss=None)


def test_there_is_room_only_if_a_place_comes_free_within_the_brief_wait(quota: Quota) -> None:
    brief = BRIEF.total_seconds()
    for free_in, room in ((0.0, True), (brief, True), (brief + 0.001, False), (60.0, False)):
        quota.free_in = free_in
        assert quota.place.room() is room
    assert quota.sleeps == []


def test_a_send_sleeps_briefly_or_not_at_all(quota: Quota) -> None:
    quota.asked = 1.5
    assert quota.send(closing()) is SENT and quota.sleeps == [1.5]
    quota.asked = 40.0
    with pytest.raises(QuotaBusyError) as busy:
        quota.send(closing())
    assert busy.value.wait == 40.0 and quota.sleeps == [1.5]


def test_after_a_wait_asked_by_the_base_there_is_no_room_until_its_end(quota: Quota) -> None:
    quota.asked = 40.0
    with pytest.raises(QuotaBusyError):
        quota.send(closing())
    for now, room in ((0.0, False), (39.9, False), (40.0, True)):
        quota.now = now
        assert quota.place.room() is room


def test_a_base_whose_clock_went_back_never_holds_the_exits_more_than_a_minute(quota: Quota) -> None:
    quota.asked = 650.0
    with pytest.raises(QuotaBusyError):
        quota.send(closing())
    for now, room in ((59.9, False), (60.0, True)):
        quota.now = now
        assert quota.place.room() is room


def test_the_wait_of_an_entry_never_holds_an_exit(quota: Quota) -> None:
    """Une entrée n'a pas la réserve des sorties : son attente ne dit rien de la leur."""
    quota.asked = 40.0
    with pytest.raises(QuotaBusyError):
        quota.send(entry())
    assert quota.place.room() and quota.sleeps == []


def test_another_failure_passes_through_and_leaves_the_next_send_free(quota: Quota) -> None:
    def failing(command: Command) -> Call:
        raise RuntimeError("préparation")

    prepare: Callable[[Command], Call] = quota.place.within(failing)
    with pytest.raises(RuntimeError, match="préparation"):
        prepare(closing())
    assert quota.place.room() and quota.send(closing()) is SENT
