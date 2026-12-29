"""Une alerte sur un ordre en attente finit, puis revient dans l'heure : le propriétaire l'apprend de nouveau.

Vrais : la règle, la signature, le répartiteur, la recherche du sort, le courtier factice et le lecteur du journal du
service. Fictifs : la base et le journal des commandes. Sans sa fin, une alerte dure une heure pour ce lecteur, et la
suivante du même genre se tait. Résultat ``SIMULATED``, qui ne prouve rien sur XM.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace
from typing import Final

import pytest
from structlog.testing import capture_logs

from tests.control_path_support import MAGIC
from tests.fake_broker_support import GOLD
from tests.unit.test_control_service_resting_orders import OURS
from tests.unit.test_control_service_resting_orders import Bench as Resting
from tests.unit.test_notify_critical_lines import Log, log
from tests.unit.test_runtime_xm_cancels import Bench, bench
from traderia.control.exit_issuance import ExitRefusal, ExitRefusedError
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerError, BrokerOrder, BrokerRequest, OrderState, TradeAction
from traderia.core.signing import SignatureError
from traderia.mt5.fake_broker import FakeBroker, Timeout
from traderia.notify.critical_lines import ENDS, KNOWN

pytestmark = pytest.mark.unit
__all__ = ["bench", "log"]  # les deux montages

FOREIGN, UNCERTAIN = "resting_orders.foreign", "resting_orders.uncertain"
FILLED = "xm_cancels.order_filled"
TEN_MINUTES = 10 * 60
PASSES = 80  # la recherche du sort se répète après 10, 20, puis 40 secondes


def said(log: Log, bench: Bench, passes: int) -> list[str]:
    """Ce que le propriétaire reçoit pendant ces passages : les lignes du programme passent par le vrai lecteur."""
    with capture_logs() as lines:
        bench.run(passes)
    for line in lines:
        name, level = line["event"], line["log_level"]
        if name.partition(".")[0] in {"resting_orders", "xm_cancels"}:
            fields = {key: one for key, one in line.items() if key not in {"event", "log_level", "account_ref"}}
            log.write(name, level, **json.loads(json.dumps(fields)))
    return log.told()


def about(texts: list[str], line: str) -> list[str]:
    return [text for text in texts if KNOWN[line].text in text]


def ended(texts: list[str], line: str) -> bool:
    fact = KNOWN[line].text.partition(". ")[0]
    return any("C'est terminé" in text and fact in text for text in texts)


def removed_by_hand(bench: Bench) -> None:
    """Le propriétaire retire dans le terminal tout ce qui attend encore."""
    for order in bench.path.broker.open_orders():
        bench.path.broker.send(BrokerRequest(action=TradeAction.REMOVE, symbol=GOLD, order_ticket=order.ticket))


# --- chaque alerte : dite, finie, puis redite dans l'heure ------------------------------------------------------------


def no_room(bench: Bench, wrong: bool) -> None:
    bench.room = not wrong


def no_stop(bench: Bench, wrong: bool) -> None:
    bench.stopping, bench.emergency = False, True
    bench.stop_id = None if wrong else uuid7()


def orders_unread(bench: Bench, wrong: bool) -> None:
    bench.broker.orders_error = BrokerError("refusé") if wrong else None


def not_signed(bench: Bench, wrong: bool) -> None:
    bench.signing_error = ExitRefusedError(ExitRefusal.TARGET_GONE) if wrong else None


def signing_failed(bench: Bench, wrong: bool) -> None:
    bench.signing_error = SignatureError("clé absente") if wrong else None


def unanswered(bench: Bench, wrong: bool) -> None:
    if wrong:
        bench.path.broker.script_send(Timeout(executed=False))
    else:
        removed_by_hand(bench)


def history_unread(bench: Bench, wrong: bool) -> None:
    bench.broker.history_error = BrokerError("refusé") if wrong else None


def fate_unproven(bench: Bench, wrong: bool) -> None:
    bench.broker.late = wrong


def not_ours(bench: Bench, wrong: bool) -> None:
    if wrong:
        bench.rest(magic=MAGIC + 1)
    else:
        removed_by_hand(bench)


def not_certain(bench: Bench, wrong: bool) -> None:
    for order in bench.path.broker._orders.values():
        order.state = OrderState.STARTED if wrong else OrderState.PLACED


TROUBLES: Final[dict[str, Callable[[Bench, bool], None]]] = {
    "xm_cancels.no_room": no_room,
    "xm_cancels.waits_for_the_stop": no_stop,
    "xm_cancels.orders_unread": orders_unread,
    "xm_cancels.not_signed": not_signed,
    "xm_cancels.signing_failed": signing_failed,
    "xm_cancels.advice_alert": unanswered,
    "xm_cancels.history_unread": history_unread,
    "xm_cancels.fate_unproven": fate_unproven,
    FOREIGN: not_ours,
    UNCERTAIN: not_certain,
}


def test_every_alert_with_an_end_is_tried_here() -> None:
    assert set(TROUBLES) == {*ENDS["resting_orders.cleared"], *ENDS["xm_cancels.cleared"]}


@pytest.mark.parametrize("line", sorted(TROUBLES))
def test_an_alert_that_comes_back_within_the_hour_is_told_again(log: Log, bench: Bench, line: str) -> None:
    trouble = TROUBLES[line]
    for _ in range(2):
        bench.rest()
        bench.stopping = True
        trouble(bench, True)
        assert len(about(said(log, bench, 5), line)) == 1
        trouble(bench, False)
        assert ended(said(log, bench, PASSES), line)
        assert log.lines.open() == () and bench.cancels.due() == ()
        log.ticks.now += TEN_MINUTES


@pytest.mark.parametrize("line", sorted(TROUBLES))
def test_a_reading_that_misses_the_order_ends_nothing(
    log: Log, bench: Bench, monkeypatch: pytest.MonkeyPatch, line: str
) -> None:
    """L'ordre n'est plus dans la liste, et l'historique ne se lit pas : rien ne dit ce qu'il est devenu."""
    bench.rest()
    bench.stopping = True
    TROUBLES[line](bench, True)
    said(log, bench, 5)
    bench.broker.history_error = BrokerError("refusé")
    with monkeypatch.context() as patch:
        patch.setattr(FakeBroker, "open_orders", lambda _broker, **_: ())
        assert not any("terminé" in text for text in said(log, bench, PASSES))
    assert (KNOWN[line].fact or line) in {one.kind for one in log.lines.open()}


def test_an_uncertain_order_that_becomes_so_again_is_told_at_once() -> None:
    orders = Resting().orders
    with capture_logs() as lines:
        for state in (OrderState.STARTED, OrderState.PLACED, OrderState.STARTED):
            orders.decide((replace(OURS, state=state),), stopping=True)
    assert [line["event"] for line in lines] == [UNCERTAIN, "resting_orders.cleared", UNCERTAIN]


# --- une fin ne finit que ce qu'elle nomme ----------------------------------------------------------------------------


def test_the_end_of_one_alert_leaves_the_other_open(log: Log, bench: Bench) -> None:
    """Un ordre d'un autre programme attend toujours. Seul l'état de l'ordre incertain est redevenu clair."""
    ours, _ = bench.rest(), bench.rest(magic=MAGIC + 1)
    bench.stopping = True
    bench.path.broker._orders[ours].state = OrderState.STARTED
    texts = said(log, bench, 5)
    assert len(about(texts, FOREIGN)) == 1 and len(about(texts, UNCERTAIN)) == 1
    not_certain(bench, False)
    texts = said(log, bench, 5)
    assert ended(texts, UNCERTAIN) and not ended(texts, FOREIGN)
    assert [one.kind for one in log.lines.open()] == [FOREIGN]


def test_one_order_out_of_two_ends_nothing(log: Log, bench: Bench) -> None:
    first, second = bench.rest(), bench.rest()
    bench.stopping, bench.room = True, False
    said(log, bench, 2)
    bench.path.broker.send(BrokerRequest(action=TradeAction.REMOVE, symbol=GOLD, order_ticket=first))
    assert not ended(said(log, bench, PASSES), "xm_cancels.no_room")
    assert bench.left() == {second} and [one.kind for one in log.lines.open()] == ["xm_cancels.no_room"]


def test_an_uncertain_order_is_one_incident_whoever_saw_it_first(
    log: Log, bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vu d'abord à la relecture qui précède l'annulation, puis à chaque passage : il ne finit pas entre les deux."""
    bench.rest()
    bench.stopping = True

    def read_again(**_: object) -> tuple[BrokerOrder, ...]:
        return tuple(replace(one, state=OrderState.STARTED) for one in bench.path.broker.open_orders())

    with monkeypatch.context() as patch:
        patch.setattr(bench.broker, "open_orders", read_again)
        assert len(about(said(log, bench, 1), "xm_cancels.uncertain")) == 1
    not_certain(bench, True)
    assert said(log, bench, 5) == [] and [one.kind for one in log.lines.open()] == [UNCERTAIN]
    not_certain(bench, False)
    assert ended(said(log, bench, 5), UNCERTAIN) and log.lines.open() == ()


def test_an_order_out_of_the_way_does_not_end_the_doubt_about_another(
    log: Log, bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le premier était incertain à la relecture ; le second l'est encore quand le sort du premier se prouve."""
    bench.rest()
    bench.stopping = True

    def read_again(**_: object) -> tuple[BrokerOrder, ...]:
        return tuple(replace(one, state=OrderState.STARTED) for one in bench.path.broker.open_orders())

    with monkeypatch.context() as patch:
        patch.setattr(bench.broker, "open_orders", read_again)
        said(log, bench, 1)
    second = bench.rest()
    bench.path.broker._orders[second].state = OrderState.STARTED
    assert not ended(said(log, bench, 10), UNCERTAIN) and bench.left() == {second}
    not_certain(bench, False)
    assert ended(said(log, bench, 5), UNCERTAIN)


# --- un fait arrivé une fois ------------------------------------------------------------------------------------------


def test_a_second_order_filled_within_the_hour_is_told_too(log: Log, bench: Bench) -> None:
    """Un ordre exécuté n'a pas de fin à annoncer : le suivant est un cas de plus."""
    bench.stopping, bench.room = True, False
    for cases in (1, 2):
        ticket = bench.rest()
        said(log, bench, 1)
        bench.fill(ticket)
        [text] = about(said(log, bench, 5), FILLED)
        assert ("(2 cas)" in text) is (cases == 2)
        log.ticks.now += TEN_MINUTES


def test_the_same_order_filled_is_told_once(log: Log) -> None:
    for expected in (1, 0):
        log.write(FILLED, order_ticket=9_000_001, position_identifiers=[9_000_001])
        assert len(log.told()) == expected
