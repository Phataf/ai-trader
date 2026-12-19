"""Le banc du circuit de contrôle (``tests/control_path_support.py``) prend son compte en réglage, A par défaut.

Depuis T1, un ordre de recette (``ACCEPTANCE_TEST``) ne passe que sur le terminal R, en démo : le banc sur R le laisse
passer au volume minimal du symbole, le banc sur A le refuse (``acceptance_scope``). Rien ne change pour A par défaut.
Les commandes de gestion du banc (fermeture, resserrement du stop, annulation) sont signées pour le compte réglé.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from tests.control_path_support import CONFIG, Path, PathSettings, path_mandate
from tests.control_service_support import A, D
from tests.factories import strategy
from traderia.control.risk.sizing import ACCEPTANCE_ACCOUNT, RULE_ACCEPTANCE_SCOPE
from traderia.control_service.outcomes import Judged
from traderia.core.contracts import CommandStatus
from traderia.core.contracts.enums import Approach, OrderType

pytestmark = pytest.mark.unit

R = ACCEPTANCE_ACCOUNT
APPROACHES = (Approach.DETERMINISTIC, Approach.ACCEPTANCE_TEST)


def bench(account_ref: str) -> Path:
    return Path(
        PathSettings(
            mandate=path_mandate(account_refs=(account_ref,), allowed_approaches=APPROACHES),
            account_ref=account_ref,
        )
    )


def acceptance(path: Path) -> Any:
    return path.judge(source=strategy(Approach.ACCEPTANCE_TEST))


def failed(judged: Judged) -> set[str]:
    return {c.rule_id for d in (judged.risk, judged.compliance) for c in d.checks if not c.passed}


def test_the_default_bench_is_still_account_a() -> None:
    path = Path()
    assert path.account_ref == A
    assert path.settings.refs == frozenset({A})
    assert path.config is CONFIG
    assert path.intent().account_ref == A


def test_a_bench_on_r_names_r_everywhere() -> None:
    path = bench(R)
    assert path.settings.refs == frozenset({R})
    assert path.config.account_ref == R
    assert path.intent().account_ref == R
    assert path.duty(1).account_ref == R


def test_the_bench_on_r_lets_an_acceptance_order_through_at_the_symbol_minimum() -> None:
    path = bench(R)
    judged = acceptance(path)
    assert isinstance(judged, Judged), judged
    assert judged.account_ref == R
    assert not failed(judged)
    minimum = path.broker.symbol_info(path.intents[-1].symbol).volume_min
    assert judged.risk.volume_lots == minimum
    command = path.sign(path.intents[-1], judged)
    assert path.dispatcher().dispatch(command) is CommandStatus.FILLED


def test_the_bench_on_a_refuses_an_acceptance_order() -> None:
    judged = acceptance(bench(A))
    assert isinstance(judged, Judged), judged
    assert RULE_ACCEPTANCE_SCOPE in failed(judged)
    assert judged.risk.volume_lots is None


def test_the_default_bench_signs_its_management_commands_for_a() -> None:
    path = Path()
    path.enter()
    (held,) = path.broker.positions()
    assert path.closing(held).account_ref == A
    assert path.tightening(held, "1999.50").account_ref == A


def test_the_bench_on_r_signs_its_management_commands_for_r() -> None:
    path = bench(R)
    path.enter()
    (held,) = path.broker.positions()
    tighter = path.tightening(held, "1999.50")
    assert tighter.account_ref == R
    assert path.dispatcher().dispatch(tighter) is CommandStatus.SENT
    (moved,) = path.broker.positions()
    closing = path.closing(moved)
    assert closing.account_ref == R
    assert path.dispatcher().dispatch(closing) is CommandStatus.FILLED
    assert path.broker.positions() == ()


def test_the_bench_on_r_cancels_a_pending_order_for_r() -> None:
    path = bench(R)
    path.enter(
        order_type=OrderType.LIMIT,
        entry_price=D("1995.00"),
        stop_loss=D("1993.50"),
        pending_expires_at=path.clock.now() + timedelta(hours=8),
    )
    (order,) = path.broker.open_orders()
    cancel = path.cancelling(order)
    assert cancel.account_ref == R
    assert path.dispatcher().dispatch(cancel) is CommandStatus.SENT
    assert path.broker.open_orders() == ()


def test_the_bench_on_r_closes_through_the_exit_follow_up_for_r() -> None:
    path = bench(R)
    path.enter()
    (held,) = path.broker.positions()
    sent: list[Any] = []

    def send(command: Any) -> object:
        sent.append(command)
        return path.dispatcher().dispatch(command)

    path.exit_step(path.duty(held.ticket), send)
    assert [command.account_ref for command in sent] == [R]
    assert path.broker.positions() == ()
