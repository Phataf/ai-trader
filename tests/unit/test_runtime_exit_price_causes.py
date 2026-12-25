"""Une fermeture sans prix prêt dit pourquoi elle attend. Un prix absent n'est ni une panne du courtier, ni une panne
de la base : confondus, l'un ferait croire le compte en panne, l'autre cacherait une base trop lente."""

from __future__ import annotations

import pytest
from sqlalchemy.exc import OperationalError

from tests.unit.test_exit_alerts import Noted, RefusedError
from tests.unit.test_runtime_exit_sending import DUE_SINCE, HELD, A, Bench
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.loop import DueExit
from traderia.core.ports import BrokerDisconnectedError
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.runtime.exit_sending import SignedExitSender
from traderia.storage.db.budget import SharedBudgetUnavailableError

pytestmark = pytest.mark.unit


def quota_unwritten(sqlstate: str | None) -> SharedBudgetUnavailableError:
    error = SharedBudgetUnavailableError("quota")
    error.__cause__ = OperationalError("SELECT 1", {}, RefusedError(sqlstate))
    return error


@pytest.mark.parametrize(
    ("answer", "cause"),
    [
        (False, WaitCause.NO_PRICE),
        (BrokerDisconnectedError("coupure"), WaitCause.BROKER_DOWN),
        (QuotaBusyError("quota"), WaitCause.QUOTA_BUSY),
        (quota_unwritten("57014"), WaitCause.BASE_SLOW),
        (quota_unwritten(None), WaitCause.BASE_DOWN),
    ],
)
def test_a_close_without_a_price_says_why(answer: bool | Exception, cause: WaitCause) -> None:
    bench = Bench()
    alerts = Noted(bench.clock)

    def ready(symbol: str) -> bool:
        if isinstance(answer, Exception):
            raise answer
        return answer

    sender = SignedExitSender(
        account_ref=A,
        recovery=bench.recovery,
        broker=bench.broker,
        spec=bench.spec,
        issuer=bench.issuer,
        send=bench.send,
        read=bench.read,
        clock=bench.clock,
        alerts=alerts,
        price_ready=ready,
    )
    due = DueExit(position_ticket=HELD, order_ticket=None, due_since=DUE_SINCE)
    assert sender.attempt(due) == (False, cause)
    assert (alerts.causes, bench.issuer.calls, bench.sent) == ([cause], [], [])
