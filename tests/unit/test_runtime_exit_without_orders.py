"""La liste des ordres en attente ne retient aucune fermeture : absente ou incomplète, la position se ferme quand même.

Les positions restent exigées, et se lisent d'abord : la dernière place du quota est pour elles. Une panne plus large
que la liste, terminal, session ou base, retient la fermeture comme avant, et la cause dite est la bonne.
"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.mt5_support import FakeTime, policy
from tests.unit.test_control_positions_snapshot_read import position
from tests.unit.test_exit_alerts import RefusedError
from tests.unit.test_mt5_reconcile import order
from tests.unit.test_runtime_exit_sending import DUE_SINCE, HELD, A, Bench, Broker, events
from traderia.control.position_identity import PositionNumbers
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.loop import DueExit
from traderia.core.contracts.enums import RequestCategory
from traderia.core.ports import (
    BrokerConnectionError,
    BrokerDisconnectedError,
    BrokerError,
    BrokerOrder,
    BrokerPosition,
    FixedClock,
)
from traderia.mt5.errors import (
    AttestationError,
    Mt5Error,
    Mt5LastError,
    NotVerifiedError,
    UnknownOrder,
    UnknownOrdersError,
)
from traderia.mt5.quota_patience import BRIEF, QuotaBusyError, QuotaPatience
from traderia.mt5.rate_limit import BudgetJournalError, RateLimiter
from traderia.storage.db.budget import SharedBudgetUnavailableError

pytestmark = pytest.mark.unit

WAITING, STOP_LIMIT, CHANGING, CLOSE_BY, OTHER = 20, 21, 22, 23, 24
INCOMPLETE = UnknownOrdersError(
    readable=(order(WAITING, done=False),),
    unknown={
        STOP_LIMIT: UnknownOrder.STOP_LIMIT,
        CHANGING: UnknownOrder.CHANGING,
        CLOSE_BY: UnknownOrder.CLOSE_BY,
        OTHER: UnknownOrder.OTHER,
    },
)
MISSING = [
    BrokerError("lecture"),
    QuotaBusyError("occupé"),
    ValueError("ticket"),
    Mt5Error("orders_get", Mt5LastError.RES_E_INVALID_PARAMS),
    INCOMPLETE,
]
WIDER = [
    Mt5Error("orders_get", Mt5LastError.RES_E_INTERNAL_FAIL_TIMEOUT),  # l'adaptateur tient alors la session pour perdue
    BrokerDisconnectedError("terminal"),
    BrokerConnectionError("liaison"),
    AttestationError("session"),
    NotVerifiedError("compte"),
]
SLOW, CUT = "57014", None
INFO = RequestCategory.INFO


class Quota:
    """Le vrai limiteur, presque plein : il reste ``places`` lectures ordinaires avant une longue attente."""

    def __init__(self, places: int) -> None:
        self.time = FakeTime()
        self.patience = QuotaPatience(self.time.sleep)
        limiter, taken = self._fresh(), 0
        while limiter.wait_seconds(INFO) <= BRIEF.total_seconds():
            limiter.acquire(INFO)
            taken += 1
        self._limiter = self._fresh()
        for _ in range(taken - places):
            self._limiter.acquire(INFO)
        self.time.sleeps.clear()

    def _fresh(self) -> RateLimiter:
        limiter = RateLimiter(policy(), monotonic=self.time.monotonic, sleep=self.patience)
        self.time.now += 5  # les seaux démarrent vides
        return limiter

    def one(self) -> None:
        self._limiter.acquire(INFO)

    @property
    def slept(self) -> bool:
        """La lecture a dormi plus qu'un instant."""
        return sum(self.time.sleeps) > BRIEF.total_seconds()


class Metered(Broker):
    """Chaque lecture prend sa place dans le quota."""

    def __init__(self, clock: FixedClock, *held: BrokerPosition, quota: Quota) -> None:
        super().__init__(clock, *held)
        self.quota = quota

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        self.quota.one()
        return super().positions(symbol=symbol, magic=magic, comment=comment)

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        self.quota.one()
        return super().open_orders(symbol=symbol, magic=magic, comment=comment)


def kind(value: object) -> str:
    return type(value).__name__


@pytest.mark.parametrize("error", MISSING, ids=kind)
def test_a_close_leaves_without_the_orders(error: Exception) -> None:
    bench = Bench()
    bench.broker.orders_error = error
    with capture_logs() as logs:
        assert bench.act() is True
    assert len(bench.issuer.calls) == 1 and bench.sent == [bench.issuer.command]
    [entry] = events(logs, "runtime.exit_orders_unread")
    assert entry["log_level"] == "warning" and entry["error_type"] == type(error).__name__
    assert events(logs, "runtime.exit_target_unread") == []


def held_back(error: Exception) -> WaitCause | None:
    """La cause dite, quand la lecture des ordres échoue ainsi."""
    bench = Bench()
    bench.broker.orders_error = error
    with capture_logs() as logs:
        left, cause = bench.sender.attempt(DueExit(position_ticket=HELD, order_ticket=None, due_since=DUE_SINCE))
    assert left is False
    assert bench.issuer.calls == [] and bench.sent == [] and bench.still_due()
    [entry] = events(logs, "runtime.exit_target_unread")
    assert entry["error_type"] == type(error).__name__
    return cause


@pytest.mark.parametrize("error", WIDER, ids=kind)
def test_a_failure_wider_than_the_list_still_holds_the_close(error: Exception) -> None:
    assert held_back(error) is WaitCause.BROKER_DOWN


@pytest.mark.parametrize("refused", [SharedBudgetUnavailableError, BudgetJournalError])
@pytest.mark.parametrize(("sqlstate", "cause"), [(SLOW, WaitCause.BASE_SLOW), (CUT, WaitCause.BASE_DOWN)])
def test_a_base_that_cannot_count_the_reading_is_said_to_be_the_cause(
    refused: type[Exception], sqlstate: str | None, cause: WaitCause
) -> None:
    """L'appel n'a pas eu lieu : la panne est celle de la base, pas de la liste ni du courtier."""
    error = refused("quota")
    error.__cause__ = OperationalError("SELECT 1", {}, RefusedError(sqlstate))
    assert held_back(error) is cause


@pytest.mark.parametrize("orders", [None, BrokerError("lecture"), INCOMPLETE], ids=kind)
def test_nothing_leaves_without_the_positions(orders: Exception | None) -> None:
    bench = Bench()
    bench.broker.orders_error, bench.broker.positions_error = orders, BrokerDisconnectedError("terminal")
    assert bench.act() is False
    assert bench.issuer.calls == [] and bench.sent == [] and bench.still_due()


@pytest.mark.parametrize(("places", "unread"), [(2, 0), (1, 1)], ids=["deux places", "une seule"])
def test_a_full_quota_never_makes_a_close_wait_for_the_orders(places: int, unread: int) -> None:
    """La dernière place sert aux positions. Sans elles, rien ne part ; sans les ordres, la fermeture part."""
    bench, quota = Bench(), Quota(places)
    bench.sender._broker, bench.sender._brief = Metered(bench.clock, position(HELD), quota=quota), quota.patience.brief
    with capture_logs() as logs:
        assert bench.act() is True
    assert bench.sent == [bench.issuer.command]
    assert [entry["error_type"] for entry in events(logs, "runtime.exit_orders_unread")] == ["QuotaBusyError"] * unread
    assert not quota.slept


def test_an_unforeseen_defect_of_the_orders_still_goes_up() -> None:
    bench = Bench()
    bench.broker.orders_error = KeyError("défaut")
    with pytest.raises(KeyError):
        bench.act()
    assert bench.sent == []


@pytest.mark.parametrize(
    ("number", "doubted"),
    [(WAITING, False), (STOP_LIMIT, False), (CHANGING, False), (CLOSE_BY, True), (OTHER, True), (30, True)],
)
def test_the_book_keeps_the_numbers_that_will_be_positions(number: int, doubted: bool) -> None:
    """L'ordre en attente donnera son numéro à sa position : elle ne passe pas pour la nôtre, rouverte. Un ordre de type
    inconnu garde le doute."""
    bench = Bench()
    bench.broker.orders_error = INCOMPLETE
    assert bench.act() is True
    book = bench.recovery.book
    assert book is not None
    seen = PositionNumbers(ticket=number, identifier=number)
    assert bool(book.doubtful(A, HELD, [seen])) is doubted
