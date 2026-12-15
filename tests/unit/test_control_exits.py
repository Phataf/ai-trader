"""Suivi d'une sortie décidée, jusqu'à la disparition constatée de la position (jalon 1.7.2).

Une commande de fermeture peut finir refusée sans que rien soit parti (quota, liaison, échéance). La sortie, elle,
reste due : seule une lecture où la position n'est plus là la termine. Une nouvelle tentative est toujours une
nouvelle décision et une nouvelle commande ; une issue inconnue se réconcilie d'abord.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from itertools import product
from uuid import UUID

import pytest

from tests.factories import NOW
from traderia.control.exits import (
    RETRY_CEILING,
    CommandReading,
    ExitAdvice,
    ExitDuty,
    ExitStep,
    IssuedExit,
    PositionsReading,
    next_step,
)
from traderia.core.contracts.enums import CommandStatus, ManagementReason
from traderia.core.ids import uuid7

pytestmark = pytest.mark.unit

S = CommandStatus
TICKET = 555
REFUSED = (S.REJECTED, S.EXPIRED, S.CANCELLED, S.FAILED)


def at(seconds: float) -> datetime:
    return NOW + timedelta(seconds=seconds)


def still_there(seconds: float) -> PositionsReading:
    return PositionsReading(at=at(seconds), tickets=frozenset({TICKET, 9}))


def gone(seconds: float) -> PositionsReading:
    return PositionsReading(at=at(seconds), tickets=frozenset({9}))


def reading(status: CommandStatus, seconds: float = 1, reason: str = "") -> CommandReading:
    return CommandReading(status=status, at=at(seconds), reason=reason)


def advise(
    seen: CommandReading | None,
    now: float,
    positions: Callable[[float], PositionsReading] | None = still_there,
    commands: int = 1,
) -> ExitAdvice:
    """Avis à ``now`` pour une sortie qui a déjà reçu ``commands`` commandes, toutes lues ``seen``."""
    issued = tuple(IssuedExit(command_id=uuid7(), expires_at=at(30)) for _ in range(commands))
    duty = ExitDuty(
        account_ref="xm-demo-a", position_ticket=TICKET, reason=ManagementReason.RISK_ENGINE, commands=issued
    )
    found = None if positions is None else positions(now)
    return next_step(duty, positions=found, read=lambda _: seen, now=at(now))


def test_a_new_duty_asks_for_a_first_command() -> None:
    advice = advise(None, 0, commands=0)
    assert advice.step is ExitStep.ISSUE and not advice.alert


@pytest.mark.parametrize("status", REFUSED)
def test_a_refused_close_alerts_and_asks_for_a_new_command(status: CommandStatus) -> None:
    advice = advise(reading(status, reason="quota indisponible"), 5)
    assert advice.step is ExitStep.ISSUE and advice.alert
    assert "quota indisponible" in advice.why  # le motif arrive jusqu'au service de contrôle


def test_repeated_refusals_slow_down_but_never_give_up() -> None:
    refused = reading(S.REJECTED, 0, "marché fermé")
    previous = 0
    for refusals in range(1, 40):
        delay = next(d for d in range(61) if advise(refused, d, commands=refusals).step is ExitStep.ISSUE)
        assert previous <= delay
        previous = delay
    assert previous == RETRY_CEILING.total_seconds() == 60  # un marché fermé n'est pas martelé


def test_waiting_after_a_refusal_says_until_when() -> None:
    advice = advise(reading(S.REJECTED, 0, "marché fermé"), 0.5, commands=6)
    assert advice.step is ExitStep.WAIT and advice.alert
    assert advice.not_before is not None and at(0.5) < advice.not_before <= at(60)


@pytest.mark.parametrize("later", [2, 60, 86_400])
def test_an_unknown_close_is_reconciled_and_never_doubled(later: int) -> None:
    advice = advise(reading(S.UNKNOWN, reason="réponse perdue"), later)
    assert advice.step is ExitStep.RECONCILE and advice.alert


@pytest.mark.parametrize("seen", [None, reading(S.PENDING, 0)])
def test_a_command_never_picked_up_is_replaced_once_expired(seen: CommandReading | None) -> None:
    # passerelle arrêtée : elle n'enverra plus une commande échue, une nouvelle est donc sans danger
    assert advise(seen, 29).step is ExitStep.WAIT
    late = advise(seen, 31)
    assert late.step is ExitStep.ISSUE and late.alert


def test_a_command_being_sent_is_never_replaced() -> None:
    early = advise(reading(S.SENDING), 2)
    assert early.step is ExitStep.WAIT and not early.alert
    stuck = advise(reading(S.SENDING), 40)
    assert stuck.step is ExitStep.WAIT and stuck.alert


@pytest.mark.parametrize("status", [S.FILLED, S.PARTIALLY_FILLED])
def test_what_remains_after_an_execution_is_closed_too(status: CommandStatus) -> None:
    executed = reading(status, 2)
    before = advise(executed, 3, positions=lambda _: still_there(1))  # positions lues avant l'exécution : relire
    assert before.step is ExitStep.WAIT
    assert advise(executed, 3).step is ExitStep.ISSUE


def test_an_accepted_close_without_execution_is_reconciled() -> None:
    assert advise(reading(S.SENT), 5).step is ExitStep.RECONCILE


@pytest.mark.parametrize("seen", [None, reading(S.REJECTED, 0, "liaison coupée")])
def test_unreadable_positions_keep_the_duty_open(seen: CommandReading | None) -> None:
    advice = advise(seen, 90, positions=None)
    assert advice.step is ExitStep.WAIT and advice.alert  # sans côté ni volume lus, aucune commande ne se construit


@pytest.mark.parametrize("status", [None, *S])
def test_only_a_reading_without_the_position_ends_the_duty(status: CommandStatus | None) -> None:
    seen = None if status is None else reading(status)
    for later, positions in product((2, 45, 86_400), (still_there, None)):
        assert advise(seen, later, positions=positions).step is not ExitStep.DONE
    assert advise(seen, 2, positions=gone).step is ExitStep.DONE


def test_an_exit_decided_by_a_strategy_is_not_tracked_yet() -> None:
    # elle exige une nouvelle intention et de nouvelles décisions à chaque essai : ADR 0039, pas encore approuvé
    with pytest.raises(ValueError, match="0039"):
        ExitDuty(account_ref="xm-demo-a", position_ticket=TICKET, reason=ManagementReason.INTENT, commands=())


def test_the_last_command_decides() -> None:
    first, second = uuid7(), uuid7()
    seen: dict[UUID, CommandReading] = {first: reading(S.REJECTED), second: reading(S.SENDING, 4)}
    duty = ExitDuty(
        account_ref="xm-demo-a",
        position_ticket=TICKET,
        reason=ManagementReason.RISK_ENGINE,
        commands=tuple(IssuedExit(command_id=c, expires_at=at(30)) for c in (first, second)),
    )
    assert next_step(duty, positions=still_there(5), read=seen.get, now=at(5)).step is ExitStep.WAIT
