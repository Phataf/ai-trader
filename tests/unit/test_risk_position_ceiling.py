"""Six positions et ordres en attente au plus par compte, comptés ensemble, quel que soit le mandat signé (décision du
propriétaire du 2026-12-27).

Le moteur de risque et l'assemblage de ses lectures sont les vrais. Rien n'est lu chez un courtier.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import World, resting, signed
from tests.factories import NOW, intent, mandate
from tests.factories import account as snapshot
from tests.unit.test_compliance_rules import position
from tests.unit.test_control_service_judge import decided, failed_rules
from tests.unit.test_risk_assemble import LIMITS, exposure, readings
from tests.unit.test_risk_engine import FINGERPRINT
from traderia.control.risk.assemble import MandateReading, PendingOrder, risk_context
from traderia.control.risk.engine import RiskEngine
from traderia.control.risk.rules import RULE_MAX_POSITIONS, RiskSettings, check_positions
from traderia.control_service.position_ceiling import PositionCeiling
from traderia.core.contracts import Mandate, RiskLimits
from traderia.core.provenance import EnvironmentKind

pytestmark = pytest.mark.unit

A = "xm-demo-a"
ABOVE, WITHIN = "position_ceiling.mandate_above", "position_ceiling.mandate_within"


def allowing(positions: int) -> RiskLimits:
    return RiskLimits(risk_per_trade=Decimal("0.02"), max_positions=positions)


def refusal(allowed: int, positions: int, pending: int = 0, settings: RiskSettings | None = None) -> str | None:
    """Le motif de la règle du nombre de positions ; ``None`` : elle laisse passer."""
    read = readings(
        mandate=MandateReading(mandate=mandate(limits=allowing(allowed)), sha256=FINGERPRINT),
        exposure=exposure(
            account=snapshot(positions=tuple(position(position_ticket=one + 1) for one in range(positions))),
            pending_orders=tuple(PendingOrder(ticket=100 + one, comment="") for one in range(pending)),
        ),
    )
    context = risk_context(
        intent(),
        read,
        now=NOW,
        environment=EnvironmentKind.SIMULATION,
        limits=LIMITS,
        settings=settings or RiskSettings(),
    )
    [check] = [one for one in RiskEngine().evaluate(intent(), context).checks if one.rule_id == RULE_MAX_POSITIONS]
    return None if check.passed else check.detail


@pytest.mark.parametrize(
    ("allowed", "positions", "pending"), [(20, 5, 0), (20, 3, 2), (20, 0, 5), (6, 5, 0), (2, 1, 0)]
)
def test_an_entry_passes_below_the_ceiling_and_the_mandate(allowed: int, positions: int, pending: int) -> None:
    assert refusal(allowed, positions, pending) is None


@pytest.mark.parametrize(("positions", "pending"), [(6, 0), (3, 3), (0, 6), (9, 0)])
def test_the_seventh_is_refused_whatever_the_mandate_allows(positions: int, pending: int) -> None:
    detail = refusal(20, positions, pending)
    assert detail is not None and "plafond du compte" in detail and "6 positions" in detail


def test_a_smaller_mandate_still_decides() -> None:
    detail = refusal(2, 2)
    assert detail is not None and "plafond du compte" not in detail


def test_a_setting_lowers_the_ceiling_and_none_raises_it() -> None:
    lower = RiskSettings(max_account_positions=3)
    assert refusal(20, 2, settings=lower) is None
    detail = refusal(20, 3, settings=lower)
    assert detail is not None and "3 positions" in detail
    assert RiskSettings().max_account_positions == 6
    for bad in (0, 7, 20):
        with pytest.raises(ValueError, match="hors bornes"):
            RiskSettings(max_account_positions=bad)


def test_a_caller_that_gives_no_setting_keeps_the_ceiling() -> None:
    assert check_positions(open_positions=5, limits=allowing(20)).passed
    assert not check_positions(open_positions=6, limits=allowing(20)).passed


@pytest.mark.parametrize(("orders", "refuses"), [(5, False), (6, True)])
def test_the_judge_of_the_service_applies_it_to_what_the_account_shows(orders: int, refuses: bool) -> None:
    world = World(mandate=signed(limits=allowing(20)), orders=tuple(resting(ticket=700 + one) for one in range(orders)))
    assert (RULE_MAX_POSITIONS in failed_rules(decided(world))) is refuses


# --- le mandat lui-même -----------------------------------------------------------------------------------------------


class Bench:
    def __init__(self) -> None:
        self.now = 0.0
        self.ceiling = PositionCeiling(A, ceiling=6, monotonic=lambda: self.now)

    def judge(self, one: Mandate | None, *, after: float = 2.0) -> list[str]:
        self.now += after
        with capture_logs() as logs:
            self.ceiling.judge(one)
        return [str(line["event"]) for line in logs]


def test_a_mandate_above_the_ceiling_is_named_with_its_number() -> None:
    bench = Bench()
    with capture_logs() as logs:
        bench.ceiling.judge(mandate(limits=allowing(10)))
    [line] = logs
    assert (line["event"], line["log_level"], line["account_ref"]) == (ABOVE, "critical", A)
    assert (line["mandate_id"], line["mandate_version"]) == ("m1-demo", 1)
    assert (line["mandate_positions"], line["ceiling"]) == (10, 6)
    assert bench.ceiling.doubts() == ("mandat à 10 positions, 6 au plus par compte",)


def test_a_mandate_of_exactly_six_is_within_and_said_once_after_the_start() -> None:
    """Le service d'avant a peut-être dit l'alerte : sa fin s'écrit au premier mandat relu, jamais avant."""
    bench, six = Bench(), mandate(limits=allowing(6))
    assert bench.judge(None) == []
    assert bench.judge(six) == [WITHIN] and bench.ceiling.doubts() == ()
    assert bench.judge(six) == [] and bench.judge(mandate(limits=allowing(2))) == []


def test_it_is_said_again_every_five_minutes_and_at_once_for_another_mandate() -> None:
    bench, ten = Bench(), mandate(limits=allowing(10))
    assert bench.judge(ten) == [ABOVE]
    assert bench.judge(ten, after=299) == [] and bench.judge(ten, after=1) == [ABOVE]
    assert bench.judge(mandate(limits=allowing(8))) == [ABOVE]


def test_no_mandate_read_proves_no_end() -> None:
    """Aucun mandat, deux mandats ou une lecture en échec : la cause est peut-être toujours là."""
    bench = Bench()
    bench.judge(mandate(limits=allowing(10)))
    assert bench.judge(None) == [] and bench.ceiling.doubts() != ()
    assert bench.judge(mandate(limits=allowing(6))) == [WITHIN] and bench.ceiling.doubts() == ()
    assert bench.judge(mandate(limits=allowing(6))) == []
