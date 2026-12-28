"""Une fermeture due dans un passage qui dure : elle se signe une fois et part, ou ne se signe pas (ADR 0058, § 8).

Le bail se bat au début du passage. Trente secondes plus tard, la base refuse le départ d'une sortie (``LEASE_STALE``)
et, avec un vrai terminal, la place de chaque lecture dans le quota. Sans la règle, trois essais montrent ce que cela
coûte : une commande qui retient la suivante jusqu'à son échéance avec le courtier factice, un passage de retard avec un
vrai terminal.

Le service est celui de ``test_xm_assembly.py`` : courtier factice, base en mémoire. Les essais de la règle passent tous
deux fois, sans puis avec le quota d'un vrai terminal (``xm_quota_support``). Résultat ``SIMULATED``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

import pytest

from tests.dispatch_support import cancelling, closing, entry
from tests.unit.test_runtime_xm_failures import CUT, STATEMENT_CUT, caused, operational
from tests.unit.test_xm_assembly import ENOUGH, PASS, Sent, Service, SessionLease, SessionWorld, sent, world
from tests.unit.test_xm_connection import ACCOUNT
from tests.unit.test_xm_recovery_fake_broker import CommandsInBase, Fault, Lease, Moment
from tests.xm_quota_support import READS, reads_take_quota
from traderia.control_service.xm_loop import Halt, XmState
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerRequest, BrokerSymbolInfo, BrokerTradeResult
from traderia.mt5.account_reads import AccountReads
from traderia.mt5.dispatch import Command, Dispatcher
from traderia.mt5.fake_broker import FakeBroker
from traderia.runtime.xm_connection import DevelopmentSession
from traderia.runtime.xm_lease import LeaseInHand
from traderia.storage.db.budget import LeaseError, SharedBudgetUnavailableError
from traderia.storage.db.command_journal import MoveRefusal

pytestmark = pytest.mark.unit

__all__ = ["sent", "world"]  # les montages de ``test_xm_assembly.py``, repris tels quels

S = CommandStatus
SILENCE = 30  # secondes sans battement après lesquelles la base refuse, et durée de vie d'une commande
LONG = 31
LATE = 16  # durée d'une signature commencée quinze secondes après le battement


@pytest.fixture
def refusals(monkeypatch: pytest.MonkeyPatch) -> list[MoveRefusal]:
    """Ce que la base a refusé d'écrire au journal des commandes, dans l'ordre."""
    found: list[MoveRefusal] = []
    real = CommandsInBase._refusal

    def noted(journal: CommandsInBase, command_id: UUID, after: CommandStatus) -> MoveRefusal | None:
        refusal = real(journal, command_id, after)
        if refusal is not None:
            found.append(refusal)
        return refusal

    monkeypatch.setattr(CommandsInBase, "_refusal", noted)
    return found


@pytest.fixture(params=[False, True], ids=["sans-quota", "avec-quota"])
def unread(request: pytest.FixtureRequest, world: SessionWorld, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Les lectures refusées par la base ; aucune ne l'est jamais avec le seul courtier factice."""
    return reads_take_quota(monkeypatch, world) if request.param else []


@pytest.fixture
def leaving(world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch) -> Leaving:
    return Leaving(world, monkeypatch)


class Leaving:
    """L'heure de chaque départ vers le courtier ; ``first_lasts`` : la durée de la première réponse."""

    def __init__(self, world: SessionWorld, monkeypatch: pytest.MonkeyPatch) -> None:
        self.at: list[datetime] = []
        self.first_lasts = 0
        real = FakeBroker.send  # celui de ``sent``, qui note les demandes

        def send(broker: FakeBroker, request: BrokerRequest) -> BrokerTradeResult:
            self.at.append(world.clock.now())
            result = real(broker, request)
            if len(self.at) == 1:
                world.wait(self.first_lasts)
            return result

        monkeypatch.setattr(FakeBroker, "send", send)

    def apart(self) -> float:
        """Secondes entre les deux premiers départs."""
        return (self.at[1] - self.at[0]).total_seconds()


def lasting(world: SessionWorld, **seconds: int) -> list[str]:
    """Chaque instant nommé dure ainsi, une seule fois ; rend ceux qui ont eu lieu."""
    seen: list[str] = []

    def lasts(name: str, how_long: int) -> Callable[[], None]:
        def wait() -> None:
            seen.append(name)
            world.wait(how_long)

        return wait

    for name, how_long in seconds.items():
        world.faults[Moment[name]] = Fault.FROZEN
        world.meanwhile[Moment[name]] = lasts(name, how_long)
    return seen


def until(service: Service, seen: list[str]) -> None:
    """Passage après passage, jusqu'à la fin de celui où l'instant a eu lieu."""
    for _ in range(ENOUGH):
        service.passes(1)
        if seen:
            return
    pytest.fail("l'instant attendu n'a jamais eu lieu")


def one_beat_fails(monkeypatch: pytest.MonkeyPatch, after: list[str], cause: Exception) -> list[str]:
    """Le premier battement demandé une fois ``after`` arrivé échoue ; les suivants passent. Rend ceux qui échouent."""
    failed: list[str] = []
    real = Lease.heartbeat

    def heartbeat(lease: Lease) -> None:
        if after and not failed:
            failed.append("battement")
            raise caused(LeaseError("battement"), cause)
        real(lease)

    monkeypatch.setattr(Lease, "heartbeat", heartbeat)
    return failed


def ends(world: SessionWorld) -> Counter[CommandStatus]:
    return Counter(world.moves[command_id].status for command_id in world.commands)


def lines(service: Service, event: str) -> int:
    return sum(line["event"] == event for _, line in service.lines)


# --- sans la règle : ce qu'un passage trop long coûte -----------------------------------------------------------------


def test_without_the_rule_a_close_is_signed_for_nothing_and_holds_the_next(
    world: SessionWorld, leaving: Leaving, refusals: list[MoveRefusal], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Courtier factice : la seconde fermeture se signe, la base refuse par ``LEASE_STALE``, et la position attend
    l'échéance de cette commande."""
    monkeypatch.setattr(LeaseInHand, "ready", lambda _lease: True)
    world.opens(stop_loss=None)
    world.opens(stop_loss=None)
    leaving.first_lasts = LONG
    Service(world).passes(ENOUGH)
    assert refusals == [MoveRefusal.LEASE_STALE]
    assert ends(world) == {S.FILLED: 2, S.EXPIRED: 1}
    assert leaving.apart() >= LONG + SILENCE and world.broker.positions() == ()


def test_without_the_rule_a_real_terminal_reads_nothing_more_and_the_close_waits_one_pass(
    world: SessionWorld, leaving: Leaving, refusals: list[MoveRefusal], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vrai terminal : la lecture des positions est refusée avant la signature, et rien ne se signe pour rien."""
    monkeypatch.setattr(LeaseInHand, "ready", lambda _lease: True)
    unread = reads_take_quota(monkeypatch, world)
    world.opens(stop_loss=None)
    world.opens(stop_loss=None)
    leaving.first_lasts = LONG
    Service(world).passes(ENOUGH)
    assert unread[0] == "positions" and refusals == []
    assert ends(world) == {S.FILLED: 2} and leaving.apart() == LONG + PASS


@pytest.mark.parametrize("quota", [False, True], ids=["sans-quota", "avec-quota"])
def test_without_the_rule_a_long_signature_is_lost(
    world: SessionWorld,
    leaving: Leaving,
    refusals: list[MoveRefusal],
    monkeypatch: pytest.MonkeyPatch,
    quota: bool,
) -> None:
    """Le bail avait quinze secondes à la lecture des positions, et trente et une au départ. Courtier factice :
    ``LEASE_STALE``, puis l'attente de l'échéance. Vrai terminal : la vérification du compte est refusée avant, la
    commande finit ``REJECTED``, et une autre part au passage suivant."""
    monkeypatch.setattr(LeaseInHand, "ready", lambda _lease: True)
    unread = reads_take_quota(monkeypatch, world) if quota else []
    world.opens(stop_loss=None)
    seen = lasting(world, DECIDED=LONG - LATE, STORED=LATE)
    service = Service(world)
    until(service, seen)
    signed_by = world.clock.now()
    assert seen == ["DECIDED", "STORED"] and leaving.at == []
    service.passes(ENOUGH)
    waited = (leaving.at[0] - signed_by).total_seconds()
    if quota:
        assert unread[0] == "account_info" and refusals == []
        assert ends(world) == {S.REJECTED: 1, S.FILLED: 1} and waited == PASS
    else:
        assert refusals == [MoveRefusal.LEASE_STALE]
        assert ends(world) == {S.EXPIRED: 1, S.FILLED: 1} and waited >= SILENCE - LATE


def test_the_double_refuses_every_reading_of_the_terminal(world: SessionWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """Une lecture ajoutée à ``AccountReads`` et oubliée par ``xm_quota_support`` rougit ici."""
    readings = {name for name, member in vars(AccountReads).items() if callable(member) and not name.startswith("_")}
    assert readings - {"comes_from"} == set(READS)
    unread = reads_take_quota(monkeypatch, world)
    SessionLease(world).acquire()
    world.wait(SILENCE)
    reads = DevelopmentSession(world.broker, account=ACCOUNT).reads
    for name in READS:
        with pytest.raises(SharedBudgetUnavailableError):
            getattr(reads, name)()
    assert unread == list(READS)


# --- le premier départ dure, la seconde fermeture attend son tour -----------------------------------------------------


@pytest.mark.parametrize(("lasts", "beaten"), [(0, 0), (19, 0), (20, 1), (LONG, 1), (61, 1)])
def test_a_second_close_leaves_in_the_same_pass_however_long_the_first_was(
    unread: list[str],
    world: SessionWorld,
    sent: Sent,
    leaving: Leaving,
    refusals: list[MoveRefusal],
    *,
    lasts: int,
    beaten: int,
) -> None:
    tickets = {world.opens(stop_loss=None), world.opens(stop_loss=None)}
    leaving.first_lasts = lasts
    service = Service(world)
    service.passes(ENOUGH)
    assert (unread, refusals) == ([], []) and ends(world) == {S.FILLED: 2}
    assert leaving.apart() == lasts  # même passage : seule la première réponse a pris du temps
    assert sent.closes() == dict.fromkeys(tickets, 1) and world.broker.positions() == ()
    assert lines(service, "xm_lease.beaten_again") == beaten
    assert service.state is XmState.OPEN


@pytest.mark.usefixtures("unread")
def test_a_signing_cut_after_a_minute_holds_neither_close(
    world: SessionWorld, sent: Sent, refusals: list[MoveRefusal], monkeypatch: pytest.MonkeyPatch
) -> None:
    """La base a annulé la première signature : elle se refait, et la seconde fermeture ne l'attend pas."""
    tickets = {world.opens(stop_loss=None), world.opens(stop_loss=None)}
    cuts: list[str] = []
    real = world.signed.put

    def put(item: Any, *, connection: Any) -> None:
        if not cuts:
            cuts.append("coupée")
            world.wait(61)
            raise operational("25P03")
        real(item, connection=connection)

    monkeypatch.setattr(world.signed, "put", put)
    service = Service(world)
    until(service, cuts)
    assert sent.closes() == dict.fromkeys(tickets, 1)  # à ce passage-là
    service.passes(ENOUGH)
    assert refusals == [] and ends(world) == {S.FILLED: 2} and world.broker.positions() == ()


# --- le passage dure avant la signature, ou pendant elle --------------------------------------------------------------


@pytest.mark.usefixtures("unread")
@pytest.mark.parametrize("lasts", [19, 20, LONG, 61])
def test_a_close_decided_late_in_a_pass_is_signed_once(
    world: SessionWorld, sent: Sent, refusals: list[MoveRefusal], lasts: int
) -> None:
    ticket = world.opens(stop_loss=None)
    seen = lasting(world, DECIDED=lasts)
    service = Service(world)
    until(service, seen)
    assert sent.closes() == {ticket: 1}  # à ce passage-là
    service.passes(ENOUGH)
    assert refusals == [] and ends(world) == {S.FILLED: 1}


def test_a_long_signature_does_not_make_the_lease_too_old(
    unread: list[str], world: SessionWorld, sent: Sent, refusals: list[MoveRefusal]
) -> None:
    """Preuve assez récente avant de signer, trop ancienne après, et la commande vaut encore : le bail se bat de nouveau
    juste avant le départ."""
    ticket = world.opens(stop_loss=None)
    seen = lasting(world, DECIDED=LONG - LATE, STORED=LATE)
    service = Service(world)
    until(service, seen)
    assert seen == ["DECIDED", "STORED"] and sent.closes() == {ticket: 1}
    service.passes(ENOUGH)
    assert (unread, refusals) == ([], []) and ends(world) == {S.FILLED: 1}


@pytest.mark.usefixtures("unread")
def test_a_signature_longer_than_its_command_costs_one_more_and_no_wait(
    world: SessionWorld, sent: Sent, leaving: Leaving, refusals: list[MoveRefusal]
) -> None:
    """Déjà échue une fois signée, la commande ne part pas, et son échéance s'écrit aussitôt : la suivante se signe au
    passage d'après."""
    ticket = world.opens(stop_loss=None)
    seen = lasting(world, STORED=LONG)
    service = Service(world)
    until(service, seen)
    signed_by = world.clock.now()
    assert ends(world) == {S.EXPIRED: 1} and sent.requests == []
    service.passes(ENOUGH)
    assert refusals == [] and ends(world) == {S.EXPIRED: 1, S.FILLED: 1}
    assert sent.closes() == {ticket: 1}
    assert (leaving.at[0] - signed_by).total_seconds() == PASS


# --- le bail ne se prouve pas -----------------------------------------------------------------------------------------


@pytest.mark.usefixtures("unread")
def test_without_the_proof_nothing_is_signed_and_the_closes_stay_due(
    world: SessionWorld, sent: Sent, refusals: list[MoveRefusal], monkeypatch: pytest.MonkeyPatch
) -> None:
    """La base répond, mais refuse le battement : une seule demande pour les deux sorties, et le gardien peut prendre
    le relais. Au passage suivant, chacune se signe une fois."""
    tickets = {world.opens(stop_loss=None), world.opens(stop_loss=None)}
    seen = lasting(world, DECIDED=LONG)
    failed = one_beat_fails(monkeypatch, seen, STATEMENT_CUT)
    service = Service(world)
    until(service, seen)
    assert len(failed) == 1 and world.commands == {} and sent.requests == []
    assert not service.made.loop.view.exits_examined
    service.passes(ENOUGH)
    assert refusals == [] and ends(world) == {S.FILLED: 2}
    assert sent.closes() == dict.fromkeys(tickets, 1)


@pytest.mark.usefixtures("unread")
def test_a_last_reading_that_lasts_signs_nothing_without_the_proof(
    world: SessionWorld, sent: Sent, refusals: list[MoveRefusal], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le bail était prouvé avant de relire les positions ; il ne l'est plus quand le symbole a répondu."""
    ticket = world.opens(stop_loss=None)
    decided, answered = lasting(world, DECIDED=0), list[str]()
    real = AccountReads.symbol_info

    def symbol_info(reads: AccountReads, symbol: str) -> BrokerSymbolInfo:
        found = real(reads, symbol)
        if decided and not answered:
            answered.append(symbol)
            world.wait(LONG)
        return found

    monkeypatch.setattr(AccountReads, "symbol_info", symbol_info)
    failed = one_beat_fails(monkeypatch, answered, STATEMENT_CUT)
    service = Service(world)
    until(service, answered)
    assert len(failed) == 1 and world.commands == {} and sent.requests == []
    service.passes(ENOUGH)
    assert refusals == [] and ends(world) == {S.FILLED: 1} and sent.closes() == {ticket: 1}


@pytest.mark.usefixtures("unread")
@pytest.mark.parametrize(("moment", "signed"), [(Moment.DECIDED, {}), (Moment.STORED, {S.PENDING: 1})])
def test_a_lease_taken_meanwhile_sends_nothing_and_stops_everything(
    world: SessionWorld,
    sent: Sent,
    refusals: list[MoveRefusal],
    moment: Moment,
    signed: dict[CommandStatus, int],
) -> None:
    """Avant la signature, rien ne se signe ; pendant elle, la commande signée ne part pas."""
    world.opens(stop_loss=None)
    seen: list[str] = []

    def taken() -> None:
        seen.append("pris")
        world.wait(LONG)
        SessionLease(world).acquire()

    world.faults[moment], world.meanwhile[moment] = Fault.FROZEN, taken
    service = Service(world)
    until(service, seen)
    ended = service.made.loop.view.ended
    assert ended is not None and ended.halt is Halt.LEASE_TAKEN
    assert ends(world) == signed and sent.requests == [] and refusals == []


@pytest.mark.usefixtures("unread")
def test_a_base_lost_after_the_signature_sends_nothing_and_one_close_leaves_later(
    world: SessionWorld, sent: Sent, refusals: list[MoveRefusal], monkeypatch: pytest.MonkeyPatch
) -> None:
    """La liaison tombe pendant le battement d'avant le départ : le passage s'arrête là. La commande signée finit
    échue, et une seule fermeture part ensuite."""
    ticket = world.opens(stop_loss=None)
    seen = lasting(world, STORED=20)
    failed = one_beat_fails(monkeypatch, seen, CUT)
    service = Service(world)
    until(service, seen)
    assert len(failed) == 1 and ends(world) == {S.PENDING: 1} and sent.requests == []
    service.passes(ENOUGH)
    assert refusals == [] and ends(world) == {S.EXPIRED: 1, S.FILLED: 1}
    assert sent.closes() == {ticket: 1}


# --- ce qui ne bat jamais le bail -------------------------------------------------------------------------------------


@pytest.mark.parametrize(("command", "asked"), [(closing(), 1), (cancelling(), 1), (entry(), 0)])
def test_only_an_exit_asks_for_the_lease_before_it_leaves(
    world: SessionWorld, monkeypatch: pytest.MonkeyPatch, command: Command, asked: int
) -> None:
    before: list[int] = []
    left: list[int] = []

    def ready(_lease: LeaseInHand) -> bool:
        before.append(len(left))
        return False  # en échec, le journal juge : la commande lui est remise quand même

    def dispatch(_dispatcher: Dispatcher, given: Command) -> CommandStatus:
        assert given is command
        left.append(1)
        return S.CANCELLED

    monkeypatch.setattr(LeaseInHand, "ready", ready)
    monkeypatch.setattr(Dispatcher, "dispatch", dispatch)
    way = Service(world).intents.way
    assert way is not None and way.send(command) is S.CANCELLED
    assert before == [0] * asked and left == [1]
