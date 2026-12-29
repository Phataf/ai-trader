"""La place d'un envoi, promise avant les lectures d'une fermeture, est là quand la commande se prépare (ADR 0024,
amendement 2, règle 12). Vrais : le limiteur, la politique du dépôt et l'attente brève. Temps simulé."""

from __future__ import annotations

import pytest

from tests.mt5_support import FakeTime, policy
from traderia.core.contracts.enums import RequestCategory
from traderia.mt5.exit_reads import READS_BEFORE_PREPARING, READS_LEFT_AT_SIGNING, seconds_before_preparing
from traderia.mt5.quota_patience import QuotaBusyError, QuotaPatience
from traderia.mt5.rate_limit import RateLimiter
from traderia.runtime.xm_quota import SendQuota

pytestmark = pytest.mark.unit

INFO, TRADE = RequestCategory.INFO, RequestCategory.TRADE
IN_ADVANCE = 3  # lectures que le seau garde au plus
READS_THEN_THE_SEND = 3  # dans la préparation : compte, positions, caractéristiques, puis la place d'envoi


class AfterASend:
    """Un envoi vient de partir : le suivant a sa place dans trois secondes. ``left`` : lectures libres d'avance."""

    def __init__(self, left: int) -> None:
        self.time = FakeTime()
        self.patience = QuotaPatience(self.time.sleep)
        self.limiter = RateLimiter(policy(), monotonic=self.time.monotonic, sleep=self.patience)
        self.quota = SendQuota(self.limiter, self.patience, monotonic=self.time.monotonic)
        self.time.sleep(10.0)
        self.limiter.acquire(TRADE, for_exit=True)
        self.read(IN_ADVANCE - left)

    def read(self, count: int) -> None:
        for _ in range(count):
            self.limiter.acquire(INFO, for_exit=True)

    def room(self, reads: int) -> bool:
        return self.quota.room(seconds_before_preparing(self.limiter, reads))

    def prepares(self) -> None:
        with self.patience.brief():
            self.read(READS_THEN_THE_SEND)
            self.limiter.acquire(TRADE, for_exit=True)


@pytest.mark.parametrize("left", [0, 1])
def test_a_promised_place_is_there_when_the_command_is_prepared(left: int) -> None:
    """Sans compter le temps des lectures, la place se dirait prise, et une seule fermeture partirait par passage."""
    after = AfterASend(left)
    assert not after.quota.room() and after.room(READS_BEFORE_PREPARING)
    after.read(READS_BEFORE_PREPARING - READS_LEFT_AT_SIGNING)
    assert after.room(READS_LEFT_AT_SIGNING)
    after.read(READS_LEFT_AT_SIGNING)
    after.prepares()  # n'attend jamais plus que le bloc bref ne le permet


@pytest.mark.parametrize("left", [2, 3])
def test_reads_free_in_advance_promise_nothing(left: int) -> None:
    """Elles passent sans attendre : la place de l'envoi ne serait pas encore là. Avec une durée moyenne, la commande
    serait signée, puis refusée chez nous, et compterait comme un échec."""
    after = AfterASend(left)
    assert not after.room(READS_BEFORE_PREPARING)
    after.read(READS_BEFORE_PREPARING)
    with pytest.raises(QuotaBusyError):
        after.prepares()


def test_the_question_takes_nothing() -> None:
    after = AfterASend(0)
    before = (after.limiter.minute_places(INFO, for_exit=True), after.limiter.minute_places(TRADE, for_exit=True))
    now = after.time.monotonic()
    for _ in range(20):
        after.room(READS_BEFORE_PREPARING)
    assert after.time.monotonic() == now
    assert before == (
        after.limiter.minute_places(INFO, for_exit=True),
        after.limiter.minute_places(TRADE, for_exit=True),
    )
