"""La preuve d'audit en panne, sur la vraie composition du service simulé : les entrées attendent, une fermeture part.

Vrais : la boucle, le jugement, les deux émetteurs et leur signature, la passerelle, le répartiteur, le courtier
factice. Aucune étape n'est remplacée : chaque fermeture est signée, écrite, remise à la passerelle, puis exécutée.

Fictive : la base, en mémoire. Ce que PostgreSQL ajoute (droits, verrous, refus de ``tia.move_command``) se prouve dans
``tests/integration/test_pg_entry_outcomes.py``.

- **audit ou issues en panne**, ou **réponse perdue après l'écriture** : aucune entrée ne part, une fermeture part ;
- **redémarrage pendant la panne** : la même chose, avec un service neuf ;
- **coupure partielle** : la connexion du verrou de session répond encore, tout le reste de la base échoue. Rien ne
  part, **pas même une fermeture**. Elle reste due, cela se dit en critique, et elle part au retour de la base ;
- **coupure totale** : au contrôle suivant du verrou (un passage, environ 2 s), le service s'arrête pour toujours. Il
  n'ouvre plus rien, ne ferme rien et n'écrit rien, même une fois la base revenue. En simulation, le courtier disparaît
  avec le programme : la position est **perdue avec la session**, jamais fermée ni à zéro. Un démarrage est refusé
  jusqu'au constat de cette fin, puis jusqu'à un mandat signé et enregistré ensuite ;
- **coupure totale finie avant ce contrôle, sans rompre la connexion du verrou** : la fermeture est retardée, comme dans
  une coupure partielle. Toute coupure qui rompt cette connexion, même brève, arrête le service ;
- **courtier qui survit à l'arrêt**, comme le sera XM : condition avant le premier ordre XM, pas un comportement de la
  simulation. Les positions sont relues, les fermetures dues partent avant toute entrée, une seule fois ;
- **dès que des fermetures peuvent repartir** : les positions sont relues chez le courtier avant toute signature. Celle
  que son stop a fermée entre-temps n'est plus fermée par le service ; toute autre l'est une seule fois, même si la base
  retombe juste après la signature ou juste après l'envoi.

Limites de ces essais :

- **délais au retour** : la passerelle relit son journal toutes les 5 s, donc la fermeture ne part qu'à la relecture qui
  suit le retour. Une fermeture signée, mais pas partie, n'est remplacée qu'une fois échue (30 s). C'est aussi le cas
  quand le bail du compte n'a pas battu depuis 30 s : la base refuse l'envoi, et le battement ne vient qu'en fin de
  passage ;
- **redémarrage** : le service simulé le refuse, car son courtier disparaît avec lui. L'essai garde le courtier et passe
  outre ce refus, pour représenter un vrai courtier, dont la position survit au programme ;
- **première liste de positions vide après la connexion** : une fermeture déjà inscrite au carnet retient les entrées.
  Une fermeture encore inconnue du carnet, non : ici, l'entrée est refusée parce que l'historique du courtier contredit
  la liste vide. Chez XM, cet historique peut manquer lui aussi au même instant : à régler avant le premier ordre XM ;
- **heure du serveur** : toujours connue ici. Chez un vrai courtier, elle est inconnue juste après un redémarrage, et la
  décision de fermer en dépend tant que les sorties sans heure du serveur ne sont pas fusionnées ;
- **arrêt demandé, audit en panne** : tout se ferme, puis le service s'arrête sur une erreur, car la fin de la session
  ne peut pas s'écrire ;
- **pannes** : chacune répond par une erreur. Une base qui ne répond pas retarderait le passage jusqu'aux délais du
  pilote ;
- **file** : en mémoire, un message mis en échec ne revient jamais ; la vraie file le représente ;
- **fermetures essayées** : durée du mandat et arrêt demandé. L'arrêt d'urgence n'en émet encore aucune.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext, suppress
from copy import deepcopy
from dataclasses import fields, replace
from datetime import timedelta
from decimal import Decimal
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.simulated_service_support import EURUSD, PASS, SPREAD, Bench
from tests.simulation_support import SESSION
from traderia.control.exit_book import ExitDone, ExitOpened, ExitStoreError
from traderia.control_service.outcomes import NotJudgedCode
from traderia.control_service.simulated_run import Phase
from traderia.control_service.simulated_session import EndKind
from traderia.control_service.simulated_start import SessionBusyError, StartRefusedError
from traderia.core.contracts import HoldingRules, ManagementCommand, OrderCommand, Side, TradeIntent
from traderia.core.contracts.enums import CommandStatus, DealEntry, DealReason, ManagementAction, ManagementReason
from traderia.core.ports import BrokerPosition, BrokerRequest, TradeAction
from traderia.mt5.fake_broker import FakeBroker
from traderia.runtime import simulated_service
from traderia.runtime.simulated_service import RunningSession
from traderia.runtime.simulated_stores import LeasedAccount, SimulatedStores
from traderia.storage.db.budget import LeaseError
from traderia.storage.db.command_journal import CommandJournalError, CommandMoveRefusedError, MoveRefusal
from traderia.storage.db.entry_outcomes import EntryOutcome, EntryOutcomeError
from traderia.storage.db.queues import Message
from traderia.storage.db.roles import COMMAND_JOURNAL_LEASE_STALE_SECONDS
from traderia.storage.db.service_states import BeatStatus

pytestmark = pytest.mark.unit

FILLED = CommandStatus.FILLED
SECOND, THIRD = "sim-s02", "sim-s03"


class Fault(StrEnum):
    AUDIT = "audit-not-written"
    OUTCOMES = "outcomes-unreachable"
    BOTH = "audit-and-outcomes-unreachable"
    AUDIT_ANSWER = "audit-written-answer-lost"
    OUTCOME_ANSWER = "outcome-written-answer-lost"


UNREACHABLE = {Fault.AUDIT: (True, False), Fault.OUTCOMES: (False, True), Fault.BOTH: (True, True)}
KINDS = ["opening", "refused"]
TRIGGERS = ["mandate", "requested-stop"]
APART = 16  # passages entre deux achats : au-delà de la fenêtre des doublons (30 s)
LONG = 31  # passages au-delà de l'échéance d'une intention (60 s)


class Broken:
    """Panne de l'audit, des issues, ou des deux. Le journal des commandes, lui, répond."""

    def __init__(self, bench: Bench, monkeypatch: pytest.MonkeyPatch, fault: Fault) -> None:
        self.on = False
        self.only: UUID | None = None  # la seule intention touchée ; alors, les lectures répondent
        self._fault = fault
        audit_down, outcomes_down = UNREACHABLE.get(fault, (False, False))
        audit, outcomes = OSError("texte-interne"), EntryOutcomeError("texte-interne")
        self._wrap(monkeypatch, bench.audit, "record", audit, audit_down, lost=fault is Fault.AUDIT_ANSWER)
        lost = fault is Fault.OUTCOME_ANSWER
        self._wrap(monkeypatch, bench.outcomes, "record", outcomes, outcomes_down, lost=lost)
        for reading in ("settled", "unresolved"):
            self._wrap(monkeypatch, bench.outcomes, reading, outcomes, outcomes_down, lost=False)

    def _wrap(
        self, monkeypatch: pytest.MonkeyPatch, target: object, name: str, error: Exception, down: bool, *, lost: bool
    ) -> None:
        real: Callable[..., Any] = getattr(target, name)

        def call(*args: Any, **over: Any) -> Any:
            hit = self.on and self._concerns(name, args, over)
            if hit and down:
                raise error
            answer = real(*args, **over)
            if hit and lost:  # écrit, mais l'appelant ne le saura pas
                raise error
            return answer

        monkeypatch.setattr(target, name, call)

    def _concerns(self, name: str, args: tuple[Any, ...], over: dict[str, Any]) -> bool:
        if self.only is None:
            return True
        return name == "record" and str(self.only) in {str(args[0]), over.get("subject_id")}


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path)


def held(bench: Bench) -> RunningSession:
    """Une session en cours, avec une position ouverte et prouvée avant toute panne."""
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    bench.publish(SESSION)
    bench.run(running, 2)
    assert len(running.account.broker.positions()) == 1
    assert running.account.broker.send_count == 1
    bench.run(running, APART)
    return running


def buy(bench: Bench) -> TradeIntent:
    """Une ouverture que le contrôle admet : la position est gagnante, et rien ne la contredit."""
    bench.market.bid += Decimal("0.00020")
    return bench.publish(SESSION)


def sell(bench: Bench) -> TradeIntent:
    """Une intention que le contrôle refuse : opposée à la position du même compte."""
    price = bench.market.bid
    return bench.publish(
        SESSION, side=Side.SELL, stop_loss=price + Decimal("0.00100"), take_profit=price - Decimal("0.00300")
    )


def first(bench: Bench, kind: str) -> TradeIntent:
    return buy(bench) if kind == "opening" else sell(bench)


def closes(bench: Bench) -> list[ManagementCommand]:
    return [command for command in bench.base.commands_.values() if isinstance(command, ManagementCommand)]


def openings_sent(bench: Bench) -> int:
    return sum(
        bench.base.states[command.command_id].status is FILLED
        for command in bench.base.commands_.values()
        if isinstance(command, OrderCommand)
    )


def nothing_may_be_held(bench: Bench) -> None:
    """Un nouveau mandat, qui n'admet plus aucune détention : toute position est à fermer."""
    bench.sign(SESSION, version=2, supersedes_version=1, holding=HoldingRules(max_holding_days=0))


def require_close(bench: Bench, running: RunningSession, trigger: str) -> None:
    if trigger == "requested-stop":
        running.account.stop.ask()
    else:
        nothing_may_be_held(bench)


def close_leaves(bench: Bench, running: RunningSession) -> None:
    """Un passage : la fermeture est signée par la clé de ce service, envoyée et exécutée ; rien d'autre ne part.

    Après un arrêt demandé, une fois tout fermé, la fin de la session s'écrit à l'audit. S'il est en panne, elle lève et
    le service s'arrête : la fermeture, elle, est déjà faite, et c'est ce que l'essai vérifie.
    """
    broker = running.account.broker
    (position,) = broker.positions()
    sent = broker.send_count
    with suppress(OSError) if running.account.stop.asked() else nullcontext():
        bench.run(running, 1)
    (close,) = closes(bench)
    running.account.keyring.verify(close)  # lève si la signature est fausse
    assert (close.action, close.reason) == (ManagementAction.CLOSE, ManagementReason.HOLDING_RULE)
    assert close.position_ticket == position.ticket
    assert bench.base.states[close.command_id].status is FILLED
    assert (broker.positions(), broker.send_count) == ((), sent + 1)
    assert openings_sent(bench) == 1


def blocked(bench: Bench, monkeypatch: pytest.MonkeyPatch, fault: Fault, kind: str) -> tuple[RunningSession, Broken]:
    """La panne commence, une intention la rencontre, une autre attend derrière elle : aucune ne part."""
    broken = Broken(bench, monkeypatch, fault)
    running = held(bench)
    broken.on = True
    first(bench, kind)
    bench.run(running, APART)
    buy(bench)
    bench.run(running, 4)
    assert (running.account.broker.send_count, openings_sent(bench)) == (1, 1)
    return running, broken


# --- le banc lui-même -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_without_a_fault_the_same_intents_leave(kind: str, bench: Bench) -> None:
    """Sinon « rien n'est parti » ne prouverait rien : ici, chaque bonne intention part."""
    running = held(bench)
    wanted = first(bench, kind)
    bench.run(running, 2)
    expected = EntryOutcome.ISSUED if kind == "opening" else EntryOutcome.REFUSED
    assert bench.outcomes.rows[wanted.intent_id] is expected
    assert running.account.broker.send_count == (2 if kind == "opening" else 1)
    if kind == "refused":
        buy(bench)
        bench.run(running, 2)
        assert running.account.broker.send_count == 2


# --- l'audit ou les issues en panne, réponse perdue comprise ----------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("fault", Fault)
def test_entries_wait_while_the_proof_fails_then_come_back(
    fault: Fault, kind: str, bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    running, broken = blocked(bench, monkeypatch, fault, kind)
    bench.run(running, LONG)  # au-delà de l'échéance des deux intentions
    assert (running.account.broker.send_count, openings_sent(bench)) == (1, 1)

    broken.on = False
    bench.run(running, LONG)
    assert running.account.broker.send_count == 1  # aucune ancienne intention ne part après coup
    assert bench.outcomes.unresolved(SESSION, expired_at=bench.clock.now()) == ()
    buy(bench)
    bench.run(running, 2)
    assert (running.account.broker.send_count, openings_sent(bench)) == (2, 2)


@pytest.mark.parametrize("trigger", TRIGGERS)
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("fault", Fault)
def test_a_close_leaves_while_the_proof_fails(
    fault: Fault, kind: str, trigger: str, bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    running, _ = blocked(bench, monkeypatch, fault, kind)
    require_close(bench, running, trigger)
    close_leaves(bench, running)


# --- redémarrage pendant la panne -------------------------------------------------------------------------------------


def restarted(bench: Bench, monkeypatch: pytest.MonkeyPatch, old: RunningSession) -> RunningSession:
    """Un service neuf sur la même base et le même courtier : mémoire, trousseau et traces dues sont perdus.

    Le service simulé refuse ce redémarrage : l'essai garde le courtier et passe outre (limites, en tête du fichier).
    """
    bench.base.locked_by = None  # le serveur reprend le verrou et le bail avec la connexion
    bench.base.leases.clear()
    monkeypatch.setattr(simulated_service, "open_fake_broker", lambda *_, **__: old.account.broker)
    monkeypatch.setattr(simulated_service._Composition, "open_register", lambda self: None)  # déjà ouvert
    stores, service = bench.stores(), bench.service()
    service._stores = stores
    port = service._port()
    port.take_lock()
    port.take_lease(SESSION)
    made = service._composed(SESSION, bench.world(bench.clock), service._kill_switch((SESSION,)), port.leased(SESSION))
    return RunningSession(made, port, stores, SESSION)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("fault", Fault)
def test_after_a_restart_during_the_fault_entries_still_wait(
    fault: Fault, kind: str, bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, broken = blocked(bench, monkeypatch, fault, kind)
    running = restarted(bench, monkeypatch, old)
    bench.run(running, APART)
    buy(bench)
    bench.run(running, LONG)
    assert (running.account.broker.send_count, openings_sent(bench)) == (1, 1)

    broken.on = False
    bench.run(running, LONG)
    assert running.account.broker.send_count == 1
    buy(bench)
    bench.run(running, 2)
    assert (running.account.broker.send_count, openings_sent(bench)) == (2, 2)


@pytest.mark.parametrize("trigger", TRIGGERS)
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("fault", Fault)
def test_after_a_restart_during_the_fault_a_close_leaves(
    fault: Fault, kind: str, trigger: str, bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    old, _ = blocked(bench, monkeypatch, fault, kind)
    running = restarted(bench, monkeypatch, old)
    bench.run(running, 1)
    assert len(running.account.broker.positions()) == 1
    require_close(bench, running, trigger)
    close_leaves(bench, running)


# --- une seule trace manque -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("restart", [False, True], ids=["same-process", "restarted"])
@pytest.mark.parametrize("fault", [Fault.AUDIT, Fault.OUTCOMES, Fault.AUDIT_ANSWER])
def test_one_missing_proof_holds_the_next_intent_whose_own_proof_would_pass(
    fault: Fault, restart: bool, bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La panne ne touche que la trace du refus. Rien n'empêcherait l'ouverture suivante de partir, sauf la règle."""
    broken = Broken(bench, monkeypatch, fault)
    running = held(bench)
    broken.on, broken.only = True, sell(bench).intent_id
    bench.run(running, APART)
    if restart:
        running = restarted(bench, monkeypatch, running)
    wanted = buy(bench)
    bench.run(running, 10)
    assert running.account.broker.send_count == 1
    assert wanted.intent_id not in bench.outcomes.rows  # ni partie, ni jugée : elle attend

    broken.on = False
    bench.run(running, 3)
    assert bench.outcomes.rows[broken.only] is EntryOutcome.REFUSED
    assert bench.outcomes.rows[wanted.intent_id] is EntryOutcome.ISSUED
    assert (running.account.broker.send_count, openings_sent(bench)) == (2, 2)


def test_after_a_restart_an_intent_still_held_by_the_dead_process_holds_the_next(
    bench: Bench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La file ne rend pas encore l'intention sans trace : la suivante arrive la première, et ne part pas."""
    broken = Broken(bench, monkeypatch, Fault.AUDIT)
    running = held(bench)
    broken.on, broken.only = True, sell(bench).intent_id
    bench.run(running, APART)
    running = restarted(bench, monkeypatch, running)
    wanted, claim = buy(bench), bench.base.claim

    def without_the_first(worker: str, *, limit: int = 1) -> list[Message]:
        found = [message for message in claim(worker, limit=9) if message.dedup_key != str(broken.only)]
        return found[:limit]

    monkeypatch.setattr(bench.base, "claim", without_the_first)
    bench.run(running, 2)
    assert running.account.broker.send_count == 1
    assert bench.outcomes.rows[wanted.intent_id] is EntryOutcome.NOT_JUDGED
    (told,) = [event for event in bench.audit.events() if event.subject_id == str(wanted.intent_id)]
    assert told.payload["code"] == NotJudgedCode.EARLIER_INTENT_UNPROVEN.value


# --- la base coupée ---------------------------------------------------------------------------------------------------


class Cut(StrEnum):
    """Ce que la coupure emporte."""

    NOTHING = "nothing"
    ALL_BUT_LOCK_AND_MANDATES = "all-but-the-lock-and-the-mandates"
    ALL_BUT_LOCK = "all-but-the-lock"
    EVERYTHING = "everything"


def engine_error(text: str) -> OperationalError:
    return OperationalError(text, None, Exception(text))


ERRORS: dict[str, Callable[[str], Exception]] = {
    "issuing": engine_error,
    "mandates": engine_error,
    "register": engine_error,
    "commands": CommandJournalError,
    "records": engine_error,
    "history": engine_error,
    "intents": engine_error,
    "outcomes": EntryOutcomeError,
    "exits": ExitStoreError,
    "execution": engine_error,
    "audit": engine_error,
    "journal": CommandJournalError,
}
"""Par accès à la base, l'erreur que lève son vrai module quand PostgreSQL ne répond pas."""


class CutBench(Bench):
    """``Bench``, où tout ce que le service lit ou écrit en base passe par un seul interrupteur : ``cut``.

    Chaque champ de ``SimulatedStores`` est enveloppé ; un champ nouveau et inconnu ici fait échouer tous les essais.
    """

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        super().__init__(monkeypatch, tmp_path)
        self.cut = Cut.NOTHING
        self.falls_after_the_lock_check = False

    def stores(self) -> SimulatedStores:
        real = super().stores()
        through = {item.name: self._through(item.name, getattr(real, item.name)) for item in fields(real)}
        return replace(real, **through)

    def unreachable(self, name: str) -> bool:
        if name == "mandates" and self.cut is Cut.ALL_BUT_LOCK_AND_MANDATES:
            return False
        return self.cut is not Cut.NOTHING

    def _through(self, name: str, real: Any) -> Any:
        if name == "lock":
            return CutLock(self, real)
        if name == "open_account":
            return lambda account_ref: self._leased(real(account_ref))
        if name == "open_scope":  # lue au démarrage seulement ; aucun essai ne démarre pendant une coupure
            return real
        if name in {"verify", "hidden_tables"}:
            return self._called(real)
        if name == "heartbeats":
            return tuple(CutBeat(self, beat) for beat in real)
        absent = name == "entries" and real is None  # ce banc ne donne pas les numéros d'ordre des entrées
        return None if absent else CutStore(self, name, real)

    def _called(self, real: Callable[[], Any]) -> Callable[[], Any]:
        def call() -> Any:
            if self.unreachable("integrity"):
                raise engine_error("texte-interne")
            return real()

        return call

    def _leased(self, real: LeasedAccount) -> LeasedAccount:
        lease = CutLease(self, real.lease)
        journal: Any = CutJournal(self, real.journal, lease)
        return LeasedAccount(lease=lease, journal=journal)


class CutStore:
    """Chaque méthode lève pendant la coupure ; sinon, la vraie répond."""

    def __init__(self, bench: CutBench, name: str, real: Any) -> None:
        self._bench, self._name, self._real, self._error = bench, name, real, ERRORS[name]

    def __getattr__(self, called: str) -> Any:
        return partial(self._call, called)

    def _call(self, called: str, *args: Any, **over: Any) -> Any:
        if self._bench.unreachable(self._name):
            raise self._error("texte-interne")
        return getattr(self._real, called)(*args, **over)


class CutLock:
    """Comme ``SimulationLock`` : une lecture en erreur le perd pour toujours, même si la base revient aussitôt."""

    def __init__(self, bench: CutBench, real: Any) -> None:
        self._bench, self._real, self._lost = bench, real, False

    def take(self) -> None:
        self._real.take()

    def held(self) -> bool:
        self._lost = self._lost or self._bench.cut is Cut.EVERYTHING
        answer = not self._lost and bool(self._real.held())
        if self._bench.falls_after_the_lock_check:
            self._bench.falls_after_the_lock_check, self._bench.cut = False, Cut.EVERYTHING
        return answer

    def release(self) -> None:
        self._real.release()


class CutBeat:
    """Comme ``ServiceHeartbeat`` : base injoignable, il rend ``False``."""

    def __init__(self, bench: CutBench, real: Any) -> None:
        self._bench, self._real = bench, real

    def beat(self, status: BeatStatus) -> bool:
        return not self._bench.unreachable("heartbeats") and bool(self._real.beat(status))


class CutLease:
    """Le bail du compte, avec son âge : sans battement depuis 30 s, ``tia.move_command`` refuse un envoi."""

    def __init__(self, bench: CutBench, real: Any) -> None:
        self._bench, self._real = bench, real
        self._beaten_at = bench.clock.now()

    def acquire(self) -> None:
        self._real.acquire()
        self._beaten_at = self._bench.clock.now()

    def heartbeat(self) -> None:
        if self._bench.unreachable("lease"):
            raise LeaseError("texte-interne")
        self._real.heartbeat()
        self._beaten_at = self._bench.clock.now()

    def release(self) -> None:
        self._real.release()

    @property
    def stale(self) -> bool:
        return self._bench.clock.now() - self._beaten_at >= timedelta(seconds=COMMAND_JOURNAL_LEASE_STALE_SECONDS)


class CutJournal(CutStore):
    def __init__(self, bench: CutBench, real: Any, lease: CutLease) -> None:
        super().__init__(bench, "journal", real)
        self._lease = lease

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str) -> None:
        if after is CommandStatus.SENDING and self._lease.stale and not self._bench.unreachable("journal"):
            raise CommandMoveRefusedError(MoveRefusal.LEASE_STALE)
        self._call("move", command_id, before, after, reason)


class Due(StrEnum):
    """Où en est la fermeture quand la base tombe."""

    RECORDED = "recorded-before"  # inscrite au carnet, puis retenue faute de prix
    UNREAD = "mandate-unread"  # le mandat qui l'exige vient d'être signé, et la coupure empêche de le lire
    UNWRITTEN = "not-recorded"  # le mandat se lit encore, mais la sortie ne peut pas s'inscrire


TOTAL = [Due.RECORDED, Due.UNREAD]  # dans une coupure totale, le mandat ne se lit pas non plus
SETTLED = 12  # passages : au-delà des 10 s entre les deux lectures qui prouvent une absence
LATE = 40  # passages : au-delà de la vie d'une commande (30 s) et de l'attente entre deux essais


@pytest.fixture
def cuttable(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CutBench:
    return CutBench(monkeypatch, tmp_path)


def become_due(bench: CutBench, running: RunningSession, due: Due) -> None:
    """Le dernier fait avant la coupure. Sauf ``RECORDED``, aucun passage n'a lieu entre la signature et elle."""
    if due is not Due.RECORDED:
        nothing_may_be_held(bench)
        return
    with no_price(bench):
        nothing_may_be_held(bench)
        bench.run(running, 1)
    assert running.account.steps.due_exits()


@contextmanager
def no_price(bench: CutBench) -> Iterator[None]:
    bench.market.is_closed = True
    yield
    bench.market.is_closed = False


@contextmanager
def outage(bench: CutBench, running: RunningSession, cut: Cut, passes: int) -> Iterator[None]:
    """La base tombe, puis revient. Du premier passage au dernier, rien n'est signé ni envoyé."""
    broker = running.account.broker
    before = (len(closes(bench)), broker.send_count)
    bench.cut = cut
    bench.run(running, passes)
    yield
    bench.cut = Cut.NOTHING
    assert (len(closes(bench)), broker.send_count) == before


@contextmanager
def partial_outage(bench: CutBench, running: RunningSession, due: Due, passes: int = 3) -> Iterator[None]:
    """La connexion du verrou répond encore : le service continue. Tout le reste échoue."""
    become_due(bench, running, due)
    cut = Cut.ALL_BUT_LOCK_AND_MANDATES if due is Due.UNWRITTEN else Cut.ALL_BUT_LOCK
    with outage(bench, running, cut, passes):
        yield


def reach_stop(bench: CutBench, broker: FakeBroker, position: BrokerPosition) -> None:
    """Le prix passe sous le stop : c'est le courtier qui ferme, sans le service."""
    assert position.stop_loss is not None
    bench.market.bid = position.stop_loss - Decimal("0.00010")
    broker.push_tick(EURUSD, bench.market.bid, bench.market.bid + SPREAD)
    assert position.ticket not in {held_.ticket for held_ in broker.positions()}


def move_stop(broker: FakeBroker, position: BrokerPosition) -> Decimal:
    """Le stop change chez le courtier, à l'insu du service : une fermeture bâtie sur une vieille lecture se voit."""
    assert position.stop_loss is not None
    moved = position.stop_loss + Decimal("0.00010")
    request = BrokerRequest(
        action=TradeAction.SLTP,
        symbol=position.symbol,
        position_ticket=position.ticket,
        stop_loss=moved,
        take_profit=position.take_profit,
    )
    broker.send(request)
    (now,) = [held_ for held_ in broker.positions() if held_.ticket == position.ticket]
    assert now.stop_loss == moved
    return moved


def exits_of(bench: CutBench, ticket: int) -> tuple[int, int]:
    """Au journal des sorties : combien de fois celle-ci est devenue due, et combien de fois elle est finie."""
    events = [event for event in bench.exits.events() if event.position_ticket == ticket]
    return (
        sum(isinstance(event, ExitOpened) for event in events),
        sum(isinstance(event, ExitDone) for event in events),
    )


def exit_deals(bench: CutBench, ticket: int) -> list[DealReason]:
    """Au registre : les transactions qui ont fermé cette position."""
    return [deal.reason for deal in bench.base.deals if (deal.position_ticket, deal.entry) == (ticket, DealEntry.OUT)]


def ends_of(bench: CutBench) -> list[CommandStatus]:
    """L'état de chaque fermeture signée, dans l'ordre."""
    return [bench.base.states[close.command_id].status for close in closes(bench)]


def written(bench: CutBench) -> dict[str, Any]:
    """Tout ce que le service écrit : la base, l'audit, les issues, le carnet des sorties. Le producteur écrit les
    intentions et leur file ; le verrou et le bail se rendent."""
    others = {"clock", "down", "intents", "queue", "locked_by", "leases"}
    base = {item.name: deepcopy(getattr(bench.base, item.name)) for item in fields(bench.base)}
    return {
        **{name: value for name, value in base.items() if name not in others},
        "audit": tuple(bench.audit.events()),
        "outcomes": dict(bench.outcomes.rows),
        "exits": tuple(bench.exits.events()),
    }


def buy_later(bench: CutBench) -> TradeIntent:
    """Un achat admis, encore valable après l'arrêt et le nouveau démarrage."""
    bench.market.bid += Decimal("0.00020")
    return bench.publish(SESSION, expires_at=bench.clock.now() + timedelta(minutes=5))


def note_broker(monkeypatch: pytest.MonkeyPatch, bench: CutBench, broker: FakeBroker, *, hidden: int) -> list[str]:
    """Ce que le service demande au courtier, dans l'ordre. Pendant ``hidden`` passages, sa liste est vide."""
    facts: list[str] = []
    positions, send = broker.positions, broker.send
    shown_at = bench.clock.now() + timedelta(seconds=hidden * PASS)

    def read() -> tuple[BrokerPosition, ...]:
        facts.append("read")
        return () if hidden and bench.clock.now() <= shown_at else positions()

    def sent(request: BrokerRequest) -> Any:
        facts.append("entry" if request.position_ticket is None else "close")
        return send(request)

    monkeypatch.setattr(broker, "positions", read)
    monkeypatch.setattr(broker, "send", sent)
    return facts


# --- coupure partielle : le verrou répond, tout le reste échoue -------------------------------------------------------


@pytest.mark.parametrize("due", Due)
def test_in_a_partial_outage_nothing_leaves_and_the_close_waits_for_the_return(due: Due, cuttable: CutBench) -> None:
    """Aucun envoi sans journal, sorties comprises : règle plus ancienne que la preuve d'audit, inchangée par elle."""
    bench, running = cuttable, held(cuttable)
    broker, steps = running.account.broker, running.account.steps
    (position,) = broker.positions()
    with partial_outage(bench, running, due, passes=0):
        buy(bench)
        beats = len(bench.base.beats)
        with capture_logs() as logs:
            states = bench.run(running, 10)
        assert {state.phase for state in states} == {Phase.RUNNING}
        (still,) = broker.positions()  # toujours ouverte, avec le même stop chez le courtier
        assert (still.ticket, still.stop_loss) == (position.ticket, position.stop_loss)
        assert still.stop_loss is not None
        assert len(bench.base.beats) == beats
        if due is Due.RECORDED:
            assert [exit_.position_ticket for exit_ in steps.due_exits() or ()] == [position.ticket]
    cause = {
        Due.RECORDED: "runtime.exit_signing_failed",
        Due.UNREAD: "mandate_exits.no_mandate",
        Due.UNWRITTEN: "exit_duty_not_written",
    }
    told = {log["event"] for log in logs if log["log_level"] == "critical"}
    assert {"gateway.rebuild_failed", "simulated_steps.lease_lost", cause[due]} <= told
    assert "texte-interne" not in repr(logs)
    bench.run(running, 5)
    (close,) = closes(bench)
    assert (close.position_ticket, ends_of(bench)) == (position.ticket, [FILLED])
    assert broker.positions() == ()


@pytest.mark.parametrize("passes", [0, 3], ids=["seen-after", "seen-during"])
@pytest.mark.parametrize("due", Due)
def test_after_a_partial_outage_a_position_closed_by_its_stop_is_never_closed_again(
    due: Due, passes: int, cuttable: CutBench
) -> None:
    """``seen-after`` : le stop joue au dernier instant, et le service ne l'apprend qu'une fois la base revenue."""
    bench, running = cuttable, held(cuttable)
    broker, steps = running.account.broker, running.account.steps
    (position,) = broker.positions()
    with partial_outage(bench, running, due):
        reach_stop(bench, broker, position)
        bench.run(running, passes)
    bench.run(running, SETTLED)
    assert (closes(bench), broker.send_count) == ([], 1)  # rien de signé, rien d'envoyé
    # Due une fois, finie une fois, sur deux lectures. Mandat jamais lu : au retour, il n'y a plus rien à fermer.
    assert exits_of(bench, position.ticket) == ((0, 0) if due is Due.UNREAD else (1, 1))
    assert steps.due_exits() == ()
    assert exit_deals(bench, position.ticket) == [DealReason.SL]  # la perte du stop est au registre
    assert bench.base.beats[-1] is BeatStatus.RUNNING


@pytest.mark.parametrize("stopped", [False, True], ids=["both-still-open", "one-closed-by-its-stop"])
@pytest.mark.parametrize("due", Due)
def test_after_a_partial_outage_each_position_still_open_is_closed_once(
    due: Due, stopped: bool, cuttable: CutBench
) -> None:
    bench, running = cuttable, held(cuttable)
    broker, steps = running.account.broker, running.account.steps
    (older,) = broker.positions()
    buy(bench)
    bench.run(running, 2)
    (newer,) = [position for position in broker.positions() if position.ticket != older.ticket]
    with partial_outage(bench, running, due):
        if stopped:
            reach_stop(bench, broker, newer)  # son stop est plus haut : l'autre tient
        bench.run(running, 3)
        assert len(broker.positions()) == (1 if stopped else 2)
    bench.run(running, LATE)
    wanted = [older.ticket] if stopped else [older.ticket, newer.ticket]
    assert sorted(close.position_ticket or 0 for close in closes(bench)) == wanted
    assert ends_of(bench) == [FILLED] * len(wanted)
    assert (broker.positions(), broker.send_count) == ((), 2 + len(wanted))  # deux ouvertures, puis une fois chacune
    for ticket in wanted:
        assert (exits_of(bench, ticket), exit_deals(bench, ticket)) == ((1, 1), [DealReason.EXPERT])
    if stopped:  # jamais inscrite pendant la coupure, elle n'a plus à l'être : elle est partie
        assert exits_of(bench, newer.ticket) == ((1, 1) if due is Due.RECORDED else (0, 0))
        assert exit_deals(bench, newer.ticket) == [DealReason.SL]
    assert steps.due_exits() == ()


@pytest.mark.parametrize("due", Due)
def test_after_a_partial_outage_the_broker_is_read_before_the_first_signature(
    due: Due, cuttable: CutBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le stop change après le dernier passage de la coupure : la fermeture signée porte le nouveau. La lecture dont
    elle vient a donc eu lieu après le retour de la base."""
    bench, running = cuttable, held(cuttable)
    broker = running.account.broker
    (position,) = broker.positions()
    with partial_outage(bench, running, due):
        pass
    moved = move_stop(broker, position)
    facts: list[str] = []
    for target, name, fact in ((broker, "positions", "read"), (broker, "send", "sent"), (bench.base, "put", "signed")):
        note_calls(monkeypatch, target, name, fact, facts)
    bench.run(running, at_once(bench))
    (close,) = closes(bench)
    assert (close.current_stop_loss, ends_of(bench)) == (moved, [FILLED])
    assert broker.positions() == ()
    assert facts.count("signed") == facts.count("sent") == 1
    assert facts[0] == "read" and facts.index("signed") < facts.index("sent")
    assert facts[facts.index("signed") - 1] == "read"


def at_once(bench: CutBench) -> int:
    """« Aussitôt », en passages : dès que la passerelle relit le journal, à son délai."""
    return bench.settings.loop.rebuild_retry_seconds // PASS + 1


def note_calls(monkeypatch: pytest.MonkeyPatch, target: object, name: str, fact: str, facts: list[str]) -> None:
    real: Callable[..., Any] = getattr(target, name)

    def call(*args: Any, **over: Any) -> Any:
        if fact != "signed" or isinstance(args[0], ManagementCommand):
            facts.append(fact)
        return real(*args, **over)

    monkeypatch.setattr(target, name, call)


@pytest.mark.parametrize("second", ["no-second-outage", "right-after-the-signature", "right-after-the-send"])
@pytest.mark.parametrize("due", Due)
def test_many_passes_and_a_second_partial_outage_close_the_position_once(
    due: Due, second: str, cuttable: CutBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench, running = cuttable, held(cuttable)
    broker = running.account.broker
    (position,) = broker.positions()
    with partial_outage(bench, running, due):
        pass
    if second != "no-second-outage":
        target, name = (bench.base, "put") if second == "right-after-the-signature" else (broker, "send")
        fall_after(bench, monkeypatch, target, name)
        bench.run(running, 8)
        assert bench.cut is Cut.ALL_BUT_LOCK  # la seconde coupure a bien eu lieu
        assert ends_of(bench) == [CommandStatus.PENDING if name == "put" else CommandStatus.SENDING]
        assert broker.send_count == (1 if name == "put" else 2)
        bench.cut = Cut.NOTHING
    bench.run(running, LATE)
    assert (broker.positions(), broker.send_count) == ((), 2)  # une ouverture, une fermeture, jamais deux
    assert exit_deals(bench, position.ticket) == [DealReason.EXPERT]
    if second == "right-after-the-signature":  # la première n'est jamais partie : échue, puis remplacée
        assert ends_of(bench) == [CommandStatus.EXPIRED, FILLED]
        old, new = closes(bench)
        waited = new.created_at - old.expires_at
        assert timedelta(0) <= waited <= timedelta(seconds=bench.settings.loop.sweep_period_seconds + PASS)
    else:
        assert ends_of(bench) == [FILLED]
    assert exits_of(bench, position.ticket) == (1, 1)
    assert running.account.steps.due_exits() == ()


def fall_after(bench: CutBench, monkeypatch: pytest.MonkeyPatch, target: object, name: str) -> None:
    """La base tombe juste après le premier appel de fermeture : écrit, ou envoyé et exécuté."""
    real: Callable[..., Any] = getattr(target, name)
    fallen: list[bool] = []

    def call(*args: Any, **over: Any) -> Any:
        answer = real(*args, **over)
        if not fallen and (name == "send" or isinstance(args[0], ManagementCommand)):
            fallen.append(True)
            bench.cut = Cut.ALL_BUT_LOCK
        return answer

    monkeypatch.setattr(target, name, call)


@pytest.mark.parametrize(("passes", "refused"), [(14, False), (15, True), (16, False)])
def test_after_thirty_seconds_without_a_heartbeat_the_close_may_wait_but_leaves_once(
    passes: int, refused: bool, cuttable: CutBench
) -> None:
    """Le bail du compte a vieilli, et il ne bat qu'en fin de passage. Si la passerelle se rouvre dès le premier passage
    du retour, la fermeture se signe avant le battement : la base refuse l'envoi, et une autre ne la remplace qu'à son
    échéance. Un passage plus tard, elle part aussitôt. C'est le comportement présent, mesuré ici, et non une règle."""
    bench, running = cuttable, held(cuttable)
    broker = running.account.broker
    (position,) = broker.positions()
    with partial_outage(bench, running, Due.UNREAD, passes):
        pass
    returned = bench.clock.now()
    bench.run(running, LATE)
    assert (broker.positions(), broker.send_count) == ((), 2)
    assert exit_deals(bench, position.ticket) == [DealReason.EXPERT]
    assert ends_of(bench) == ([CommandStatus.EXPIRED, FILLED] if refused else [FILLED])
    waited = closes(bench)[-1].created_at - returned
    life = timedelta(seconds=30)
    if refused:
        assert life < waited <= life + timedelta(seconds=bench.settings.loop.sweep_period_seconds + PASS)
    else:
        assert waited <= timedelta(seconds=at_once(bench) * PASS)


@pytest.mark.parametrize("asked", ["before-the-outage", "during-the-outage"])
def test_after_a_partial_outage_a_requested_stop_closes_each_position_once(asked: str, cuttable: CutBench) -> None:
    bench, running = cuttable, held(cuttable)
    broker, stop = running.account.broker, running.account.stop
    buy(bench)
    bench.run(running, 2)
    tickets = [position.ticket for position in broker.positions()]
    if asked == "before-the-outage":
        with no_price(bench):
            stop.ask()
            bench.run(running, 1)
        assert [exit_.position_ticket for exit_ in running.account.steps.due_exits() or ()] == tickets
    with outage(bench, running, Cut.ALL_BUT_LOCK, passes=0):
        if asked == "during-the-outage":
            stop.ask()
        bench.run(running, 3)
        assert [position.ticket for position in broker.positions()] == tickets
    state = bench.run(running, SETTLED)[-1]
    assert [close.position_ticket for close in closes(bench)] == tickets
    assert ends_of(bench) == [FILLED] * 2
    assert (broker.positions(), broker.send_count) == ((), 4)  # deux ouvertures, deux fermetures
    assert state.phase is Phase.ENDED and state.end is not None
    # Demandé pendant la coupure, l'arrêt n'a pas pu s'écrire : la fin n'est jamais dite ordinaire.
    assert state.end.kind is (EndKind.ORDINARY if asked == "before-the-outage" else EndKind.NOT_CONSTATED)


# --- coupure totale : le verrou échoue aussi --------------------------------------------------------------------------


@pytest.mark.parametrize("due", TOTAL)
def test_a_total_outage_over_before_the_next_lock_check_only_delays_the_close(due: Due, cuttable: CutBench) -> None:
    """La base tombe juste après le contrôle du verrou et revient avant le suivant, sans couper sa connexion."""
    bench, running = cuttable, held(cuttable)
    broker = running.account.broker
    (position,) = broker.positions()
    become_due(bench, running, due)
    bench.falls_after_the_lock_check = True
    bench.run(running, 1)
    assert bench.cut is Cut.EVERYTHING  # elle a bien eu lieu
    assert (closes(bench), broker.send_count) == ([], 1)
    bench.cut = Cut.NOTHING
    states = bench.run(running, at_once(bench))
    assert {state.phase for state in states} == {Phase.RUNNING}
    (close,) = closes(bench)
    assert (close.position_ticket, ends_of(bench)) == (position.ticket, [FILLED])
    assert (broker.positions(), broker.send_count) == ((), 2)


@pytest.mark.parametrize("falls", ["before-the-lock-check", "after-the-lock-check"])
@pytest.mark.parametrize("due", [None, *TOTAL], ids=["nothing-due", *TOTAL])
def test_after_a_total_outage_the_service_stops_and_neither_trades_nor_writes(
    due: Due | None, falls: str, cuttable: CutBench
) -> None:
    """Un achat attend avant la coupure, un autre après le retour. ``nothing-due`` : rien d'autre ne les retiendrait."""
    bench, running = cuttable, held(cuttable)
    if due is not None:
        become_due(bench, running, due)
    buy(bench)
    before = written(bench)
    if falls == "after-the-lock-check":
        bench.falls_after_the_lock_check = True
        (state,) = bench.run(running, 1)
        assert (state.phase, bench.cut) == (Phase.RUNNING, Cut.EVERYTHING)  # ce passage a déjà perdu la base
    bench.cut = Cut.EVERYTHING
    (state,) = bench.run(running, 1)
    assert state.phase is Phase.LOCK_LOST  # dès le premier contrôle du verrou
    bench.run(running, 2)
    bench.cut = Cut.NOTHING
    buy(bench)
    assert {state.phase for state in bench.run(running, LATE)} == {Phase.LOCK_LOST}
    running.close()  # ce que fait le programme en sortant
    assert (bench.base.locked_by, bench.base.leases) == (None, set())  # rien d'autre n'a changé en base
    assert written(bench) == before
    assert running.account.broker.send_count == 1


@pytest.mark.parametrize("recorded_by", ["constate-command", "refused-start"])
def test_after_a_total_outage_a_start_needs_the_recorded_end_then_a_new_mandate(
    recorded_by: str, cuttable: CutBench
) -> None:
    """Un démarrage constate lui-même la fin de la session coupée, puis refuse : il faut une décision plus récente."""
    bench, running = cuttable, held(cuttable)
    bench.sign(SECOND)  # d'avance : cela ne suffira pas
    buy_later(bench)
    with outage(bench, running, Cut.EVERYTHING, passes=1):
        pass
    with pytest.raises(SessionBusyError):
        bench.service().start(SECOND)  # l'ancien programme n'est pas encore sorti
    running.close()
    before = dict(bench.base.states)
    (cut,) = bench.sessions()
    assert cut.end is None
    if recorded_by == "constate-command":
        assert bench.service().constate(SESSION) == (SESSION,)
    else:
        with pytest.raises(StartRefusedError, match="n'a pas de fin constatée"):
            bench.service().start(SECOND)
    (cut,) = bench.sessions()
    assert cut.end is not None
    assert (cut.end.kind, cut.end.open_positions) == (EndKind.NOT_CONSTATED, 1)  # perdue, jamais dite fermée
    with pytest.raises(StartRefusedError, match="nouvelle décision nécessaire"):
        bench.service().start(SECOND)
    with pytest.raises(StartRefusedError, match="ce compte a déjà eu une session"):
        bench.service().start(SESSION)

    bench.clock.advance(60)
    bench.sign(THIRD)
    following = bench.service().start(THIRD)
    bench.run(following, 5)
    assert (following.account.broker.positions(), following.account.broker.send_count) == ((), 0)
    assert dict(bench.base.states) == before  # aucune ancienne commande n'a bougé ; l'achat laissé n'est pas parti


# --- condition avant le premier ordre XM : un courtier qui survit à l'arrêt -------------------------------------------
#
# Le service simulé n'a pas ce comportement : son courtier disparaît avec le programme, et il refuse ce démarrage.


@pytest.mark.parametrize("gone", [False, True], ids=["still-open", "closed-by-its-stop"])
@pytest.mark.parametrize("due", TOTAL)
def test_with_a_broker_that_survives_the_stop_positions_are_read_again_then_closed_once(
    due: Due, gone: bool, cuttable: CutBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    bench, running = cuttable, held(cuttable)
    broker = running.account.broker
    (position,) = broker.positions()
    become_due(bench, running, due)
    with outage(bench, running, Cut.EVERYTHING, passes=3):
        if gone:
            reach_stop(bench, broker, position)
    assert {state.phase for state in bench.run(running, 3)} == {Phase.LOCK_LOST}
    assert (closes(bench), broker.send_count) == ([], 1)

    moved = None if gone else move_stop(broker, position)
    sent = broker.send_count
    following = restarted(bench, monkeypatch, running)
    bench.run(following, LATE)
    signed = [(close.position_ticket, close.current_stop_loss) for close in closes(bench)]
    assert signed == ([] if gone else [(position.ticket, moved)])
    assert (broker.positions(), broker.send_count) == ((), sent + (0 if gone else 1))
    assert exit_deals(bench, position.ticket) == [DealReason.SL if gone else DealReason.EXPERT]
    assert following.account.steps.due_exits() == ()


@pytest.mark.parametrize("first_answer", ["complete", "no-position-yet", "no-price-yet"])
@pytest.mark.parametrize("due", TOTAL)
def test_with_a_broker_that_survives_the_stop_due_closes_leave_before_any_entry(
    due: Due, first_answer: str, cuttable: CutBench, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``no-position-yet`` : juste après la connexion, le courtier rend une liste vide, comme si tout était fermé."""
    bench, running = cuttable, held(cuttable)
    broker = running.account.broker
    (position,) = broker.positions()
    become_due(bench, running, due)
    with outage(bench, running, Cut.EVERYTHING, passes=2):
        pass
    early = buy_later(bench)
    facts = note_broker(monkeypatch, bench, broker, hidden=3 if first_answer == "no-position-yet" else 0)
    following = restarted(bench, monkeypatch, running)
    with no_price(bench) if first_answer == "no-price-yet" else nullcontext():
        bench.run(following, 3)
        if first_answer != "complete":
            assert not {"close", "entry"} & set(facts)
    bench.run(following, at_once(bench))
    assert [close.position_ticket for close in closes(bench)] == [position.ticket]
    assert ends_of(bench) == [FILLED]
    assert facts.index("read") < facts.index("close") and "entry" not in facts
    assert bench.outcomes.rows[early.intent_id] is EntryOutcome.NOT_JUDGED  # refusé, pas seulement retardé

    bench.run(following, APART)
    buy(bench)
    bench.run(following, 1)
    assert [fact for fact in facts if fact != "read"] == ["close", "entry"]  # une fois tout fermé, un achat repart
