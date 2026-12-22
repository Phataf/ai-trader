"""Ce que la passerelle d'un compte laisse partir (jalon 1.7.3, ``traderia.mt5.gateway``).

- **Reconstruction** : rien ne part, rien ne s'écrit, sorties comprises. Aucun envoi sans journal.
- **Sorties seules** : une commande du compte est sans issue certaine ; les sorties partent, les entrées non.
- **Ouverte** : tout ce que les contrôles acceptent, si le carnet des sorties est ouvert lui aussi.

Une écriture du journal en échec ou incertaine ramène à la reconstruction. Une sortie ne lit jamais le carnet.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from structlog.testing import capture_logs

from tests.dispatch_support import ENTRIES, REDUCTIONS, Answer, Command, closing, entry
from tests.factories import NOW, management
from tests.gateway_support import Desk, LostError, MemoryJournal, RefusedError, desk
from traderia.core.contracts.enums import CommandStatus
from traderia.mt5.dispatch import TransitionError
from traderia.mt5.gateway import GatewayClosedError, GatewayThreadError
from traderia.mt5.reconcile import ReconcileStatus

pytestmark = pytest.mark.unit

S = CommandStatus
Maker = Callable[[], Command]
every_command = pytest.mark.parametrize("make", [*ENTRIES, *REDUCTIONS])
every_exit = pytest.mark.parametrize("make", REDUCTIONS)
every_entry = pytest.mark.parametrize("make", ENTRIES)
PENDING_CALLS = ["unsettled", "expire", "reread"]


def nothing_leaves(the_desk: Desk, memory: MemoryJournal, *commands: Command) -> None:
    """Ni envoi, ni écriture, ni même lecture du journal : la commande reste en attente."""
    for command in commands:
        seen = len(memory.events)
        with pytest.raises(GatewayClosedError):
            the_desk.dispatcher.dispatch(command)
        assert memory.events[seen:] == []
        assert (memory.states[command.command_id], the_desk.sends(command)) == (S.PENDING, 0)


# --- reconstruction ---------------------------------------------------------------------------------------------------


@every_command
def test_a_new_gateway_lets_nothing_leave(make: Maker) -> None:
    command = make()
    the_desk, memory = desk(command, rebuilt=False)
    assert not the_desk.gateway.exits_open and not the_desk.gateway.entries_open
    nothing_leaves(the_desk, memory, command)


@every_command
def test_a_rebuilt_gateway_lets_a_command_leave_once(make: Maker) -> None:
    command = make()
    the_desk, _ = desk(command)
    assert the_desk.gateway.exits_open and the_desk.gateway.entries_open
    the_desk.dispatcher.dispatch(command)
    assert the_desk.sends(command) == 1


def test_the_rebuild_goes_in_this_order() -> None:
    """Issues d'abord, échéances ensuite, puis les positions : elles sont lues après la dernière écriture."""
    sending, overdue, waiting = closing(), management(expires_at=NOW + timedelta(seconds=1)), entry()
    the_desk, memory = desk(sending, overdue, waiting, rebuilt=False)
    memory.states[sending.command_id] = S.SENDING
    the_desk.clock.advance(2)
    assert the_desk.gateway.rebuild()
    assert memory.events == ["unsettled", "move:UNKNOWN", "expire", "reread", "unsettled"]
    assert [memory.states[c.command_id] for c in (sending, overdue, waiting)] == [S.UNKNOWN, S.EXPIRED, S.PENDING]


@pytest.mark.parametrize("step", [*PENDING_CALLS, "move:UNKNOWN"])
def test_a_rebuild_that_fails_keeps_everything_closed(step: str) -> None:
    left, exit_, order = closing(), closing(), entry()
    the_desk, memory = desk(left, exit_, order, rebuilt=False)
    memory.states[left.command_id] = S.SENDING
    if step == "reread":
        the_desk.unreadable = OSError
    else:
        memory.plan[step] = (LostError(), False)
    with capture_logs() as logs:
        assert not the_desk.gateway.rebuild()
    (log,) = [log for log in logs if log["event"] == "gateway.rebuild_failed"]
    assert (log["log_level"], log["account_ref"]) == ("critical", "xm-demo-a")
    assert log["error"] == ("OSError" if step == "reread" else "LostError")
    assert "adresse" not in str(logs)  # jamais le texte d'une erreur
    nothing_leaves(the_desk, memory, exit_, order)
    the_desk.unreadable = None
    assert the_desk.gateway.rebuild()  # l'essai suivant refait tout
    the_desk.dispatcher.dispatch(exit_)
    assert the_desk.sends(exit_) == 1


def test_a_command_that_surely_refuses_its_unknown_state_is_set_aside() -> None:
    """Une seule commande ne retient pas les sorties de tout le compte. Elle reste ``SENDING``, ne repart jamais et
    retient les entrées, comme une suite abîmée ; la reconstruction continue avec les suivantes."""
    left, other, exit_, order = closing(), closing(), closing(), entry()
    the_desk, memory = desk(left, other, exit_, order, rebuilt=False)
    memory.states[left.command_id] = memory.states[other.command_id] = S.SENDING
    memory.plan["move:UNKNOWN"] = (RefusedError(), False)
    with capture_logs() as logs:
        assert the_desk.gateway.rebuild()
    (log,) = [log for log in logs if log["event"] == "gateway.command_set_aside"]
    assert (log["log_level"], log["account_ref"]) == ("critical", "xm-demo-a")
    assert (log["command_id"], log["error"]) == (str(left.command_id), "RefusedError")
    assert [memory.states[c.command_id] for c in (left, other)] == [S.SENDING, S.UNKNOWN]
    assert the_desk.dispatcher.dispatch(order) is S.CANCELLED
    with pytest.raises(TransitionError):
        the_desk.dispatcher.dispatch(left)
    the_desk.dispatcher.dispatch(exit_)
    assert (the_desk.sends(left), the_desk.sends(exit_), the_desk.sends(order)) == (0, 1, 0)
    assert not the_desk.gateway.open_entries()


@pytest.mark.parametrize("late", [S.FILLED, S.UNKNOWN])
def test_a_refusal_explained_by_a_late_write_raises_no_alert(late: CommandStatus) -> None:
    """Une écriture dont la réponse s'est perdue peut aboutir juste après la lecture. La commande n'est alors plus
    ``SENDING`` : la dernière lecture décide seule, et rien n'annonce un blocage qui n'existe pas."""
    left, exit_ = closing(), closing()
    the_desk, memory = desk(left, exit_, rebuilt=False)
    memory.states[left.command_id] = S.SENDING
    memory.plan["move:UNKNOWN"] = (RefusedError(), False)
    the_desk.on_reread = lambda: memory.states.update({left.command_id: late})
    with capture_logs() as logs:
        assert the_desk.gateway.rebuild()
    assert "gateway.command_set_aside" not in [log["event"] for log in logs]
    assert the_desk.gateway.exits_open and the_desk.gateway.entries_open is (late is S.FILLED)


def test_a_command_set_aside_is_not_announced_when_the_last_reading_fails() -> None:
    left = closing()
    the_desk, memory = desk(left, rebuilt=False)
    memory.states[left.command_id] = S.SENDING
    memory.plan["move:UNKNOWN"] = (RefusedError(), False)
    the_desk.on_reread = lambda: memory.plan.update({"unsettled": (LostError(), False)})
    with capture_logs() as logs:
        assert not the_desk.gateway.rebuild()
    assert [log["event"] for log in logs] == ["gateway.rebuild_failed"]


def test_a_command_set_aside_is_tried_again_by_the_next_rebuild() -> None:
    left = closing()
    the_desk, memory = desk(left, rebuilt=False)
    memory.states[left.command_id] = S.SENDING
    memory.plan["move:UNKNOWN"] = (RefusedError(), False)
    assert the_desk.gateway.rebuild() and memory.states[left.command_id] is S.SENDING
    assert the_desk.gateway.rebuild() and memory.states[left.command_id] is S.UNKNOWN


def test_an_error_that_cannot_be_judged_stops_the_rebuild() -> None:
    left, exit_ = closing(), closing()
    memory = MemoryJournal(left, exit_)
    memory.states[left.command_id] = S.SENDING

    def unable(error: Exception) -> bool:
        raise ValueError("erreur illisible")

    the_desk = Desk(memory, memory.states, [left, exit_], events=memory.events, nothing_written=unable)
    memory.plan["move:UNKNOWN"] = (RefusedError(), False)
    assert not the_desk.gateway.rebuild()
    nothing_leaves(the_desk, memory, exit_)


@pytest.mark.parametrize("call", ["move", "rebuild", "open_entries"])
def test_another_thread_changes_nothing(call: str) -> None:
    """Une reconstruction pendant un envoi déclarerait inconnue l'issue d'un ordre en train de partir. Le fil de la
    première reconstruction est le seul admis ; l'appel d'un autre est un défaut, et la passerelle reste comme elle
    est."""
    exit_ = closing()
    the_desk, memory = desk(exit_)
    gateway = the_desk.gateway
    calls: dict[str, Callable[[], object]] = {
        "move": lambda: gateway.move(exit_.command_id, S.PENDING, S.SENDING, "autre fil"),
        "rebuild": gateway.rebuild,
        "open_entries": gateway.open_entries,
    }
    with ThreadPoolExecutor(max_workers=1) as other, pytest.raises(GatewayThreadError):
        other.submit(calls[call]).result(timeout=30)
    assert (memory.events, memory.states[exit_.command_id]) == ([], S.PENDING)
    assert gateway.exits_open and gateway.entries_open
    the_desk.dispatcher.dispatch(exit_)
    assert the_desk.sends(exit_) == 1


def test_nothing_leaves_while_the_rebuild_goes_on() -> None:
    exit_ = closing()
    the_desk, memory = desk(exit_)
    tried: list[bool] = []

    def meanwhile() -> None:
        nothing_leaves(the_desk, memory, exit_)
        tried.append(True)

    the_desk.on_reread = meanwhile
    assert the_desk.gateway.rebuild()
    assert tried == [True]


def test_a_closed_gateway_writes_nothing_even_after_a_reading() -> None:
    """Fermée entre la lecture d'une commande et son départ, elle n'écrit rien non plus."""
    exit_ = closing()
    the_desk, memory = desk(exit_, rebuilt=False)
    with pytest.raises(GatewayClosedError):
        the_desk.gateway.move(exit_.command_id, S.PENDING, S.SENDING, "appel au terminal")
    assert (memory.events, memory.states[exit_.command_id]) == ([], S.PENDING)


def test_a_rebuild_of_an_open_gateway_closes_it_first() -> None:
    exit_ = closing()
    the_desk, memory = desk(exit_)
    the_desk.unreadable = OSError
    assert not the_desk.gateway.rebuild()
    nothing_leaves(the_desk, memory, exit_)


# --- écriture en échec ou incertaine ----------------------------------------------------------------------------------


@every_command
@pytest.mark.parametrize("held", [False, True])
def test_an_uncertain_departure_closes_everything_and_sends_nothing(make: Maker, held: bool) -> None:
    command, exit_ = make(), closing()
    the_desk, memory = desk(command, exit_)
    memory.plan["move:SENDING"] = (LostError(), held)
    with capture_logs() as logs, pytest.raises(LostError):
        the_desk.dispatcher.dispatch(command)
    assert the_desk.sends(command) == 0
    (log,) = [log for log in logs if log["event"] == "gateway.closed"]
    assert (log["log_level"], log["account_ref"], log["error"]) == ("critical", "xm-demo-a", "LostError")
    nothing_leaves(the_desk, memory, exit_)
    assert the_desk.gateway.rebuild()
    assert memory.states[command.command_id] is (S.UNKNOWN if held else S.PENDING)
    the_desk.dispatcher.dispatch(exit_)
    assert the_desk.sends(exit_) == 1


@every_command
@pytest.mark.parametrize(("error", "held"), [(LostError, False), (LostError, True), (RefusedError, False)])
def test_an_outcome_that_is_not_written_closes_everything(make: Maker, error: type[Exception], held: bool) -> None:
    """La commande est partie. Même un refus certain laisse la base à ``SENDING`` : la reconstruction en fait une issue
    inconnue, et rien ne la renvoie."""
    command, exit_ = make(), closing()
    the_desk, memory = desk(command, exit_)
    the_desk.answer(command, Answer.REFUSED)
    memory.plan["move:REJECTED"] = (error(), held)
    with pytest.raises(error):
        the_desk.dispatcher.dispatch(command)
    nothing_leaves(the_desk, memory, exit_)
    assert the_desk.gateway.rebuild()
    assert memory.states[command.command_id] is (S.REJECTED if held else S.UNKNOWN)
    with pytest.raises(TransitionError):
        the_desk.dispatcher.dispatch(command)
    assert the_desk.sends(command) == 1


@every_command
def test_a_certain_refusal_before_the_departure_holds_the_entries_only(make: Maker) -> None:
    """Rien n'est écrit, rien n'est parti : les sorties continuent. Les entrées attendent une relecture du journal, car
    ce refus peut venir d'une commande que la passerelle ne connaissait pas."""
    command, exit_ = make(), closing()
    the_desk, memory = desk(command, exit_)
    memory.plan["move:SENDING"] = (RefusedError(), False)
    with pytest.raises(RefusedError):
        the_desk.dispatcher.dispatch(command)
    assert the_desk.gateway.exits_open and not the_desk.gateway.entries_open
    the_desk.dispatcher.dispatch(exit_)
    assert (the_desk.sends(command), the_desk.sends(exit_)) == (0, 1)
    assert the_desk.gateway.open_entries()


@every_command
def test_an_error_that_cannot_be_judged_closes_everything(make: Maker) -> None:
    """Dire si rien n'est écrit peut échouer aussi : dans le doute, tout se ferme, et l'erreur du journal reste celle
    que l'appelant reçoit."""
    command, exit_ = make(), closing()
    memory = MemoryJournal(command, exit_)

    def unable(error: Exception) -> bool:
        raise ValueError("erreur illisible")

    the_desk = Desk(memory, memory.states, [command, exit_], events=memory.events, nothing_written=unable)
    assert the_desk.gateway.rebuild()
    memory.plan["move:SENDING"] = (RefusedError(), False)
    with pytest.raises(RefusedError):
        the_desk.dispatcher.dispatch(command)
    assert the_desk.sends(command) == 0
    nothing_leaves(the_desk, memory, exit_)


def test_a_brutal_stop_during_a_write_closes_everything() -> None:
    first, exit_ = closing(), closing()
    the_desk, memory = desk(first, exit_)
    memory.plan["move:SENDING"] = (KeyboardInterrupt(), True)
    with pytest.raises(KeyboardInterrupt):
        the_desk.dispatcher.dispatch(first)
    nothing_leaves(the_desk, memory, exit_)


def test_a_state_that_cannot_be_read_sends_nothing_and_changes_nothing() -> None:
    first, exit_ = closing(), closing()
    the_desk, memory = desk(first, exit_)
    memory.plan["status"] = (LostError(), False)
    with pytest.raises(LostError):
        the_desk.dispatcher.dispatch(first)
    assert the_desk.sends(first) == 0
    the_desk.dispatcher.dispatch(exit_)
    assert the_desk.sends(exit_) == 1


# --- sorties seules ---------------------------------------------------------------------------------------------------


@every_entry
@pytest.mark.parametrize("lost", REDUCTIONS + ENTRIES)
def test_an_unknown_outcome_holds_the_entries_and_no_exit(make: Maker, lost: Maker) -> None:
    first, exit_, order = lost(), closing(), make()
    the_desk, _ = desk(first, exit_, order)
    the_desk.answer(first, Answer.LOST_EXECUTED)
    assert the_desk.dispatcher.dispatch(first) is S.UNKNOWN
    assert the_desk.gateway.exits_open and not the_desk.gateway.entries_open
    assert the_desk.dispatcher.dispatch(order) is S.CANCELLED  # gardée, elle partirait plus tard à un ancien prix
    the_desk.dispatcher.dispatch(exit_)
    assert (the_desk.sends(order), the_desk.sends(exit_), the_desk.sends(first)) == (0, 1, 1)
    assert not the_desk.gateway.open_entries()


def test_the_entries_open_again_once_every_outcome_is_settled() -> None:
    first, second, order = entry(), closing(), entry()
    the_desk, memory = desk(first, second, order, rebuilt=False)
    memory.states[first.command_id] = memory.states[second.command_id] = S.UNKNOWN
    assert the_desk.gateway.rebuild()
    assert the_desk.gateway.exits_open and not the_desk.gateway.entries_open
    the_desk.dispatcher.settle(first, ReconcileStatus.FILLED)
    assert not the_desk.gateway.open_entries()
    the_desk.dispatcher.settle(second, ReconcileStatus.FILLED)
    assert the_desk.gateway.open_entries()
    assert the_desk.dispatcher.dispatch(order) is S.FILLED


def test_an_unknown_outcome_is_not_settled_while_closed() -> None:
    first = entry()
    the_desk, memory = desk(first, rebuilt=False)
    memory.states[first.command_id] = S.UNKNOWN
    with pytest.raises(GatewayClosedError):
        the_desk.dispatcher.settle(first, ReconcileStatus.FILLED)
    assert memory.states[first.command_id] is S.UNKNOWN


def test_a_damaged_command_holds_the_entries_and_no_exit() -> None:
    broken, exit_, order = closing(), closing(), entry()
    the_desk, memory = desk(broken, exit_, order, rebuilt=False)
    memory.damaged.add(broken.command_id)
    assert the_desk.gateway.rebuild()
    assert "move:UNKNOWN" not in memory.events  # aucun état ne s'en déduit : rien ne s'écrit à sa suite
    assert the_desk.dispatcher.dispatch(order) is S.CANCELLED
    the_desk.dispatcher.dispatch(exit_)
    assert the_desk.sends(exit_) == 1


def test_the_entries_do_not_open_on_a_closed_gateway() -> None:
    the_desk, memory = desk(entry(), rebuilt=False)
    assert not the_desk.gateway.open_entries()
    assert memory.events == []


def test_the_entries_stay_closed_when_the_journal_cannot_be_read() -> None:
    first, exit_ = entry(), closing()
    the_desk, memory = desk(first, exit_)
    the_desk.answer(first, Answer.LOST_NOTHING)
    the_desk.dispatcher.dispatch(first)
    memory.plan["unsettled"] = (LostError(), False)
    with capture_logs() as logs:
        assert not the_desk.gateway.open_entries()
    assert [(log["event"], log["error"]) for log in logs] == [("gateway.entries_unreadable", "LostError")]
    the_desk.dispatcher.dispatch(exit_)
    assert the_desk.sends(exit_) == 1


# --- accord avec le carnet des sorties et le contrôle d'entrée --------------------------------------------------------


@every_entry
@pytest.mark.parametrize("book", [False, OSError])
def test_the_book_that_is_not_open_holds_the_entries(make: Maker, book: bool | type[Exception]) -> None:
    order = make()
    the_desk, _ = desk(order)
    the_desk.book = book
    assert the_desk.dispatcher.dispatch(order) is S.CANCELLED
    assert the_desk.sends(order) == 0


@every_exit
@pytest.mark.parametrize("book", [False, OSError])
def test_an_exit_never_reads_the_book(make: Maker, book: bool | type[Exception]) -> None:
    exit_ = make()
    the_desk, memory = desk(exit_)
    the_desk.book, the_desk.gate = book, ("gardien silencieux",)
    the_desk.dispatcher.dispatch(exit_)
    assert the_desk.sends(exit_) == 1
    assert not {"book", "gate"} & set(memory.events)


def test_a_rebuilt_gateway_does_not_open_the_book() -> None:
    """Chacun des deux dit « ouvert » pour lui seul : la reconstruction de l'un n'ouvre pas l'autre."""
    order = entry()
    the_desk, _ = desk(order)
    the_desk.book = False
    assert the_desk.gateway.rebuild() and the_desk.gateway.entries_open
    assert the_desk.dispatcher.dispatch(order) is S.CANCELLED


def test_the_doubts_of_the_entry_gate_still_hold() -> None:
    order = entry()
    the_desk, _ = desk(order)
    the_desk.gate = ("gardien silencieux",)
    assert the_desk.gateway.entry_doubts("xm-demo-a") == ("gardien silencieux",)
    assert the_desk.dispatcher.dispatch(order) is S.CANCELLED


def test_the_entry_gate_is_read_last_and_only_when_it_can_decide() -> None:
    """Une entrée déjà retenue ne lit pas les fichiers du gardien."""
    the_desk, memory = desk(entry())
    assert the_desk.gateway.entry_doubts("xm-demo-a") == ()
    assert memory.events == ["book", "gate"]
    the_desk.book = False
    memory.events.clear()
    assert the_desk.gateway.entry_doubts("xm-demo-a") == ("carnet des sorties non ouvert",)
    assert memory.events == ["book"]


def test_the_entry_of_another_account_is_held() -> None:
    the_desk, memory = desk(entry())
    assert the_desk.gateway.entry_doubts("xm-demo-b") == ("compte que cette passerelle ne tient pas",)
    assert memory.events == []
