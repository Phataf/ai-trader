"""Carnet des sorties illisible : un ordre d'ouverture en attente s'annule quand même.

Une annulation ne vient pas du carnet et n'y écrit rien. Les fermetures, elles, restent retenues : un carnet incohérent
ne se devine pas. Même banc que ``test_xm_recovery_fake_broker`` ; l'annulation y est un double, qui note seulement
qu'elle est demandée, puis la vraie, sur le banc de ``test_xm_order_filled_while_cancelled``. Courtier factice, résultat
``SIMULATED``.
"""

from __future__ import annotations

from pathlib import Path as FsPath

import pytest

from tests.control_service_support import A
from tests.fake_broker_support import START
from tests.unit.test_control_service_emergency_exits import CLOSE_ALL
from tests.unit.test_runtime_xm_exits import Cancels
from tests.unit.test_xm_order_filled_while_cancelled import Race, Service, race
from tests.unit.test_xm_recovery_fake_broker import Program, World
from traderia.control import exit_issuance
from traderia.control.exit_book import ReasonAdded
from traderia.control_service.loop import DueExit
from traderia.core.contracts.enums import CommandStatus, ManagementReason

pytestmark = pytest.mark.unit
__all__ = ["race"]  # le montage du banc de l'annulation

RESTING = DueExit(position_ticket=None, order_ticket=5, due_since=START)
NEVER_OPENED = ReasonAdded(account_ref=A, position_ticket=99, reason=ManagementReason.HOLDING_RULE, at=START)


@pytest.fixture
def base(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> World:
    built = World(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    return built


@pytest.mark.parametrize("readable", [True, False], ids=["carnet-lu", "carnet-illisible"])
def test_a_resting_order_is_cancelled_whatever_the_book_says(
    base: World, monkeypatch: pytest.MonkeyPatch, readable: bool
) -> None:
    cancels = Cancels()
    cancels.waiting = (RESTING,)
    monkeypatch.setattr("tests.unit.test_xm_recovery_fake_broker.Cancels", lambda: cancels)
    if not readable:
        base.book.append(NEVER_OPENED)
    held, program = base.hold(), Program(base)
    assert program.run(3)
    assert program.loop.view.exits_examined is readable  # illisible : le gardien ne doit jamais croire tout examiné
    assert set(cancels.acted) == {RESTING}
    assert base.held() == (frozenset() if readable else {held})  # sans carnet lisible, aucune fermeture ne part


@pytest.mark.parametrize("emergency", [True, False], ids=["arret-d-urgence", "arret-demande"])
def test_the_real_cancellation_leaves_alone_and_once(race: Race, emergency: bool) -> None:
    race.book.append(NEVER_OPENED)
    held, _ticket = race.hold(), race.rest()
    program = Service(race, proven=True)
    if emergency:
        race.stops.level = CLOSE_ALL
    else:
        program.loop.request_stop()
    views = program.passes(20)
    reason = ManagementReason.KILL_SWITCH if emergency else ManagementReason.PENDING_EXPIRY
    assert race.answers() == [(reason, CommandStatus.SENT)] and race.broker.open_orders() == ()
    assert race.really_held() == {held} and race.closes() == {None: 1}
    assert len(views) == 20 and not any(view.exits_examined or view.ended for view in views)
