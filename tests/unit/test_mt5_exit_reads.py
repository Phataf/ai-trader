"""Les lectures d'une sortie prennent la réserve des sorties (D4, accordée le 15/12 ; amendement de l'ADR 0024) :
« fermeture, réduction, annulation d'un ordre en attente et arrêt d'urgence, avec leurs lectures ».

Seule une commande de gestion signée qui déclare une sortie (``declares_exit`` : CLOSE, PARTIAL_CLOSE,
CANCEL_PENDING) ouvre la réserve, et seulement à ses propres lectures, dans le bloc ``exit_reads``. La signature est
vérifiée localement avant l'ouverture du bloc : une commande à signature fausse ne prend rien dans la réserve. Aucune
méthode de lecture n'accepte de drapeau de sortie, et l'envoi reste jugé par ``is_exit_request``. Le blocage D4-bis
est celui de ``main`` : une catégorie sans réserve reste bloquée, sorties comprises."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from tests.control_path_support import CONFIG, OPENED, PREPARATION, RING, Path
from tests.factories import HMAC_KEY_ID, command, management
from tests.fake_broker_support import GOLD, LOGIN, PASSWORD, SERVER
from tests.modification_support import no_previous_modification
from tests.mt5_support import FakeTime, build_service, make_adapter, policy
from traderia.control.keys import HmacKeyRing
from traderia.control_service.outcomes import Judged
from traderia.core.contracts import KillSwitchState, ManagementCommand, OrderCommand
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel, ManagementAction, RequestCategory
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import BrokerOrderType
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.adapter import ExitReadsError, Mt5Broker
from traderia.mt5.command_checks import CommandVerifier
from traderia.mt5.dispatch import Command, Dispatcher
from traderia.mt5.prepare import prepare_request
from traderia.mt5.rate_limit import BudgetEntry, MemoryBudgetJournal, RateLimiter, declares_exit
from traderia.mt5.reconcile import ReconcileQuery
from traderia.mt5.scheduler import CallPriority

pytestmark = pytest.mark.unit

Q = RequestCategory
WALL = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)
FOREIGN_RING = HmacKeyRing(HMAC_KEY_ID, {HMAC_KEY_ID: b"another-test-key-not-the-ring-key-0000"})


class Spy:
    """Note chaque prise de quota (catégorie, sortie ou non), puis laisse le vrai limiteur décider."""

    def __init__(self, limiter: RateLimiter) -> None:
        self.taken: list[tuple[RequestCategory, bool]] = []
        self._acquire = limiter.acquire
        limiter.acquire = self  # type: ignore[method-assign]

    def __call__(self, category: RequestCategory, symbol: str | None = None, *, for_exit: bool = False) -> float:
        self.taken.append((category, for_exit))
        return self._acquire(category, symbol, for_exit=for_exit)

    def of(self, category: RequestCategory) -> list[bool]:
        return [exit_ for taken, exit_ in self.taken if taken is category]

    def clear(self) -> None:
        self.taken.clear()


def holding() -> Path:
    """Une position ouverte par le système, déjà inscrite au registre."""
    path = Path()
    path.enter()
    path.quote("2000.50", after=31)
    assert isinstance(path.judge(), Judged)
    path.quote("2000.50")
    return path


def connected(path: Path) -> tuple[Mt5Broker, FakeTime]:
    adapter, _, time = make_adapter(path.broker, config=CONFIG, trading_enabled=True)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    time.sleep(120)  # rafales pleines : aucune attente ne masque la catégorie prise
    return adapter, time


def entry_doubts_never_read(account_ref: str) -> tuple[str, ...]:
    """Une sortie ne lit jamais le contrôle d'entrée (``Dispatcher._hindrance``). ``pytest.fail`` ne dérive pas
    d'``Exception`` : il traverse le ``except Exception`` du répartiteur et fait échouer le test. Une entrée envoyée
    par ce répartiteur passe le contrôle d'entrée du banc (``entries=path.entry_doubts``)."""
    pytest.fail(f"contrôle d'entrée lu pour une sortie ({account_ref})")


def dispatcher(
    path: Path,
    adapter: Mt5Broker,
    *,
    scoped: bool = True,
    entries: Callable[[str], tuple[str, ...]] = entry_doubts_never_read,
) -> Dispatcher:
    """Comme celui de ``tests/control_path_support.py``, avec la position relue passée à l'envoi, et ``exit_reads``."""
    verifier = CommandVerifier(
        keyring=RING, expected=path.config, account_info=adapter.account_info, terminal_info=adapter.terminal_info
    )

    def prepare(cmd: Command) -> Any:
        readings = path.readings(cmd, adapter)
        request = prepare_request(cmd, readings, PREPARATION)
        closing = next((p for p in readings.positions or () if p.ticket == request.position_ticket), None)
        return adapter.prepare_send(request, closing=closing)

    scope: dict[str, Any] = {"exit_reads": lambda cmd: adapter.exit_reads(cmd, RING)} if scoped else {}
    return Dispatcher(
        journal=path.journal,
        verify=verifier,
        prepare=prepare,
        entry_doubts=entries,
        stop_move_unknown=lambda ticket: False,
        stop_state=lambda ref: KillSwitchState(level=KillSwitchLevel.NONE, since=OPENED),
        clock=path.clock,
        modifications=no_previous_modification(),
        **scope,
    )


def reads(adapter: Mt5Broker) -> None:
    """Les lectures qu'une sortie demande : compte, terminal, positions, ordres, caractéristiques du symbole."""
    adapter.account_info()
    adapter.terminal_info()
    adapter.positions()
    adapter.open_orders()
    adapter.symbol_info(GOLD)


def managing(action: ManagementAction) -> ManagementCommand:
    """Une commande de gestion valide pour chaque action."""
    if action is ManagementAction.MOVE_STOP:
        return management(action=action)
    if action is ManagementAction.CANCEL_PENDING:
        return management(
            action=action,
            order_ticket=4242,
            position_ticket=None,
            position_side=None,
            position_volume_lots=None,
            current_stop_loss=None,
            new_stop_loss=None,
        )
    volume = Decimal("0.01") if action is ManagementAction.PARTIAL_CLOSE else None
    return management(action=action, new_stop_loss=None, close_volume_lots=volume)


# --- quelles commandes déclarent une sortie -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("action", "exit_"),
    [
        (ManagementAction.CLOSE, True),
        (ManagementAction.PARTIAL_CLOSE, True),
        (ManagementAction.CANCEL_PENDING, True),
        (ManagementAction.MOVE_STOP, False),  # D4 : un stop resserré reste ordinaire
    ],
)
def test_only_closing_reducing_and_cancelling_declare_an_exit(action: ManagementAction, exit_: bool) -> None:
    assert declares_exit(managing(action)) is exit_


def test_an_entry_never_declares_an_exit() -> None:
    assert declares_exit(command()) is False


# --- le bloc des lectures d'une sortie, dans l'adaptateur -----------------------------------------------------------


def test_the_reads_of_a_signed_close_take_the_exit_reserve() -> None:
    path = holding()
    adapter, _ = connected(path)
    (held,) = path.broker.positions()
    spy = Spy(adapter._limiter)
    with adapter.exit_reads(path.closing(held), RING):
        reads(adapter)
    assert spy.of(Q.INFO) == [True] * 5


def test_the_reads_of_a_signed_cancellation_take_the_exit_reserve() -> None:
    path = holding()
    adapter, _ = connected(path)
    cancel = path.cancelling(SimpleNamespace(symbol=GOLD, ticket=4242))
    spy = Spy(adapter._limiter)
    with adapter.exit_reads(cancel, RING):
        reads(adapter)
    assert spy.of(Q.INFO) == [True] * 5


def test_reads_outside_the_block_stay_ordinary() -> None:
    path = holding()
    adapter, _ = connected(path)
    spy = Spy(adapter._limiter)
    reads(adapter)
    (held,) = path.broker.positions()
    with adapter.exit_reads(path.closing(held), RING):
        pass
    reads(adapter)
    assert set(spy.of(Q.INFO)) == {False}


@pytest.mark.parametrize("which", ["entry", "move_stop"])
def test_an_entry_or_a_tightened_stop_never_takes_the_reserve(which: str) -> None:
    path = holding()
    adapter, _ = connected(path)
    (held,) = path.broker.positions()
    signed: Command = (
        RING.sign(command()) if which == "entry" else path.tightening(held, str((held.stop_loss or 0) + Decimal("1")))
    )
    spy = Spy(adapter._limiter)
    with adapter.exit_reads(signed, RING):
        reads(adapter)
    assert set(spy.of(Q.INFO)) == {False}


def test_a_close_with_a_wrong_signature_takes_nothing_from_the_reserve() -> None:
    """La signature se vérifie localement, sans requête au courtier, AVANT l'ouverture du bloc."""
    path = holding()
    adapter, _ = connected(path)
    (held,) = path.broker.positions()
    forged = FOREIGN_RING.sign(path.closing(held).model_copy(update={"signature": None}))
    spy = Spy(adapter._limiter)
    with adapter.exit_reads(forged, RING):
        assert spy.taken == []  # ouvrir le bloc ne lit rien
        reads(adapter)
    assert set(spy.of(Q.INFO)) == {False}


def test_an_unsigned_close_takes_nothing_from_the_reserve() -> None:
    path = holding()
    adapter, _ = connected(path)
    (held,) = path.broker.positions()
    unsigned = path.closing(held).model_copy(update={"signature": None})
    spy = Spy(adapter._limiter)
    with adapter.exit_reads(unsigned, RING):
        reads(adapter)
    assert set(spy.of(Q.INFO)) == {False}


def test_the_block_does_not_nest() -> None:
    path = holding()
    adapter, _ = connected(path)
    (held,) = path.broker.positions()
    close = path.closing(held)
    with adapter.exit_reads(close, RING), pytest.raises(ExitReadsError), adapter.exit_reads(close, RING):
        pass


def test_the_block_closes_after_an_exception() -> None:
    path = holding()
    adapter, _ = connected(path)
    (held,) = path.broker.positions()
    with pytest.raises(RuntimeError, match="panne"), adapter.exit_reads(path.closing(held), RING):
        raise RuntimeError("panne")
    spy = Spy(adapter._limiter)
    reads(adapter)
    assert set(spy.of(Q.INFO)) == {False}


@pytest.mark.parametrize(
    "name",
    [
        "account_info",
        "terminal_info",
        "positions",
        "open_orders",
        "symbol_info",
        "symbol_names",
        "select_symbol",
        "last_tick",
        "history_orders",
        "history_deals",
        "check",
        "send",
    ],
)
def test_no_read_or_call_accepts_an_exit_flag(name: str) -> None:
    """Ni l'appelant ni un paramètre libre ne déclare une sortie : seule la commande signée, par le bloc."""
    assert "for_exit" not in inspect.signature(getattr(Mt5Broker, name)).parameters


# --- l'expédition complète ------------------------------------------------------------------------------------------


def test_every_reading_of_a_dispatched_close_takes_the_reserve() -> None:
    path = holding()
    adapter, _ = connected(path)
    (held,) = path.broker.positions()
    close = path.closing(held)
    spy = Spy(adapter._limiter)
    assert dispatcher(path, adapter).dispatch(close) is CommandStatus.FILLED
    assert spy.of(Q.INFO) and set(spy.of(Q.INFO)) == {True}
    assert spy.of(Q.TRADE) == [True]
    assert spy.of(Q.PRICE_POLL) == [True]  # sans réserve dans la politique : la déclaration n'y change rien


def test_a_dispatcher_without_the_block_keeps_the_behaviour_of_main() -> None:
    """Seules la demande de trading et la vérification de liaison juste avant l'envoi prennent la réserve."""
    path = holding()
    adapter, _ = connected(path)
    (held,) = path.broker.positions()
    spy = Spy(adapter._limiter)
    assert dispatcher(path, adapter, scoped=False).dispatch(path.closing(held)) is CommandStatus.FILLED
    assert spy.of(Q.INFO).count(True) == 1  # la liaison vérifiée avant order_send
    assert spy.of(Q.TRADE) == [True]


def test_a_dispatched_entry_takes_nothing_from_the_reserve() -> None:
    path = Path()
    wanted = path.intent()
    judged = path.judge(wanted)
    assert isinstance(judged, Judged)
    entry = path.sign(wanted, judged)
    adapter, _ = connected(path)
    spy = Spy(adapter._limiter)
    assert dispatcher(path, adapter, entries=path.entry_doubts).dispatch(entry) is CommandStatus.FILLED
    assert spy.taken and {exit_ for _, exit_ in spy.taken} == {False}


def test_a_close_whose_position_is_gone_is_refused_at_preparation_and_sends_nothing() -> None:
    """(ii) Ses lectures ont pris la réserve, comme celles de toute sortie signée ; rien n'est demandé au trading."""
    path = holding()
    adapter, _ = connected(path)
    (held,) = path.broker.positions()
    first, second = path.closing(held), path.closing(held)
    assert dispatcher(path, adapter).dispatch(first) is CommandStatus.FILLED
    spy = Spy(adapter._limiter)
    assert dispatcher(path, adapter).dispatch(second) is CommandStatus.REJECTED
    assert spy.of(Q.TRADE) == []
    assert set(spy.of(Q.INFO)) == {True}


def test_a_close_judged_on_a_vanished_position_sends_as_ordinary() -> None:
    """(ii) Si la position relue n'est plus celle que la commande désigne, ``is_exit_request`` rend l'envoi
    ordinaire, même dans le bloc."""
    path = holding()
    adapter, _ = connected(path)
    (held,) = path.broker.positions()
    close = path.closing(held)
    spy = Spy(adapter._limiter)
    with adapter.exit_reads(close, RING):
        readings = path.readings(close, adapter)
        request = prepare_request(close, readings, PREPARATION)
        adapter.prepare_send(request, closing=None)  # position disparue entre la lecture et l'envoi
    assert spy.of(Q.TRADE) == [False]


# --- pendant le blocage D4-bis --------------------------------------------------------------------------------------


class UnreadableJournal(MemoryBudgetJournal):
    def since(self, start_utc: datetime) -> Sequence[BudgetEntry] | None:
        return None


def blocked(adapter: Mt5Broker, time: FakeTime) -> RateLimiter:
    """Le limiteur d'un connecteur qui redémarre sans pouvoir relire son journal des budgets (D4-bis)."""
    origin = time.now
    limiter = RateLimiter(
        policy(),
        monotonic=time.monotonic,
        sleep=time.sleep,
        journal=UnreadableJournal(),
        wall_clock=lambda: WALL + timedelta(seconds=time.now - origin),
    )
    adapter._limiter = limiter
    return limiter


def test_during_the_block_the_reads_of_a_close_pass_in_the_reserve() -> None:
    path = holding()
    adapter, time = connected(path)
    (held,) = path.broker.positions()
    close = path.closing(held)
    limiter = blocked(adapter, time)
    assert limiter.wait_seconds(Q.INFO) == pytest.approx(60.0)  # toute lecture ordinaire attend la minute
    start = time.now
    with adapter.exit_reads(close, RING):
        reads(adapter)
    assert time.now - start < 5.0


def test_during_the_block_a_category_without_reserve_stays_blocked_for_exits_too() -> None:
    """Comportement de ``main`` (``_exit_during_block``, n°82), inchangé : le dernier prix (PRICE_POLL) d'une
    fermeture attend la fin du blocage."""
    path = holding()
    adapter, time = connected(path)
    limiter = blocked(adapter, time)
    assert limiter.wait_seconds(Q.PRICE_POLL, for_exit=True) == pytest.approx(60.0)
    assert limiter.wait_seconds(Q.HISTORY, for_exit=True) == pytest.approx(60.0)


# --- la réconciliation d'une sortie ---------------------------------------------------------------------------------


def _query(now_s: int) -> ReconcileQuery:
    command_id = uuid7()
    return ReconcileQuery(
        comment=order_comment(command_id),
        magic=1,
        symbol="TESTFX",
        volume=Decimal("0.01"),
        window_start=now_s - 60,
        window_end=now_s + 60,
        order_type=BrokerOrderType.BUY,
    )


def test_the_reconciliation_of_a_signed_close_takes_the_reserve_and_a_general_one_does_not() -> None:
    svc, adapter, *_ = build_service(EnvironmentKind.SIMULATION)
    svc.start(connect_timeout_seconds=0)
    try:
        now_s = svc.read(CallPriority.RECONCILIATION, Q.INFO, lambda b: b.server_time()).result(5)[0]
        close = RING.sign(managing(ManagementAction.CLOSE))
        entry: OrderCommand = RING.sign(command())
        spy = Spy(adapter._limiter)
        for exit_of, expected in ((None, False), (close, True), (entry, False)):
            query, command_id = _query(now_s), uuid7()
            svc.open_outstanding(command_id, query, stop_move_of=None).result(5)
            spy.clear()
            given: dict[str, Any] = {} if exit_of is None else {"exit_of": exit_of, "keyring": RING}
            svc.reconcile_outstanding(command_id, query, **given).result(5)
            assert spy.of(Q.INFO), exit_of
            assert (True in spy.of(Q.INFO)) is expected, exit_of
    finally:
        svc.stop()


def test_the_reconciliation_needs_both_the_command_and_its_keyring() -> None:
    svc, *_ = build_service(EnvironmentKind.SIMULATION)
    close: ManagementCommand = RING.sign(managing(ManagementAction.CLOSE))
    with pytest.raises(ValueError, match="ensemble"):
        svc.reconcile_outstanding(uuid7(), _query(1_000_000), exit_of=close)
