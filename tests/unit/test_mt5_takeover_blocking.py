"""Reprise du bail (plan v2.3) : le blocage des entrées est préservé tant qu'une commande n'est pas rapprochée.

Une reprise terminée avec une commande de l'ancienne génération non rapprochée lève une alerte critique
(``LEASE_TAKEOVER_ENTRIES_BLOCKED``) en plus de ``LEASE_TAKEOVER_DONE``, qui n'est qu'une information. Ensuite, aucun
pas, aucune alerte, aucune durée écoulée et aucune réconciliation proposée à la reprise terminée ne lève le blocage :
le lever appartient au rapprochement de la commande (0048-FIN), hors de la machine de reprise. Les sorties dues partent.

Les 140 s sont un seuil d'alerte, pas une durée maximale : une reprise qui ne finit pas n'autorise rien, à aucun
instant.
"""

from __future__ import annotations

import pytest

from traderia.mt5.takeover import (
    SILENCE_SECONDS,
    STALLED_ALERT_SECONDS,
    Reconciliation,
    Takeover,
    TakeoverCode,
    TakeoverPhase,
    TakeoverStep,
    record_reconciliation,
    start_takeover,
    takeover_step,
)

pytestmark = pytest.mark.unit

T0 = 1_000.0  # instant monotone de la prise par B
DAY = 86_400.0


def started() -> Takeover:
    return start_takeover(8, taken_at=T0).takeover


def ended(*, unmatched: int, exits_due: int = 2) -> TakeoverStep:
    start = T0 + SILENCE_SECONDS
    return record_reconciliation(
        started(),
        Reconciliation(started_at=start, finished_at=start + 10, complete=True, unmatched_commands=unmatched),
        exits_due=exits_due,
    )


@pytest.mark.parametrize("unmatched", [1, 3])
def test_an_end_with_an_unmatched_command_raises_a_critical_blocked_alert(unmatched: int) -> None:
    step = ended(unmatched=unmatched)
    assert step.takeover.phase is TakeoverPhase.DONE
    assert [a.code for a in step.alerts] == [TakeoverCode.DONE, TakeoverCode.ENTRIES_BLOCKED]
    blocked = step.alerts[1]
    assert blocked.generation == 8
    assert blocked.unmatched_commands == unmatched
    assert (step.exits_allowed, step.entries_allowed) == (True, False)


def test_a_clean_end_raises_no_blocked_alert() -> None:
    step = ended(unmatched=0)
    assert [a.code for a in step.alerts] == [TakeoverCode.DONE]
    assert step.entries_allowed is True


def test_the_block_survives_every_later_step_past_every_alert_threshold() -> None:
    takeover = ended(unmatched=1).takeover
    instants = [T0 + SILENCE_SECONDS + 10 + s for s in (0.0, 1.0, STALLED_ALERT_SECONDS, 300.0, 3_600.0)]
    instants += [T0 + k * DAY for k in (1, 2, 7, 30)]
    for now in instants:
        step = takeover_step(takeover, now=now)
        takeover = step.takeover
        assert (step.exits_allowed, step.entries_allowed) == (True, False), now
        assert step.alerts == ()  # le blocage a été signalé à la fin ; aucun pas ne le lève ni ne le rejoue
        assert takeover.unmatched_commands == 1


@pytest.mark.parametrize("unmatched", [0, 1])
def test_a_later_reconciliation_offered_to_an_ended_takeover_lifts_nothing(unmatched: int) -> None:
    takeover = ended(unmatched=1).takeover
    later = T0 + DAY
    step = record_reconciliation(
        takeover,
        Reconciliation(started_at=later, finished_at=later + 5, complete=True, unmatched_commands=unmatched),
        exits_due=4,
    )
    assert step.takeover == takeover
    assert (step.exits_allowed, step.entries_allowed) == (True, False)
    assert step.alerts == ()
    assert takeover_step(step.takeover, now=later + DAY).entries_allowed is False


def test_the_alert_threshold_is_not_a_maximum_wait() -> None:
    """Sans réconciliation valide, rien n'est autorisé, ni avant ni bien après le seuil d'alerte de 140 s."""
    takeover = started()
    for now in (T0 + STALLED_ALERT_SECONDS, T0 + STALLED_ALERT_SECONDS + 1, T0 + DAY, T0 + 7 * DAY):
        step = takeover_step(takeover, now=now)
        takeover = step.takeover
        assert (step.exits_allowed, step.entries_allowed) == (False, False), now
        assert takeover.phase is not TakeoverPhase.DONE


def test_the_silence_is_a_wait_not_a_proof_and_keeps_its_value() -> None:
    assert SILENCE_SECONDS == 80.0
    assert STALLED_ALERT_SECONDS == 140.0
    assert TakeoverPhase.SILENCE.value == "silence"
    assert TakeoverCode.ENTRIES_BLOCKED.value == "LEASE_TAKEOVER_ENTRIES_BLOCKED"
