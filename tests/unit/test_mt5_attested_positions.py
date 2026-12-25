"""Deux lectures valables et distinctes, à 10 secondes au moins (ADR 0048, amendement 1, § 1).

- **Une paire** : même compte, même session du terminal, même bail ; de la fin de la première au début de la seconde,
  sur l'horloge murale et sur l'horloge monotone. Au moindre doute, la première est oubliée ; seule une lecture trop
  proche la garde.
- **Une lecture** : toutes les positions, terminal relié avant et après, compte relu, liste vide sans marge utilisée.
"""

from __future__ import annotations

import ast
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.factories import NOW
from tests.fake_broker_support import FX, PASSWORD, make_broker, quote
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import ACCOUNT_REF, demo_config, make_adapter
from tests.stop_move_release_support import TICKET, Entry, entered, reading, sought
from traderia.core.contracts.enums import Side
from traderia.core.ports import (
    BrokerAccountInfo,
    BrokerDeal,
    BrokerOrder,
    BrokerPosition,
    BrokerTerminalInfo,
    FixedClock,
)
from traderia.mt5 import attested_positions
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.attested_positions import (
    AbsencePairs,
    Attestation,
    AttestedReader,
    ProvenAbsence,
    UnprovenReadingError,
)
from traderia.mt5.errors import Mt5LastError

pytestmark = pytest.mark.unit

WANTED = sought(TICKET)
KEY = "commande"


# --- la paire ---------------------------------------------------------------------------------------------------------


def test_one_reading_proves_nothing() -> None:
    assert AbsencePairs().observe(KEY, WANTED, reading()) is None


def test_the_same_reading_twice_proves_nothing() -> None:
    pairs, once = AbsencePairs(), reading()
    assert pairs.observe(KEY, WANTED, once) is None
    assert pairs.observe(KEY, WANTED, once) is None
    assert pairs.observe(KEY, WANTED, reading(wall=11, reading_id=once.reading_id)) is None


@pytest.mark.parametrize(("wall", "mono"), [(9.9, 10), (10, 9.9), (9.9, 9.9)])
def test_too_close_on_one_clock_keeps_the_first_as_the_reference(wall: float, mono: float) -> None:
    pairs, first = AbsencePairs(), reading()
    pairs.observe(KEY, WANTED, first)
    assert pairs.observe(KEY, WANTED, reading(wall=wall, mono=mono)) is None
    proof = pairs.observe(KEY, WANTED, reading(wall=10))
    assert proof is not None
    assert proof.first == first


@pytest.mark.parametrize(("start", "proven"), [(11.9, False), (12, True)])
def test_the_gap_runs_from_the_end_of_one_to_the_start_of_the_other(start: float, proven: bool) -> None:
    pairs = AbsencePairs()
    pairs.observe(KEY, WANTED, reading(took=2))
    assert (pairs.observe(KEY, WANTED, reading(wall=start, took=2)) is not None) is proven


@pytest.mark.parametrize(
    "over",
    [{"session_epoch": 2}, {"lease_generation": 2}, {"account_ref": "xm-demo-b"}],
    ids=["session", "lease", "account"],
)
def test_another_session_lease_or_account_restarts_the_wait(over: dict[str, Any]) -> None:
    pairs = AbsencePairs()
    pairs.observe(KEY, WANTED, reading())
    assert pairs.observe(KEY, WANTED, reading(wall=11, **over)) is None
    assert pairs.observe(KEY, WANTED, reading(wall=20, **over)) is None  # à 9 secondes de la nouvelle première
    assert pairs.observe(KEY, WANTED, reading(wall=21, **over)) is not None


@pytest.mark.parametrize(("wall", "mono"), [(-1, 11), (11, -1)])
def test_a_clock_that_steps_back_restarts_the_wait(wall: float, mono: float) -> None:
    pairs, back = AbsencePairs(), reading(wall=wall, mono=mono)
    pairs.observe(KEY, WANTED, reading())
    assert pairs.observe(KEY, WANTED, back) is None
    proof = pairs.observe(KEY, WANTED, reading(wall=wall + 10, mono=mono + 10))
    assert proof is not None
    assert proof.first == back


def test_the_position_seen_again_restarts_the_wait() -> None:
    pairs = AbsencePairs()
    pairs.observe(KEY, WANTED, reading())
    assert pairs.observe(KEY, WANTED, reading(TICKET, wall=11)) is None
    assert pairs.observe(KEY, WANTED, reading(wall=12)) is None
    assert pairs.observe(KEY, WANTED, reading(wall=22)) is not None


@pytest.mark.parametrize("since", [0, 0.5])
def test_a_reading_begun_before_the_unknown_outcome_never_counts(since: float) -> None:
    pairs, unknown_at = AbsencePairs(), NOW + timedelta(seconds=since)
    assert pairs.observe(KEY, WANTED, reading(took=3), after=unknown_at) is None
    assert pairs.observe(KEY, WANTED, reading(wall=13), after=unknown_at) is None  # la première qui compte
    assert pairs.observe(KEY, WANTED, reading(wall=23), after=unknown_at) is not None


def test_a_doubt_forgets_every_first_reading() -> None:
    pairs = AbsencePairs()
    for key in ("une", "deux"):
        pairs.observe(key, WANTED, reading())
    assert pairs.waiting
    pairs.doubt()
    assert not pairs.waiting
    assert [pairs.observe(key, WANTED, reading(wall=11)) for key in ("une", "deux")] == [None, None]


def test_positions_added_to_the_watch_must_be_absent_from_both_readings() -> None:
    pairs = AbsencePairs()
    pairs.observe(KEY, WANTED, reading(8))
    assert pairs.observe(KEY, sought(TICKET, 8), reading(wall=11)) is None
    assert pairs.observe(KEY, sought(TICKET, 8), reading(wall=21)) is not None


@pytest.mark.parametrize(
    "second",
    [
        reading(wall=9.9),
        reading(TICKET, wall=11),
        reading(wall=11, session_epoch=2),
        reading(wall=11, lease_generation=2),
        reading(wall=11, account_ref="xm-demo-b"),
    ],
    ids=["close", "present", "session", "lease", "account"],
)
def test_a_proof_is_never_built_without_its_conditions(second: Any) -> None:
    with pytest.raises(ValueError, match="non prouvée"):
        ProvenAbsence(sought=WANTED, first=reading(), second=second)


@pytest.mark.parametrize("over", [{"ended_at": NOW - timedelta(seconds=1)}, {"ended": 99.0}], ids=["wall", "mono"])
def test_a_reading_that_ends_before_it_starts_is_refused(over: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="finie avant"):
        reading(**over)


# --- la lecture -------------------------------------------------------------------------------------------------------


class Connector:
    """L'adaptateur réel sur le module simulé. ``during`` agit au milieu d'une lecture, juste après les positions."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.fake = make_broker(connect=False)
        self.adapter, self.sim, _ = make_adapter(self.fake)
        self.connect()
        quote(self.fake, "1.10000", "1.10010")
        self.clock, self.mono, self.generation = FixedClock(NOW), 50.0, 3
        self.during: Callable[[], None] = lambda: None
        genuine = self.sim.positions_get

        def positions_get(_: SimulatedMt5, **kwargs: Any) -> Any:
            found = genuine(**kwargs)
            self.during()
            return found

        monkeypatch.setattr(SimulatedMt5, "positions_get", positions_get)
        self.reader = AttestedReader(
            self.adapter, clock=self.clock, monotonic=lambda: self.mono, lease=lambda: self.generation
        )

    def connect(self) -> None:
        config = demo_config()
        self.adapter.connect(config.login, config.server, PASSWORD)

    def open_position(self) -> int:
        return self.fake.inject_position(FX, Side.BUY, Decimal("0.10"))

    def pass_time(self) -> None:
        self.clock.advance(2)
        self.mono += 2


@pytest.fixture
def connector(monkeypatch: pytest.MonkeyPatch) -> Connector:
    return Connector(monkeypatch)


def test_a_reading_names_every_position_its_session_its_lease_and_its_two_clocks(connector: Connector) -> None:
    tickets = {connector.open_position(), connector.open_position()}
    connector.during = connector.pass_time
    found = connector.reader.read()
    assert (found.tickets, found.account_ref) == (frozenset(tickets), ACCOUNT_REF)
    assert (found.session_epoch, found.lease_generation) == (connector.adapter.session_epoch, 3)
    assert (found.started_at, found.ended_at) == (NOW, NOW + timedelta(seconds=2))
    assert (found.started, found.ended) == (50.0, 52.0)
    assert found.reading_id != connector.reader.read().reading_id


class ReadsOnly:
    """Un courtier réduit aux lectures annoncées : tout autre appel échoue."""

    def __init__(self, broker: Mt5Broker) -> None:
        self._broker = broker

    @property
    def session_epoch(self) -> int:
        return self._broker.session_epoch

    def terminal_info(self) -> BrokerTerminalInfo:
        return self._broker.terminal_info()

    def positions(self) -> tuple[BrokerPosition, ...]:
        return self._broker.positions()

    def account_info(self) -> BrokerAccountInfo:
        return self._broker.account_info()

    def history_orders(self, start: int, end: int) -> tuple[BrokerOrder, ...]:
        return self._broker.history_orders(start, end)

    def history_deals(self, start: int, end: int) -> tuple[BrokerDeal, ...]:
        return self._broker.history_deals(start, end)

    def attest(self, epoch: int) -> Attestation:
        return self._broker.attest(epoch)


def test_a_reading_needs_nothing_that_can_send(connector: Connector) -> None:
    """Ni l'adaptateur ni le paquet officiel ne sont nommés par le module : il ne peut atteindre aucun envoi."""
    ticket = connector.open_position()
    reader = AttestedReader(
        ReadsOnly(connector.adapter), clock=connector.clock, monotonic=lambda: connector.mono, lease=lambda: 3
    )
    [seen] = reader.read().positions
    assert (seen.numbers.ticket, seen.opening is None, len(seen.deals)) == (ticket, False, 1)
    tree = ast.parse(Path(attested_positions.__file__).read_text(encoding="utf-8"))
    imports = [node for node in ast.walk(tree) if isinstance(node, ast.Import | ast.ImportFrom)]
    paths = {f"{getattr(node, 'module', None) or ''}.{alias.name}" for node in imports for alias in node.names}
    named = {part for path in paths for part in path.split(".")}
    assert "seen_positions" in named  # les imports du même paquet sont bien lus
    assert named.isdisjoint({"adapter", "official"})


def test_an_empty_list_without_used_margin_is_a_reading(connector: Connector) -> None:
    assert connector.reader.read().tickets == frozenset()


def lost_link(connector: Connector) -> None:
    connector.fake.lose_server_link()


def link_cut_while_reading(connector: Connector) -> None:
    connector.during = connector.fake.lose_server_link


def link_back_while_reading(connector: Connector) -> None:
    connector.fake.lose_server_link()
    connector.during = connector.fake.restore_server_link


def failed_call(connector: Connector) -> None:
    connector.sim.fail_next("positions_get", int(Mt5LastError.RES_E_FAIL))


def renewed_session(connector: Connector) -> None:
    connector.during = connector.connect


def lost_session(connector: Connector) -> None:
    connector.during = connector.adapter.mark_lost


def changed_account(connector: Connector) -> None:
    connector.during = lambda: connector.sim.account_override.update(login=1)


def margin_without_position(connector: Connector) -> None:
    connector.sim.account_override["margin"] = 12.5


def unreadable_margin(connector: Connector) -> None:
    connector.sim.account_override["margin"] = float("nan")


def failed_account(connector: Connector) -> None:
    connector.sim.fail_next("account_info", int(Mt5LastError.RES_E_FAIL))


def lease_taken_again(connector: Connector) -> None:
    def taken() -> None:
        connector.generation += 1

    connector.during = taken


DOUBTS = [
    lost_link,
    link_cut_while_reading,
    link_back_while_reading,
    failed_call,
    renewed_session,
    lost_session,
    changed_account,
    margin_without_position,
    unreadable_margin,
    failed_account,
    lease_taken_again,
]


@pytest.mark.parametrize("doubt", DOUBTS, ids=lambda doubt: doubt.__name__)
def test_the_least_doubt_makes_no_reading(connector: Connector, doubt: Callable[[Connector], None]) -> None:
    doubt(connector)
    with pytest.raises(UnprovenReadingError):
        connector.reader.read()


def test_a_ticket_given_twice_makes_no_reading(connector: Connector, monkeypatch: pytest.MonkeyPatch) -> None:
    connector.open_position()
    genuine = Mt5Broker.positions
    monkeypatch.setattr(Mt5Broker, "positions", lambda broker: genuine(broker) * 2)
    with pytest.raises(UnprovenReadingError):
        connector.reader.read()


def test_a_reading_gives_both_numbers_of_a_position_renumbered_by_the_server(connector: Connector) -> None:
    first = connector.open_position()
    moved = connector.fake.change_ticket(first)
    found = connector.reader.read()
    assert (found.tickets, found.numbers) == (frozenset({moved}), frozenset({first, moved}))


def test_the_opening_order_is_read_only_for_a_position_no_entry_names(
    connector: Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    named, lost = connector.open_position(), connector.open_position()
    connector.fake.change_ticket(lost)
    calls = []
    genuine = Mt5Broker.history_orders

    def history(broker: Mt5Broker, start: int, end: int, **over: Any) -> Any:
        calls.append((start, end))
        return genuine(broker, start, end, **over)

    monkeypatch.setattr(Mt5Broker, "history_orders", history)
    seen = {one.numbers.identifier: one for one in connector.reader.read([entered(named)]).positions}
    assert seen[named].opening is None
    order = seen[lost].opening
    assert order is not None
    assert (order.ticket, order.volume_initial, order.order_type.side) == (lost, Decimal("0.10"), Side.BUY)
    assert [(deal.order_ticket, deal.position_ticket) for deal in seen[lost].deals] == [(lost, lost)]
    assert seen[named].deals == ()
    assert len(calls) == 1
    connector.reader.read([entered(named, lost)])
    assert len(calls) == 1  # toutes connues : l'historique ne se lit pas


def test_a_position_whose_opening_order_is_not_found_stays_unknown(
    connector: Connector, monkeypatch: pytest.MonkeyPatch
) -> None:
    connector.open_position()
    monkeypatch.setattr(Mt5Broker, "history_orders", lambda broker, start, end: ())
    [seen] = connector.reader.read().positions
    assert seen.opening is None
    assert not sought(TICKET).absent_from([seen])


@pytest.mark.parametrize("reading", ["history_orders_get", "history_deals_get"])
def test_an_unreadable_history_makes_no_reading(connector: Connector, reading: str) -> None:
    connector.open_position()
    connector.sim.fail_next(reading, int(Mt5LastError.RES_E_FAIL))
    with pytest.raises(UnprovenReadingError):
        connector.reader.read()


def test_a_position_reopened_by_the_server_is_never_taken_for_another_one(connector: Connector) -> None:
    """Les deux numéros changent. Avec ou sans notre commentaire, la position cherchée n'est pas prouvée absente."""
    mine, other = entered(connector.open_position()), entered(connector.open_position())
    [gone], entries = mine.order_tickets, (mine, other)
    wanted = sought(gone, entries=entries)
    reopened = connector.fake.reopen_position(gone, comment=mine.comment)
    assert not wanted.absent_from(connector.reader.read(entries).positions)
    connector.fake.reopen_position(reopened)
    seen = connector.reader.read(entries)
    assert gone not in seen.numbers
    assert not wanted.absent_from(seen.positions)


def test_a_lost_answer_is_recognised_in_the_history_after_the_stop_has_moved(connector: Connector) -> None:
    gone, lost = entered(TICKET), Entry(volume_lots=Decimal("0.10"))
    connector.fake.inject_position(FX, Side.BUY, Decimal("0.10"), stop_loss=lost.stop_loss, comment=lost.comment)
    entries = (gone, lost)
    before = connector.reader.read(entries).positions
    assert sought(TICKET, entries=entries).absent_from(before)
    [now] = (replace(one, numbers=replace(one.numbers, ticket=900)) for one in before)
    assert sought(TICKET, entries=entries).absent_from([now])


def test_a_lease_not_held_makes_no_reading(connector: Connector) -> None:
    def lease() -> int:
        raise RuntimeError("texte-interne")

    reader = AttestedReader(connector.adapter, clock=connector.clock, monotonic=lambda: 0.0, lease=lease)
    with pytest.raises(UnprovenReadingError) as raised:
        reader.read()
    assert "texte-interne" not in str(raised.value)


def test_the_link_is_said_lost_when_it_is_lost_or_unread(connector: Connector) -> None:
    assert connector.reader.linked()
    connector.sim.fail_next("terminal_info", int(Mt5LastError.RES_E_FAIL))
    assert not connector.reader.linked()
    connector.fake.lose_server_link()
    assert not connector.reader.linked()
