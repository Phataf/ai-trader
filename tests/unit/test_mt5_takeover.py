"""Reprise contrôlée du bail par un successeur (plan v2.3 du bail, risque A) : machine à états pure, horloge monotone
du successeur seulement.

Le successeur B qui prend la génération n'envoie rien, ni entrée ni sortie, avant deux conditions, dans cet ordre :
80 s de silence monotone depuis la prise (20 s de fenêtre d'envoi + 60 s retenues pour H-MT5-SEND-TIMEOUT), une attente
qui ne prouve pas l'exclusion effective de l'ancien détenteur ; puis une réconciliation complète commencée après ce
silence et finie dans son budget de 60 s (tout ou rien). À 140 s sans fin de reprise, seuil d'alerte et non durée
maximale, alerte critique, répétée toutes les 5 minutes ; rien ne part à l'aveugle.
"""

from __future__ import annotations

import ast
import inspect

import pytest

from traderia.mt5 import takeover as module
from traderia.mt5.adapter import DEFAULT_TIMEOUT_MS
from traderia.mt5.lease_window import LEASE_SEND_WINDOW_SECONDS
from traderia.mt5.takeover import (
    RECONCILIATION_BUDGET_SECONDS,
    SILENCE_SECONDS,
    STALLED_ALERT_SECONDS,
    STALLED_REPEAT_SECONDS,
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


def started() -> Takeover:
    return start_takeover(8, taken_at=T0).takeover


def reconciled(
    *, start: float = T0 + 80, seconds: float = 10, complete: bool = True, unmatched: int = 0, exits_due: int = 2
) -> TakeoverStep:
    return record_reconciliation(
        started(),
        Reconciliation(started_at=start, finished_at=start + seconds, complete=complete, unmatched_commands=unmatched),
        exits_due=exits_due,
    )


def test_the_bounds_follow_the_send_window_and_the_retained_send_bound() -> None:
    # Borne retenue, égale au délai de connexion de l'adaptateur (passé à initialize), qu'aucun mécanisme n'impose à
    # order_send : ce test ne prouve qu'une égalité de valeurs.
    assert SILENCE_SECONDS == LEASE_SEND_WINDOW_SECONDS + DEFAULT_TIMEOUT_MS / 1000 == 80.0
    assert RECONCILIATION_BUDGET_SECONDS == 60.0
    assert STALLED_ALERT_SECONDS == 140.0
    assert STALLED_REPEAT_SECONDS == 300.0


def test_the_take_raises_a_warning_and_allows_nothing() -> None:
    step = start_takeover(8, taken_at=T0)
    assert [a.code for a in step.alerts] == [TakeoverCode.STARTED]
    assert step.alerts[0].generation == 8
    assert step.takeover.phase is TakeoverPhase.SILENCE
    assert (step.exits_allowed, step.entries_allowed, step.reconciliation_allowed) == (False, False, False)


@pytest.mark.parametrize("elapsed", [0.0, 20.0, 60.0, 79.999])
def test_nothing_is_sent_and_nothing_reconciled_before_eighty_seconds(elapsed: float) -> None:
    step = takeover_step(started(), now=T0 + elapsed)
    assert (step.exits_allowed, step.entries_allowed, step.reconciliation_allowed) == (False, False, False)
    assert step.alerts == ()


def test_the_end_of_the_silence_allows_the_reconciliation_only() -> None:
    step = takeover_step(started(), now=T0 + 80)
    assert step.reconciliation_allowed is True
    assert (step.exits_allowed, step.entries_allowed) == (False, False)


def test_a_database_clock_step_forward_does_not_shorten_the_silence() -> None:
    """La base a avancé de 20 s : B a pris le bail après 10 s seulement de silence réel de A. Le battement suivant de A
    est refusé par la génération (côté base). B attend quand même 80 s sur SA propre horloge monotone : un envoi que A
    aurait commencé sous une preuve encore valide a, à ce terme, atteint le courtier ou échoué, si la borne retenue
    tient."""
    takeover = started()
    assert "wall" not in inspect.signature(takeover_step).parameters  # aucune horloge murale, aucune heure de base
    assert takeover_step(takeover, now=T0 + 79.999).reconciliation_allowed is False
    assert takeover_step(takeover, now=T0 + 80).reconciliation_allowed is True


def test_a_monotonic_reading_before_the_take_proves_nothing() -> None:
    step = takeover_step(started(), now=T0 - 500)
    assert (step.exits_allowed, step.reconciliation_allowed) == (False, False)
    assert step.alerts == ()


def test_a_complete_reconciliation_within_budget_ends_the_takeover() -> None:
    step = reconciled(seconds=59.999, exits_due=3)
    assert step.takeover.phase is TakeoverPhase.DONE
    assert (step.exits_allowed, step.entries_allowed) == (True, True)
    [alert] = step.alerts
    assert alert.code is TakeoverCode.DONE
    assert alert.elapsed_seconds == pytest.approx(80 + 59.999)
    assert alert.exits_released == 3
    assert alert.unmatched_commands == 0
    later = takeover_step(step.takeover, now=T0 + 10_000)
    assert (later.exits_allowed, later.entries_allowed, later.alerts) == (True, True, ())


def test_an_unmatched_command_of_the_old_generation_keeps_entries_blocked() -> None:
    step = reconciled(unmatched=1)
    assert step.takeover.phase is TakeoverPhase.DONE
    assert (step.exits_allowed, step.entries_allowed) == (True, False)
    assert step.alerts[0].unmatched_commands == 1
    assert takeover_step(step.takeover, now=T0 + 10_000).entries_allowed is False


@pytest.mark.parametrize(
    ("start", "seconds", "complete"),
    [
        (T0 + 79.999, 10, True),  # commencée avant la fin du silence
        (T0 + 80, 60.001, True),  # budget dépassé
        (T0 + 80, 10, False),  # lecture incomplète
    ],
)
def test_a_reconciliation_out_of_order_over_budget_or_incomplete_is_discarded(
    start: float, seconds: float, complete: bool
) -> None:
    step = reconciled(start=start, seconds=seconds, complete=complete)
    assert step.takeover == started()  # tout ou rien : rien n'en reste
    assert (step.exits_allowed, step.entries_allowed) == (False, False)
    assert TakeoverCode.DONE not in [a.code for a in step.alerts]


def test_the_takeover_stalls_at_140_seconds_and_repeats_every_five_minutes() -> None:
    takeover = started()
    seen: list[float] = []
    for second in range(0, 1_000):
        step = takeover_step(takeover, now=T0 + second)
        takeover = step.takeover
        assert step.exits_allowed is False  # aucune sortie à l'aveugle
        if step.alerts:
            assert [a.code for a in step.alerts] == [TakeoverCode.STALLED]
            seen.append(step.alerts[0].elapsed_seconds)
    assert seen == [140.0, 440.0, 740.0]


def test_a_stalled_takeover_still_ends_on_a_good_reconciliation() -> None:
    takeover = takeover_step(started(), now=T0 + 150).takeover
    assert takeover.last_stalled_at == T0 + 150
    step = record_reconciliation(
        takeover,
        Reconciliation(started_at=T0 + 200, finished_at=T0 + 230, complete=True, unmatched_commands=0),
        exits_due=1,
    )
    assert step.takeover.phase is TakeoverPhase.DONE
    assert step.exits_allowed is True
    assert takeover_step(step.takeover, now=T0 + 10_000).alerts == ()


def test_the_codes_are_local_and_the_module_is_pure() -> None:
    assert {c.value for c in TakeoverCode} == {
        "LEASE_TAKEOVER_STARTED",
        "LEASE_TAKEOVER_STALLED",
        "LEASE_TAKEOVER_DONE",
        "LEASE_TAKEOVER_ENTRIES_BLOCKED",
    }
    tree = ast.parse(inspect.getsource(module))
    imported = {
        alias.name.split(".")[0] if isinstance(node, ast.Import) else (node.module or "")
        for node in ast.walk(tree)
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    assert imported <= {"__future__", "dataclasses", "enum", "typing", "traderia.mt5.lease_window"}
