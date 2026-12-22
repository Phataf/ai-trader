"""Le service simulé de bout en bout : la vraie composition, du début à la fin, sur une base en mémoire."""

from __future__ import annotations

from base64 import b64encode
from collections.abc import Iterable, Mapping
from datetime import timedelta
from decimal import Decimal
from hashlib import sha256
from io import StringIO
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
import structlog
from pydantic import ValidationError
from sqlalchemy import Connection

from tests.factories import management
from tests.simulated_service_support import PASS, Bench, MemoryJournal
from tests.simulation_support import KEYS, OWNER, OWNER_KEY_ID, SESSION
from traderia.config.accounts import simulated_login
from traderia.control.exit_book import ExitEvent, ExitOpened, ExitStoreError
from traderia.control.kill_switch import initialise_journal
from traderia.control.registry import RegistryRefusedError
from traderia.control.risk import rules
from traderia.control_service.outcomes import NotJudgedCode
from traderia.control_service.simulated_run import Phase
from traderia.control_service.simulated_session import EndKind
from traderia.control_service.simulated_start import SessionBusyError, SessionNotNamedError, StartRefusedError
from traderia.core.contracts import (
    HoldingRules,
    KillSwitchCommand,
    ManagementCommand,
    OrderCommand,
    OrderType,
    RearmDocument,
    RiskLimits,
    Side,
)
from traderia.core.contracts.enums import (
    CommandStatus,
    KillSwitchLevel,
    KillSwitchOrigin,
    ManagementAction,
    ManagementReason,
)
from traderia.core.ids import uuid7
from traderia.core.ports import TradeRetcode
from traderia.core.signing import seal
from traderia.mt5.fake_broker import ForceRetcode, Timeout
from traderia.mt5.guardian_bridge import GuardianFiles
from traderia.mt5.simulation_stop import simulation_journal, simulation_kill_switch
from traderia.observability.logging import configure_logging
from traderia.runtime.simulated_service import RunningSession
from traderia.storage.db.command_journal import CommandJournalError, CommandState
from traderia.storage.db.service_states import BeatStatus

pytestmark = pytest.mark.unit

SECOND = "sim-s02"
FILLED = CommandStatus.FILLED


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path)


def test_a_session_trades_stops_and_leaves_the_place_to_the_next_one(bench: Bench) -> None:
    bench.sign(SESSION)
    bench.sign(SECOND)  # d'avance
    running = bench.service().start(SESSION)
    bench.run(running, 2)

    bench.publish(SESSION)
    bench.run(running, 2)
    assert bench.statuses(SESSION) == [("order", FILLED)]
    (held,) = running.account.broker.positions()

    running.account.stop.ask()
    states = bench.run(running, 6)
    assert states[-1].phase is Phase.ENDED
    assert running.account.broker.positions() == ()
    assert bench.statuses(SESSION) == [("order", FILLED), ("management", FILLED)]
    end = states[-1].end
    assert end is not None and end.kind is EndKind.ORDINARY
    running.close()

    (first,) = bench.sessions()
    assert (first.account_ref, first.closing, first.end) == (SESSION, (held.ticket,), end)

    bench.clock.advance(60)
    following = bench.service().start(SECOND)
    bench.run(following, 2)
    assert [item.account_ref for item in bench.sessions()] == [SESSION, SECOND]
    following.close()


def test_a_stop_while_the_market_is_closed_ends_not_constated_and_blocks_the_next_start(bench: Bench) -> None:
    bench.sign(SESSION)
    bench.sign(SECOND)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 2)
    (held,) = running.account.broker.positions()

    bench.market.is_closed = True
    running.account.stop.ask()
    states = bench.run(running, bench.wait_passes + 2)
    end = states[-1].end
    assert end is not None and end.kind is EndKind.NOT_CONSTATED
    assert [p.ticket for p in running.account.broker.positions()] == [held.ticket]
    assert bench.statuses(SESSION) == [("order", FILLED)]  # aucune fermeture signée sans prix
    running.close()

    bench.market.is_closed = False
    with pytest.raises(StartRefusedError, match="nouvelle décision nécessaire"):
        bench.service().start(SECOND)


# --- l'arrêt demandé --------------------------------------------------------------------------------------------------


def opened(bench: Bench, account_ref: str = SESSION) -> RunningSession:
    """Une session en cours, avec une position ouverte par une entrée signée."""
    bench.sign(account_ref)
    running = bench.service().start(account_ref)
    bench.run(running, 2)
    bench.publish(account_ref)
    bench.run(running, 2)
    assert len(running.account.broker.positions()) == 1
    return running


def test_a_frozen_price_after_a_closed_market_sends_nothing_either(bench: Bench) -> None:
    running = opened(bench)
    sent = running.account.broker.send_count
    bench.market.is_closed = True
    running.account.stop.ask()
    bench.run(running, 20)
    bench.market.is_closed, bench.market.frozen = False, True
    states = bench.run(running, bench.wait_passes)
    assert running.account.broker.send_count == sent
    assert states[-1].end is not None and states[-1].end.kind is EndKind.NOT_CONSTATED
    assert states[-1].end.open_positions == 1


def test_the_wait_lasts_what_the_shipped_file_says(bench: Bench) -> None:
    running = opened(bench)
    bench.market.is_closed = True
    running.account.stop.ask()
    (asked,) = bench.run(running, 1)
    before = bench.run(running, bench.wait_passes - 1)
    (last,) = bench.run(running, 1)
    assert asked.stop_requested_at is not None and asked.deadline_at is not None
    wait = asked.deadline_at - asked.stop_requested_at
    assert wait == timedelta(seconds=bench.settings.service.stop_wait_seconds)
    assert {state.phase for state in before} == {Phase.STOPPING}
    assert last.phase is Phase.ENDED and last.end is not None and last.end.at >= asked.deadline_at


def test_the_first_price_after_a_closed_market_closes_the_position(bench: Bench) -> None:
    running = opened(bench)
    bench.market.is_closed = True
    running.account.stop.ask()
    bench.run(running, 20)
    bench.market.is_closed = False
    states = bench.run(running, 4)
    assert states[-1].end is not None and states[-1].end.kind is EndKind.ORDINARY


def test_every_close_during_the_wait_carries_a_signed_command(bench: Bench) -> None:
    running = opened(bench)
    running.account.stop.ask()
    bench.run(running, 6)
    (close,) = [c for c in bench.base.commands_.values() if isinstance(c, ManagementCommand)]
    assert (close.action, close.reason) == (ManagementAction.CLOSE, ManagementReason.HOLDING_RULE)
    running.account.keyring.verify(close)  # lève si la signature est fausse
    assert running.account.broker.send_count == 2  # l'entrée et cette fermeture, rien d'autre


def test_during_the_wait_no_stop_moves_and_a_wider_one_cannot_be_written(bench: Bench) -> None:
    running = opened(bench)
    (held,) = running.account.broker.positions()
    assert held.stop_loss is not None
    bench.market.is_closed = True
    running.account.stop.ask()
    bench.run(running, 20)
    assert [position.stop_loss for position in running.account.broker.positions()] == [held.stop_loss]
    assert not [c for c in bench.base.commands_.values() if isinstance(c, ManagementCommand)]

    def moved(points: str) -> ManagementCommand:
        return management(
            account_ref=SESSION,
            symbol=held.symbol,
            position_ticket=held.ticket,
            position_side=held.side,
            position_volume_lots=held.volume,
            current_stop_loss=held.stop_loss,
            new_stop_loss=held.stop_loss + Decimal(points) if held.stop_loss else None,
        )

    assert moved("0.00010").action is ManagementAction.MOVE_STOP
    with pytest.raises(ValidationError, match="stop"):
        moved("-0.00010")


def test_an_intent_published_after_the_request_is_never_taken(bench: Bench) -> None:
    running = opened(bench)
    running.account.stop.ask()
    late = bench.publish(SESSION)
    bench.run(running, 6)
    assert late.intent_id not in {c.intent_id for c in bench.base.commands_.values() if isinstance(c, OrderCommand)}


def test_an_entry_signed_just_before_the_request_never_leaves(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """La demande arrive entre la signature et l'envoi : le contrôle d'entrée la relit juste avant de transmettre."""
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    put = bench.base.put

    def asked_meanwhile(model: Any, *, connection: object = None) -> None:
        put(model, connection=connection)
        if isinstance(model, OrderCommand):
            running.account.stop.ask()

    monkeypatch.setattr(bench.base, "put", asked_meanwhile)
    bench.publish(SESSION)
    states = bench.run(running, 4)
    assert running.account.broker.send_count == 0
    ((_, status),) = bench.statuses(SESSION)
    assert status in {CommandStatus.CANCELLED, CommandStatus.REJECTED}
    assert states[-1].end is not None and states[-1].end.kind is EndKind.ORDINARY


def test_a_stop_only_reaches_the_running_session(bench: Bench) -> None:
    with pytest.raises(SessionNotNamedError, match="aucune session en cours"):
        bench.service().request_stop(SESSION)
    running = opened(bench)
    with pytest.raises(SessionNotNamedError, match=f"ce n'est pas la session en cours .{SESSION}."):
        bench.service().request_stop(SECOND)
    assert {state.phase for state in bench.run(running, 2)} == {Phase.RUNNING}
    bench.service().request_stop(SESSION)  # un autre processus
    states = bench.run(running, 6)
    assert states[-1].end is not None and states[-1].end.kind is EndKind.ORDINARY


# --- issues inconnues -------------------------------------------------------------------------------------------------


def doubtful(bench: Bench, *, executed: bool) -> RunningSession:
    """Une entrée dont la réponse s'est perdue, puis une seconde intention, opposée."""
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    running.account.broker.script_send(Timeout(executed=executed))
    bench.publish(SESSION)
    bench.run(running, 1)
    assert bench.statuses(SESSION) == [("order", CommandStatus.UNKNOWN)]
    bench.publish(SESSION, side=Side.SELL, stop_loss=Decimal("1.10110"), take_profit=Decimal("1.09700"))
    bench.run(running, 40)
    assert running.account.broker.send_count == 1  # ni renvoi, ni seconde entrée
    return running


def test_an_unknown_entry_that_was_executed_is_settled_from_the_broker(bench: Bench) -> None:
    running = doubtful(bench, executed=True)
    assert len(running.account.broker.positions()) == 1
    assert bench.statuses(SESSION)[0] == ("order", FILLED)
    assert bench.unfinished() == []


@pytest.mark.parametrize("written", [True, False], ids=["written", "lost"])
def test_a_settling_whose_write_is_uncertain_frees_the_entries_once_both_proofs_agree(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, written: bool
) -> None:
    """L'issue est prouvée, mais la confirmation de son écriture se perd : les entrées reprennent quand même."""
    bench.sign(SESSION, holding=HoldingRules(max_holding_days=0))  # la position se ferme, la place est libre ensuite
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    move = MemoryJournal.move

    def uncertain(
        self: MemoryJournal, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str
    ) -> None:
        if before is not CommandStatus.UNKNOWN:
            return move(self, command_id, before, after, reason)
        if written:
            move(self, command_id, before, after, reason)
        raise CommandJournalError("écriture sans confirmation")

    monkeypatch.setattr(MemoryJournal, "move", uncertain)
    running.account.broker.script_send(Timeout(executed=True))
    bench.publish(SESSION)
    bench.run(running, 3)
    assert bench.statuses(SESSION)[0] == ("order", FILLED if written else CommandStatus.UNKNOWN)
    monkeypatch.setattr(MemoryJournal, "move", move)
    bench.run(running, 40)
    assert bench.statuses(SESSION) == [("order", FILLED), ("management", FILLED)]
    assert bench.base.beats[-1] is BeatStatus.RUNNING

    price = bench.market.bid
    bench.publish(SESSION, side=Side.SELL, stop_loss=price + Decimal("0.00100"), take_profit=price - Decimal("0.00300"))
    bench.run(running, 1)
    assert bench.statuses(SESSION)[2:] == [("order", FILLED)]  # signée et envoyée, jamais signée puis annulée
    assert running.account.broker.send_count == 3


def test_an_unknown_entry_without_a_trace_is_audited_once(bench: Bench) -> None:
    doubtful(bench, executed=False)  # quarante passages
    told = [event.action for event in bench.audit.events() if event.action.startswith("order.reconciliation.")]
    assert told == ["order.reconciliation.open"]


def test_an_unknown_entry_without_a_trace_stays_unknown_and_holds_everything(bench: Bench) -> None:
    """« Aucune trace » ne prouve jamais que rien n'est parti : la commande bloque, et la fin n'est pas constatée."""
    running = doubtful(bench, executed=False)
    assert bench.statuses(SESSION)[0] == ("order", CommandStatus.UNKNOWN)
    running.account.stop.ask()
    states = bench.run(running, bench.wait_passes + 2)
    end = states[-1].end
    assert end is not None and end.kind is EndKind.NOT_CONSTATED
    assert end.unsettled_commands == 1
    assert running.account.broker.send_count == 1


# --- une coupure ------------------------------------------------------------------------------------------------------


def test_a_cut_is_constated_and_asks_for_a_new_decision(bench: Bench) -> None:
    cut = opened(bench)
    bench.sign(SECOND)
    with pytest.raises(SessionBusyError):
        bench.service().start(SECOND)  # l'ancien processus tient encore le verrou

    bench.base.locked_by = None  # le serveur reprend le verrou avec la connexion
    bench.base.leases.clear()
    before = dict(bench.base.states)
    bench.clock.advance(60)
    with pytest.raises(SessionNotNamedError, match="aucune fin à constater"):
        bench.service().constate(SECOND)
    assert bench.sessions()[0].end is None
    assert bench.service().constate(SESSION) == (SESSION,)
    (first,) = bench.sessions()
    assert first.end is not None and first.end.kind is EndKind.NOT_CONSTATED
    assert first.end.open_positions == 1
    with pytest.raises(StartRefusedError, match="nouvelle décision nécessaire"):
        bench.service().start(SECOND)

    bench.clock.advance(60)
    bench.sign("sim-s03")
    following = bench.service().start("sim-s03")
    bench.run(following, 5)
    assert dict(bench.base.states) == before  # aucune ancienne commande n'a bougé
    assert following.account.broker.send_count == 0
    assert following.account.keyring.active_key_id != cut.account.keyring.active_key_id


def test_an_intent_left_by_an_earlier_session_is_never_traded_by_the_next(bench: Bench) -> None:
    """Elle nomme son compte : la session suivante la lit, la refuse et l'acquitte ; elle ne revient pas."""
    running = opened(bench)
    running.account.stop.ask()
    left = bench.publish(SESSION, expires_at=bench.clock.now() + timedelta(minutes=5))
    assert bench.run(running, 6)[-1].phase is Phase.ENDED
    running.close()
    (waiting,) = bench.base.claim("essai", limit=9)
    assert waiting.dedup_key == str(left.intent_id)
    before = dict(bench.base.states)

    bench.clock.advance(PASS)
    bench.sign(SECOND)
    following = bench.service().start(SECOND)
    bench.run(following, 3)
    assert bench.clock.now() < left.expires_at  # encore valable : son échéance n'explique pas le refus
    assert (bench.base.claim("essai", limit=9), bench.base.failed) == ([], [])
    assert dict(bench.base.states) == before
    assert following.account.broker.send_count == 0


def test_a_lost_lock_stops_everything_without_writing(bench: Bench) -> None:
    running = opened(bench)
    bench.base.locked_by = object()  # un autre processus tient la base
    events, sent = len(bench.audit.events()), running.account.broker.send_count
    running.account.stop.ask()
    states = bench.run(running, 3)
    assert {state.phase for state in states} == {Phase.LOCK_LOST}
    assert (len(bench.audit.events()), running.account.broker.send_count) == (events, sent)


def test_closing_after_a_lost_lock_beats_nothing_and_gives_the_lease_back(bench: Bench) -> None:
    """Les deux lignes d'état sont peut-être déjà celles d'une autre session : « arrêté » y serait faux."""
    running = opened(bench)
    other = bench.base.locked_by = object()
    assert bench.run(running, 1)[-1].phase is Phase.LOCK_LOST
    beats = list(bench.base.beats)
    running.close()
    assert bench.base.beats == beats
    assert bench.base.leases == set() and bench.base.locked_by is other


def test_a_normal_closing_says_that_the_service_stopped(bench: Bench) -> None:
    running = opened(bench)
    running.account.stop.ask()
    bench.run(running, 6)
    assert BeatStatus.STOPPED not in bench.base.beats
    running.close()
    assert bench.base.beats[-1] is BeatStatus.STOPPED
    assert bench.base.leases == set() and bench.base.locked_by is None


def test_a_beat_that_fails_while_closing_keeps_neither_the_lease_nor_the_lock(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    running = opened(bench)

    def broken(status: BeatStatus) -> bool:
        raise RuntimeError("battement impossible")

    monkeypatch.setattr(bench.base, "beat", broken)
    with pytest.raises(RuntimeError, match="battement impossible"):
        running.close()
    assert bench.base.leases == set() and bench.base.locked_by is None


def test_an_unreachable_journal_holds_the_entry_then_recovers(bench: Bench) -> None:
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.base.down = True
    bench.publish(SESSION)
    bench.run(running, 3)
    assert running.account.broker.send_count == 0
    bench.base.down = False
    bench.run(running, 40)
    assert running.account.steps.entries_open()


@pytest.mark.parametrize("written", [True, False], ids=["written", "lost"])
def test_an_exit_whose_write_is_uncertain_degrades_holds_the_entries_then_is_due_again(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, written: bool
) -> None:
    """Le journal des sorties lève en ouvrant une sortie : a-t-il écrit ? La boucle ne la voit pas encore parmi les
    sorties dues ; elle ne doit donc ni se dire saine, ni lire la file, avant de l'avoir confirmée."""
    bench.sign(SESSION, holding=HoldingRules(max_holding_days=0))  # toute position est à fermer au passage suivant
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 1)
    broker, append = running.account.broker, bench.exits.append
    (held,) = broker.positions()
    tried: list[ExitEvent] = []

    def uncertain(event: ExitEvent) -> int:
        tried.append(event)
        if written:
            append(event)
        raise ExitStoreError("issue inconnue")

    monkeypatch.setattr(bench.exits, "append", uncertain)
    bench.publish(SESSION)
    beats = len(bench.base.beats)
    bench.run(running, 3)
    assert set(bench.base.beats[beats:]) == {BeatStatus.DEGRADED}
    assert (broker.send_count, len(bench.base.acked)) == (1, 1)  # la seconde intention n'est même pas lue
    assert len({event.event_id for event in tried}) == 1  # la même ouverture, reprise telle quelle

    monkeypatch.setattr(bench.exits, "append", append)
    bench.run(running, 1)
    assert bench.statuses(SESSION) == [("order", FILLED), ("management", FILLED)]  # due de nouveau, donc fermée
    assert broker.positions() == ()
    opened = [event for event in bench.exits.events() if isinstance(event, ExitOpened)]
    assert [event.position_ticket for event in opened] == [held.ticket]

    bench.run(running, 7)
    assert bench.base.beats[-1] is BeatStatus.RUNNING
    assert broker.send_count == 2  # aucune entrée tant que la sortie était due
    price = bench.market.bid
    bench.publish(SESSION, side=Side.SELL, stop_loss=price + Decimal("0.00100"), take_profit=price - Decimal("0.00300"))
    bench.run(running, 1)
    assert broker.send_count == 3  # les entrées reprennent


@pytest.mark.parametrize(
    ("answer", "closed"),
    [
        pytest.param(ForceRetcode(TradeRetcode.REJECT), True, id="refused"),
        pytest.param(Timeout(executed=False), False, id="unknown"),
    ],
)
def test_one_failed_read_of_an_exit_command_never_ends_the_session(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, answer: ForceRetcode | Timeout, closed: bool
) -> None:
    """La première fermeture n'aboutit pas. Au passage suivant, son état ne se lit pas : rien ne se signe, la sortie
    reste due, la session vit. Relu ensuite, un refus donne une nouvelle fermeture, une seule ; une issue inconnue
    n'en donne aucune."""
    bench.sign(SESSION, holding=HoldingRules(max_holding_days=0))
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 1)
    broker, states_of = running.account.broker, bench.base.states_of
    broker.script_send(answer)
    bench.run(running, 1)
    commands, sends = len(bench.base.commands_), broker.send_count
    assert (commands, sends) == (2, 2)
    failed: list[object] = []

    def once(command_ids: Iterable[UUID], *, connection: Connection | None = None) -> Mapping[UUID, CommandState]:
        if not failed:
            failed.append(command_ids)
            raise CommandJournalError("lecture impossible")
        return states_of(command_ids, connection=connection)

    monkeypatch.setattr(bench.base, "states_of", once)
    (state,) = bench.run(running, 1)
    assert failed and state.phase is Phase.RUNNING
    assert bench.base.beats[-1] is BeatStatus.DEGRADED
    assert (len(bench.base.commands_), broker.send_count) == (commands, sends)  # rien de signé, rien d'envoyé

    bench.run(running, 40)
    assert (broker.positions() == ()) is closed
    assert broker.send_count == len(bench.base.commands_) == sends + closed
    assert bench.base.beats[-1] is (BeatStatus.RUNNING if closed else BeatStatus.DEGRADED)


# --- refus du démarrage -----------------------------------------------------------------------------------------------


def nothing_kept(bench: Bench) -> bool:
    return bench.sessions() == () and bench.base.locked_by is None and bench.base.leases == set()


@pytest.mark.parametrize("panne", ["is_closed", "frozen", "broken"])
def test_a_start_without_a_price_is_refused_and_keeps_nothing(bench: Bench, panne: str) -> None:
    bench.sign(SESSION)
    setattr(bench.market, panne, True)
    with pytest.raises(StartRefusedError, match="registre non ouvert"):
        bench.service().start(SESSION)
    assert nothing_kept(bench)
    setattr(bench.market, panne, False)
    bench.service().start(SESSION)  # le même mandat sert : rien n'avait commencé


@pytest.mark.parametrize("content", [None, "illisible\n", ""], ids=["absent", "unreadable", "empty"])
def test_a_missing_or_unreadable_emergency_stop_file_refuses_the_start(bench: Bench, content: str | None) -> None:
    bench.sign(SESSION)
    journal = simulation_journal(bench.directory)
    if content is None:
        journal.rename(journal.with_suffix(".absent"))
    else:
        journal.write_text(content, encoding="utf-8")
    with pytest.raises(StartRefusedError, match="arrêt d'urgence de la simulation absent ou illisible"):
        bench.service().start(SESSION)
    assert nothing_kept(bench)


def test_a_start_without_a_signed_mandate_is_refused(bench: Bench) -> None:
    with pytest.raises(StartRefusedError, match="aucun mandat signé"):
        bench.service().start(SESSION)
    assert nothing_kept(bench)


# --- arrêt d'urgence --------------------------------------------------------------------------------------------------


def test_an_emergency_stop_holds_the_entries_and_lets_the_exits_leave(bench: Bench) -> None:
    running = opened(bench)
    switch = simulation_kill_switch(bench.directory, (SESSION,), {}, bench.clock)
    command = KillSwitchCommand(
        command_id=uuid7(),
        issued_at=bench.clock.now(),
        level=KillSwitchLevel.PAUSE_ENTRIES,
        origin=KillSwitchOrigin.OWNER_CLI,
        reason="essai",
        account_refs=(SESSION,),
    )
    assert switch.engage(command) == ()
    bench.publish(SESSION)
    bench.run(running, 3)
    assert running.account.broker.send_count == 1  # la seule entrée d'avant l'arrêt
    running.account.stop.ask()
    states = bench.run(running, 6)
    assert states[-1].end is not None and states[-1].end.open_positions == 0
    running.close()

    bench.clock.advance(60)
    bench.sign(SECOND)
    with pytest.raises(StartRefusedError, match="arrêt d'urgence non levé"):
        bench.service().start(SECOND)


def emergency(bench: Bench, *accounts: str) -> KillSwitchCommand:
    """Un arrêt posé par le propriétaire, au journal et sur les verrous."""
    command = KillSwitchCommand(
        command_id=uuid7(),
        issued_at=bench.clock.now(),
        level=KillSwitchLevel.PAUSE_ENTRIES,
        origin=KillSwitchOrigin.OWNER_CLI,
        reason="essai",
        account_refs=accounts,
    )
    assert simulation_kill_switch(bench.directory, accounts, {}, bench.clock).engage(command) == ()
    return command


def journal_made_again(bench: Bench) -> None:
    """Le journal est perdu, puis refait ; les verrous sont restés."""
    for path in list(bench.directory.glob("kill_switch.jsonl*")):
        path.rename(path.with_name(f"perdu-{path.name}"))
    initialise_journal(simulation_journal(bench.directory), bench.clock)


def test_a_lock_left_on_another_session_without_its_stop_refuses_the_start(bench: Bench) -> None:
    """Le journal seul dirait « aucun arrêt », et le verrou de la session demandée n'existe pas."""
    bench.sign(SECOND)
    emergency(bench, SESSION)
    journal_made_again(bench)
    bench.clock.advance(60)
    with pytest.raises(StartRefusedError, match=f"arrêt d'urgence non levé : {SESSION}"):
        bench.service().start(SECOND)
    bench.sign("sim-s03")  # un nouveau mandat ne lève rien
    with pytest.raises(StartRefusedError, match=f"arrêt d'urgence non levé : {SESSION}"):
        bench.service().start("sim-s03")
    assert nothing_kept(bench)


def test_an_unreadable_lock_of_another_session_refuses_the_start(bench: Bench) -> None:
    bench.sign(SECOND)
    emergency(bench, SESSION)
    journal_made_again(bench)
    GuardianFiles(bench.directory, simulated_login(SESSION)).lock_path.write_text("illisible", encoding="utf-8")
    with pytest.raises(StartRefusedError, match="arrêt d'urgence de la simulation absent ou illisible"):
        bench.service().start(SECOND)
    assert nothing_kept(bench)


def test_a_stop_of_one_session_that_was_lifted_still_asks_a_new_decision_for_the_next(bench: Bench) -> None:
    """Un arrêt de sim-s01, levé : sim-s02 signée avant est refusée ; signée de nouveau après, elle démarre."""
    bench.sign(SESSION)
    bench.sign(SECOND)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    stop = emergency(bench, SESSION)
    bench.clock.advance(5)
    now = bench.clock.now()
    document = RearmDocument(
        document_id=uuid7(),
        issued_at=now,
        valid_until=now + timedelta(hours=1),
        account_refs=(SESSION,),
        lock_command_id=stop.command_id,
        lock_level=stop.level,
        reason="cause traitée",
    )
    switch = simulation_kill_switch(bench.directory, (SESSION,), KEYS, bench.clock)
    assert switch.rearm(seal(document, OWNER, OWNER_KEY_ID, now), KEYS) == ()
    running.account.stop.ask()
    end = bench.run(running, 6)[-1].end
    assert end is not None and end.kind is EndKind.ORDINARY
    running.close()

    bench.clock.advance(60)
    with pytest.raises(StartRefusedError, match="nouvelle décision nécessaire") as refused:
        bench.service().start(SECOND)
    assert len(refused.value.refusals) == 1  # l'arrêt est bien levé : seule la décision manque
    with pytest.raises(RegistryRefusedError, match="version 1 déjà enregistrée"):
        bench.sign(SECOND)  # la même version ne remplace rien
    bench.sign(SECOND, version=2, supersedes_version=1)
    following = bench.service().start(SECOND)
    assert bench.run(following, 2)[-1].phase is Phase.RUNNING
    following.close()


# --- ce que la session laisse -----------------------------------------------------------------------------------------


def test_a_limit_reached_in_the_register_asks_for_a_new_decision(bench: Bench) -> None:
    """Une entrée par jour au plus : la première l'atteint, et la fin le dit."""
    bench.sign(SESSION, limits=RiskLimits(risk_per_trade=Decimal("0.02"), max_trades_per_day=1))
    bench.sign(SECOND)  # d'avance
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 2)
    running.account.stop.ask()
    end = bench.run(running, 6)[-1].end
    assert end is not None
    assert (end.kind, end.limits, end.open_positions) == (EndKind.ON_LIMIT, (rules.RULE_TRADES_PER_DAY,), 0)
    running.close()

    bench.clock.advance(60)
    with pytest.raises(StartRefusedError, match="nouvelle décision nécessaire"):
        bench.service().start(SECOND)
    bench.sign("sim-s03")
    bench.service().start("sim-s03").close()


def forms(key: bytes) -> tuple[bytes, ...]:
    """La clé telle quelle, en hexadécimal, en base64, telle que Python l'écrit, et son empreinte."""
    text = (key.hex(), key.hex().upper(), b64encode(key).decode(), repr(key), sha256(key).hexdigest())
    return (key, *(form.encode() for form in text))


def test_the_key_appears_nowhere_in_a_whole_session(bench: Bench) -> None:
    """Signature, issue inconnue, écriture en panne, arrêt : ni la clé ni son empreinte ne sort de la mémoire."""
    trace = StringIO()
    configure_logging(stream=trace, level="DEBUG", service="essai")
    try:
        running = opened(bench)
        ring = running.account.keyring
        bench.base.down = True
        bench.run(running, 2)
        bench.base.down = False
        bench.run(running, 40)
        running.account.broker.script_send(Timeout(executed=True))
        price = bench.market.bid
        bench.publish(
            SESSION, side=Side.SELL, stop_loss=price + Decimal("0.00100"), take_profit=price - Decimal("0.00300")
        )
        bench.run(running, 4)
        running.account.stop.ask()
        assert bench.run(running, 12)[-1].phase is Phase.ENDED
        running.close()
        with pytest.raises(StartRefusedError) as refused:
            bench.service().start(SESSION)
    finally:
        structlog.reset_defaults()
    files = [path for path in bench.folder.rglob("*") if path.is_file()]
    left = [trace.getvalue().encode(), repr(bench.base).encode(), repr(bench.exits.events()).encode()]
    left += [repr(refused.value).encode(), repr((running, running.account, ring)).encode()]
    left += [path.read_bytes() for path in files]
    assert any(path.name == "audit.jsonl" for path in files) and trace.getvalue()

    (key,) = ring._keys.values()
    assert len(forms(key)) == 6
    assert [form for form in forms(key) for place in left if form in place] == []
    name = ring.active_key_id.encode()
    assert all(name in place for place in left[:2])  # son nom, lui, est au journal et en base : la recherche voit


def test_a_limit_order_is_refused_and_no_order_rests(bench: Bench) -> None:
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(
        SESSION,
        order_type=OrderType.LIMIT,
        entry_price=Decimal("1.09950"),
        pending_expires_at=bench.clock.now() + timedelta(minutes=30),
    )
    bench.run(running, 3)
    assert running.account.broker.open_orders() == () and bench.statuses(SESSION) == []
    assert running.account.judge.log.not_judged == {(NotJudgedCode.ORDER_TYPE_NOT_SIMULATED, None): 1}


def test_the_results_stay_in_the_base_and_the_key_stays_out_of_every_trace(bench: Bench) -> None:
    running = opened(bench)
    running.account.stop.ask()
    bench.run(running, 6)
    tickets = [deal.deal_ticket for deal in bench.base.deals]
    assert len(tickets) == len(set(tickets)) == 2  # ouverture et fermeture, une fois chacune
    name = running.account.keyring.active_key_id
    notes = [reason for _, _, after, reason in bench.base.history if after is CommandStatus.SENDING]
    assert len(notes) == 2 and all(name in note for note in notes)
    started = next(event for event in bench.audit.events() if event.action == "simulation_session.started")
    assert (started.payload["key_id"], started.payload["guardian"]) == (name, "NOT_ASKED")
