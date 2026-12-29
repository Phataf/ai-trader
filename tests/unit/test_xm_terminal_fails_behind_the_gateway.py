"""Une panne du terminal que le programme ne voit que d'un côté n'accuse jamais la base (ADR 0058, § 8).

La passerelle relit les positions pour se rouvrir, et garde l'erreur pour elle. Ici, le terminal refuse la première
lecture de chaque passage et répond aux suivantes : la passerelle reste fermée, alors que la base va bien. Compter ce
temps comme une coupure poserait l'arrêt « tout fermer » pour une panne qui ne vient pas d'elle.

Une commande que le terminal empêche de contrôler, elle, finit refusée : l'essai le prouve pour trois de ses lectures.
Service assemblé, avec sa boucle ; la base et le courtier sont factices. Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, NoReturn

import pytest

from tests.simulation_support import SESSION
from tests.unit.test_runtime_xm_failures import caused
from tests.unit.test_xm_assembly import ENOUGH, SLOW, Sent, Service, SessionWorld, sent, world
from tests.unit.test_xm_exit_write_refused import READ_ONLY
from traderia.control_service.base_outage import LIMIT
from traderia.control_service.xm_loop import XmState
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel
from traderia.core.ports import BrokerDisconnectedError, BrokerError
from traderia.mt5.dispatch import Command, Dispatcher
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.mt5.rate_limit import BudgetJournalError
from traderia.runtime.xm_failures import XmFailures
from traderia.storage.db.budget import SharedBudgetUnavailableError

pytestmark = pytest.mark.unit
__all__ = ["sent", "world"]  # les deux montages du service assemblé

PAST_THE_LIMIT = int(LIMIT.total_seconds()) // SLOW + 5  # passages


class FirstAnswerLost:
    """Au premier appel de chaque passage, le terminal lève ``error`` ; aux suivants, il répond."""

    def __init__(self, world: SessionWorld, patch: pytest.MonkeyPatch, error: Exception) -> None:
        self.failing, self.answered = True, 0
        self._at: datetime | None = None
        real = FakeBroker.positions

        def positions(broker: FakeBroker, **asked: Any) -> Any:
            now = world.clock.now()
            if self.failing and now != self._at:
                self._at = now
                raise error
            self.answered += 1
            return real(broker, **asked)

        patch.setattr(FakeBroker, "positions", positions)  # avant l'assemblage : les lectures y retiennent leur méthode


class SilentWhileSending:
    """Le terminal répond toujours, sauf à cette lecture, et seulement pendant qu'une commande part."""

    def __init__(self, patch: pytest.MonkeyPatch, read: str) -> None:
        self.failing, self.missed, self._sending = True, 0, False
        real, dispatch = getattr(FakeBroker, read), Dispatcher.dispatch

        def dispatched(dispatcher: Dispatcher, command: Command) -> CommandStatus:
            self._sending = True
            try:
                return dispatch(dispatcher, command)
            finally:
                self._sending = False

        def answer(broker: FakeBroker, **asked: Any) -> Any:
            if self.failing and self._sending:
                self.missed += 1
                raise BrokerError("lecture refusée")
            return real(broker, **asked)

        patch.setattr(Dispatcher, "dispatch", dispatched)  # avant l'assemblage, comme ci-dessus
        patch.setattr(FakeBroker, read, answer)


def level(world: SessionWorld) -> KillSwitchLevel | None:
    state = world.kill_switch.state(SESSION)
    return None if state is None else state.level


@pytest.mark.parametrize(
    "error",
    [
        BrokerError("positions refusées"),
        BrokerDisconnectedError("liaison"),
        QuotaBusyError("occupé"),
        ValueError("valeur illisible"),
    ],
    ids=["refus", "liaison", "quota-occupe", "valeur"],
)
def test_a_terminal_that_fails_only_behind_the_gateway_never_locks_the_account(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Gardien qualifié. La fermeture attend, son alerte des 60 secondes le dit, et rien d'autre ne se ferme."""
    terminal = FirstAnswerLost(world, monkeypatch, error)
    ticket, service = world.opens(stop_loss=None), Service(world)
    said = service.passes(PAST_THE_LIMIT, every=SLOW)
    assert len(said["gateway.rebuild_failed"]) == PAST_THE_LIMIT and terminal.answered >= PAST_THE_LIMIT
    assert "exit_alert.overdue" in said
    assert "base_outage.limit_reached" not in said and level(world) is KillSwitchLevel.NONE
    assert sent.requests == []
    terminal.failing = False
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1} and service.state is XmState.OPEN


@pytest.mark.parametrize(
    "error",
    [caused(SharedBudgetUnavailableError("refusé"), READ_ONLY), BudgetJournalError("budget partagé indisponible")],
    ids=["quota-refuse", "quota-absent"],
)
def test_the_same_reading_refused_by_the_base_still_locks_the_account(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """Témoin. Le quota partagé vit en base : c'est elle qui empêche la lecture, et la règle des 15 minutes vaut."""
    FirstAnswerLost(world, monkeypatch, error)
    world.opens(stop_loss=None)
    said = Service(world).passes(PAST_THE_LIMIT, every=SLOW)
    assert "base_outage.limit_reached" in said and level(world) is KillSwitchLevel.CLOSE_ALL_AND_LOCK
    assert sent.requests == []


@pytest.mark.parametrize(
    "read", ["account_info", "terminal_info", "positions"], ids=["compte", "terminal", "positions"]
)
def test_a_terminal_that_fails_the_check_of_every_command_never_locks_the_account(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch, read: str
) -> None:
    """Témoin. Le compte et le terminal se lisent au contrôle, les positions à la préparation. Chaque commande est
    refusée chez nous, la base a tout écrit, et la fermeture repart plus tard."""
    terminal = SilentWhileSending(monkeypatch, read)
    ticket, service = world.opens(stop_loss=None), Service(world)
    said = service.passes(PAST_THE_LIMIT, every=SLOW)
    assert terminal.missed > PAST_THE_LIMIT // 2 and "exit_alert.overdue" in said
    assert "base_outage.limit_reached" not in said and level(world) is KillSwitchLevel.NONE
    assert sent.requests == []
    terminal.failing = False
    service.passes(ENOUGH)
    assert sent.closes() == {ticket: 1}


def refused() -> NoReturn:
    raise BrokerError("refus")


def answered() -> None:
    """La lecture suivante réussit."""


@pytest.mark.parametrize("after", ["reading", "passage"])
def test_a_failed_reading_is_forgotten_by_the_next_reading_or_the_next_pass(after: str) -> None:
    failures = XmFailures(account_ref=SESSION, lease_taken=lambda: False)
    with pytest.raises(BrokerError):
        failures.noting("lecture", refused)
    assert failures.broker_failed("lecture") and not failures.broker_failed("autre")
    assert not failures.base_refused({"lecture"})
    forget: Callable[[], None] = failures.begin if after == "passage" else lambda: failures.noting("lecture", answered)
    forget()
    assert not failures.broker_failed("lecture")
