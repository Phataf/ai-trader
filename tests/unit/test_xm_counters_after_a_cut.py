"""Après une coupure de la base, seul repart de zéro le compteur dont la condition est de nouveau prouvée (ADR 0058).

Quatre durées courent en même temps : la coupure et la fermeture que la base est trop lente à écrire (§ 7), la liste des
ordres qui manque (§ 5, point 9) et la position sans stop dont l'entrée est sans réponse (§ 8). Un retour de la base ne
prouve ni la liste, ni le stop, ni que la fermeture est partie.

Vrais : la boucle, ses étapes, la lecture du compte, les sorties et les alertes. Fictifs : le terminal, la base et
l'envoi.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from structlog.testing import capture_logs

from tests.unit.test_runtime_exit_sending import events
from tests.unit.test_runtime_xm_exits import BARE, OURS
from tests.unit.test_xm_loop_without_orders import Whole, with_the_true_reading
from traderia.control.unprotected import EntryRecord
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.xm_loop import BaseLostError
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerError

pytestmark = pytest.mark.unit

MINUTE = 60
UNANSWERED = EntryRecord(
    symbol=BARE.symbol,
    side=BARE.side,
    status=CommandStatus.UNKNOWN,
    volume=BARE.volume,
    numbers_before=frozenset(),
)
"""L'entrée qui a ouvert la position sans stop, et dont la réponse s'est perdue."""


@pytest.fixture
def whole(monkeypatch: pytest.MonkeyPatch) -> Whole:
    return with_the_true_reading(monkeypatch)


def base_cut(whole: Whole, minutes: int) -> None:
    """La durée compte entre deux échecs : un de plus que les minutes voulues."""
    whole.fails["lease_beat"] = BaseLostError("liaison")
    each_minute(whole, minutes + 1)
    whole.fails.clear()


def each_minute(whole: Whole, passes: int) -> None:
    for _ in range(passes):
        whole.bench.later(MINUTE)
        whole.loop.run_once()


@pytest.mark.parametrize(("entire", "locks"), [(False, 1), (True, 0)], ids=["retour-bref", "passage-entier"])
def test_only_a_whole_pass_forgets_the_outage(whole: Whole, entire: bool, locks: int) -> None:
    """Neuf minutes, un retour, puis sept : l'arrêt « tout fermer » se pose à quinze."""
    whole.terminal.holds(OURS)
    whole.passes(3)
    base_cut(whole, 9)
    whole.answers["rebuild"] = entire
    with capture_logs() as logs:
        whole.passes(1)
    assert len(events(logs, "base_outage.ended")) == int(entire)
    whole.answers.clear()
    base_cut(whole, 7)
    assert whole.bench.locks == locks


@pytest.mark.parametrize(("read", "said"), [(False, 1), (True, 0)], ids=["encore-absente", "relue-entiere"])
def test_the_return_of_the_base_does_not_prove_the_list_of_orders(whole: Whole, read: bool, said: int) -> None:
    whole.terminal.holds(OURS)
    whole.passes(3)
    whole.terminal.orders_error = BrokerError("lecture")
    whole.passes(2)
    with capture_logs() as logs:
        base_cut(whole, 3)
        if read:
            whole.terminal.orders_error = None
            whole.passes(1)
            whole.terminal.orders_error = BrokerError("lecture")
        whole.passes(2)
    assert len(events(logs, "xm_reading.orders_unread")) == said


@pytest.mark.parametrize("stop_seen", [False, True], ids=["toujours-sans-stop", "stop-revu"])
def test_the_return_of_the_base_does_not_prove_the_stop(whole: Whole, stop_seen: bool) -> None:
    """Toujours sans stop à la première lecture : la fermeture est due aussitôt. Stop revu : l'attente recommence."""
    whole.bench.entries = [UNANSWERED]
    whole.terminal.holds(BARE)
    whole.passes(3)
    assert whole.tickets_due() == set()
    base_cut(whole, 3)
    if stop_seen:
        whole.terminal.holds(replace(BARE, stop_loss=OURS.stop_loss))
        whole.passes(1)
        whole.terminal.holds(BARE)
    whole.passes(2)
    assert whole.tickets_due() == (set() if stop_seen else {BARE.ticket})


@pytest.mark.parametrize(
    ("answer", "locks"),
    [((False, WaitCause.QUOTA_BUSY), 1), ((True, None), 0)],
    ids=["toujours-retenue", "partie"],
)
def test_a_whole_pass_does_not_prove_that_a_slow_close_has_left(
    whole: Whole, answer: tuple[bool, WaitCause | None], locks: int
) -> None:
    """Neuf minutes de lenteur, trois de coupure, un passage entier, puis trois de lenteur. Tant que la base la retient,
    aucun passage n'est entier : à celui-là, c'est le quota qui la retient, ou elle part."""
    whole.terminal.holds(BARE)
    whole.bench.answer = (False, WaitCause.BASE_SLOW)
    whole.passes(3)
    assert whole.tickets_due() == {BARE.ticket}
    each_minute(whole, 9)
    base_cut(whole, 3)
    whole.bench.answer = answer
    with capture_logs() as logs:
        whole.passes(1)
    assert len(events(logs, "base_outage.ended")) == 1 and whole.bench.locks == 0
    whole.bench.answer = (False, WaitCause.BASE_SLOW)
    each_minute(whole, 4)
    assert whole.bench.locks == locks


def test_one_whole_pass_forgets_the_outage_and_nothing_else(whole: Whole) -> None:
    whole.bench.entries = [UNANSWERED]
    whole.terminal.holds(BARE)
    whole.terminal.orders_error = BrokerError("lecture")
    whole.passes(3)
    with capture_logs() as logs:
        base_cut(whole, 9)
        whole.passes(1)
        assert whole.tickets_due() == {BARE.ticket}
        base_cut(whole, 7)
    assert whole.bench.locks == 0 and len(events(logs, "base_outage.ended")) == 1
    [unread] = events(logs, "xm_reading.orders_unread")
    assert unread["waited_seconds"] >= 9 * MINUTE
