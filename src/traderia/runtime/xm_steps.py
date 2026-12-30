"""Les étapes de la boucle d'un compte XM (``control_service.xm_loop.XmSteps``), sur les pièces du service (ADR 0058).

Assemblage seulement : aucun seuil, aucune règle. Les sorties sont dans ``xm_exits``, la relecture des issues inconnues
dans ``mt5.xm_settling``, et ce qui interrompt la boucle dans ``xm_failures``.

- **Un échec connu** d'une étape se journalise et rend ``False``. Une base perdue, un terminal perdu, un bail pris ou un
  autre compte interrompent le passage. Toute autre erreur est une panne imprévue : elle remonte telle quelle.
- **Un doute n'est pas un échec.** Une issue inconnue, un numéro d'ordre introuvable, un mandat illisible ou un quota
  occupé ferment les entrées ; aucun ne dit les sorties « non examinées ».
- **Une issue inconnue qui dure se dit** (``unproven_outcomes``) : elle retient les entrées sans fin, et aucune autre
  alerte ne la nommerait une fois la position disparue.
- **Les contrôles d'entrée** (``xm_checks``) sont les mêmes ici et juste avant l'envoi : un seul objet.
- **Aucun envoi n'est fait ici** (``xm_sending``).
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from traderia.control_service.loop import DueExit, Intake
from traderia.control_service.unproven_outcomes import UnprovenOutcomes
from traderia.control_service.xm_loop import ExitAct, Left, OrdersOnly, XmState
from traderia.mt5.dispatch import TRANSITIONS
from traderia.mt5.missing_numbers import NumberSearch
from traderia.mt5.xm_settling import OutcomesRead
from traderia.observability.logging import get_logger
from traderia.storage.db.command_journal import CommandState

from .xm_checks import EntryChecks
from .xm_exits import XmExits
from .xm_failures import KNOWN, XmFailures

_log = get_logger(__name__)


class StepDoubt(StrEnum):
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"
    NUMBER_MISSING = "NUMBER_MISSING"
    MANDATE_UNREAD = "MANDATE_UNREAD"


class Lease(Protocol):
    @property
    def generation(self) -> int | None: ...

    def acquire(self) -> int: ...

    def heartbeat(self) -> None: ...


class Gateway(Protocol):
    @property
    def exits_open(self) -> bool: ...

    @property
    def entries_open(self) -> bool: ...

    def rebuild(self) -> bool: ...

    def open_entries(self) -> bool: ...


class Numbers(Protocol):
    def run(self) -> NumberSearch: ...


class Outcomes(Protocol):
    def run(self) -> OutcomesRead: ...


class States(Protocol):
    def entries(self, account_ref: str) -> tuple[CommandState, ...]: ...


class Intents(Protocol):
    def take(self) -> Intake: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class XmStepParts:
    """Aucune n'est facultative. Un ``Callable[[], bool]`` rend ``False`` pour un échec connu, déjà journalisé."""

    lease: Lease
    verify_account: Callable[[], object]  # relie s'il le faut, puis vérifie ; un autre compte lève
    gateway: Gateway
    sweep: Callable[[], object]  # déclare expirées les commandes échues
    book: Callable[[], bool]  # ``ExitRecovery.rebuild``
    mandate: Callable[[], bool]  # ``XmLastMandate.read``
    exits: XmExits
    numbers: Numbers
    outcomes: Outcomes
    unproven: UnprovenOutcomes
    numberless: UnprovenOutcomes
    brief: Callable[[], AbstractContextManager[None]]  # ``QuotaPatience.brief``
    register: Callable[[], bool]  # écrit les transactions, puis met le registre à jour
    market: Callable[[], bool]
    integrity: Callable[[], bool]
    checks: EntryChecks
    intents: Intents
    snapshot: Callable[[], bool]
    beat: Callable[[XmState], bool]
    states: States
    failures: XmFailures


class XmAccountSteps:
    """Un compte, un seul fil : celui de sa boucle. ``parts.exits.begin`` ouvre chaque passage, avec le bail."""

    def __init__(self, parts: XmStepParts, *, account_ref: str) -> None:
        self._parts = parts
        self._ref = account_ref
        self._done = parts.failures.done
        self._unknown = True  # rien n'a encore été relu
        self._numberless = True
        self._mandate_read = False

    # --- preuves

    def prove_lease(self) -> bool:
        self._parts.exits.begin()
        self._unknown = True
        return self._done("lease", self._leased)

    def _leased(self) -> bool:
        lease = self._parts.lease
        if lease.generation is None:
            lease.acquire()
        else:
            lease.heartbeat()
        return True

    def prove_account(self) -> bool:
        return self._done("account", lambda: self._did(self._parts.verify_account))

    @staticmethod
    def _did(run: Callable[[], object]) -> bool:
        run()
        return True

    # --- passerelle

    def exits_open(self) -> bool:
        return self._parts.gateway.exits_open

    def entries_open(self) -> bool:
        return self._parts.gateway.entries_open

    def rebuild(self) -> bool:
        return self._done("gateway", self._parts.gateway.rebuild)

    def sweep(self) -> bool:
        return self._done("sweep", lambda: self._did(self._parts.sweep))

    def reload(self) -> bool:
        self._read_mandate()
        return self._done("exit_book", self._parts.book)

    def _read_mandate(self) -> None:
        self._mandate_read = self._done("mandate", self._parts.mandate)

    # --- positions et sorties

    def read_positions(self) -> bool:
        return self._parts.exits.read()

    def find_missing_numbers(self) -> bool:
        return self._done("missing_numbers", self._searched)

    def _searched(self) -> bool:
        self._numberless = True
        found = self._parts.numbers.run()
        self._numberless = bool(found.left)
        if found.left or found.whole:  # une recherche en échec ne finit rien
            self._parts.numberless.read("ENTRY" for _ in found.left)
        return found.whole

    def due_exits(self) -> tuple[DueExit, ...] | OrdersOnly | None:
        due = self._parts.exits.due()
        orders = self._parts.exits.due_orders() if due is None else ()
        return OrdersOnly(orders=orders) if orders else due

    def act_on_exit(self, due: DueExit) -> ExitAct:
        return self._parts.exits.act(due)

    def decide_exits(self) -> bool:
        self._read_mandate()  # à chaque passage : un mandat remplacé ou retiré compte sans redémarrage
        return self._parts.exits.decide()

    def cancel_resting_orders(self) -> bool:
        return self._parts.exits.cancel_resting_orders()

    def settle_doubtful_positions(self) -> bool:
        return self._parts.exits.settle_doubts()

    def settle_unknown(self) -> bool:
        """Les issues, puis les numéros d'ordre qui manquent encore : une entrée du passage a pu perdre le sien."""
        settled = self._done("outcomes", self._settled)
        self.find_missing_numbers()  # son échec est un doute
        return settled

    def _settled(self) -> bool:
        """Les fermetures relues comptent, même si une autre commande a échoué."""
        with self._parts.brief():
            found = self._parts.outcomes.run()
        self._unknown = not found.settled
        self._parts.unproven.read(found.unproven)
        self._parts.exits.outcomes_read(found.unread)
        failure = self._parts.failures.worst(found.failures)
        if failure is not None:
            raise failure
        self._parts.gateway.open_entries()
        return True

    # --- entrées et registre

    def refresh_register(self) -> bool:
        return self._done("register", self._parts.register)

    def read_market(self) -> bool:
        return self._done("market", self._parts.market)

    def check_integrity(self) -> bool:
        return self._done("integrity", self._parts.integrity)

    def entry_doubts(self) -> tuple[str, ...]:
        seen = {
            StepDoubt.OUTCOME_UNKNOWN: self._unknown,
            StepDoubt.NUMBER_MISSING: self._numberless,
            StepDoubt.MANDATE_UNREAD: not self._mandate_read,
        }
        doubts = [doubt.value for doubt, there in seen.items() if there]
        return (*doubts, *self._parts.exits.doubts(), *self._parts.checks(self._ref))

    def take_intent(self) -> Intake:
        try:
            return self._parts.intents.take()
        except KNOWN as error:
            self._parts.failures.raise_if_interrupted(error)
            _log.error("xm_steps.intent_failed", account_ref=self._ref, error_type=type(error).__name__)
            return Intake.FAILED

    # --- traces

    def write_snapshot(self) -> bool:
        return self._done("snapshot", self._parts.snapshot)

    def beat(self, state: XmState) -> bool:
        return self._done("heartbeat", lambda: self._parts.beat(state))

    def left(self) -> Left | None:
        reading = self._parts.exits.reading
        if reading is None or not reading.orders_whole:  # un ordre en attente peut encore s'exécuter
            return None
        try:
            entries = self._parts.states.entries(self._ref)
        except KNOWN as error:  # suite abîmée comprise : rien ne dit ce qui peut encore s'ouvrir
            self._parts.failures.raise_if_interrupted(error)
            _log.error("xm_steps.entries_unread", account_ref=self._ref, error_type=type(error).__name__)
            return None
        return Left(
            positions=tuple(frozenset({one.ticket, one.identifier}) for one in reading.numbers),
            proven_flat=self._parts.exits.proven_flat,
            resting_orders=self._parts.exits.orders_left(),
            unsettled_entries=tuple(one.command_id for one in entries if one.status in TRANSITIONS),
        )

    # --- la base

    def while_base_lost(self, *, account_proven: bool) -> None:
        self._parts.exits.base_lost(account_proven=account_proven)

    def after_whole_pass(self, *, succeeded: bool) -> None:
        self._parts.exits.whole_pass(succeeded=succeeded, settled=not self._unknown and not self._numberless)

    def watch_exits(self, *, decided: bool) -> None:
        """La seule étape de tous les passages : ce qui retient les entrées s'y dit aussi."""
        self._parts.exits.watch(decided=decided, gateway_closed=not self._parts.gateway.exits_open)
        self._parts.unproven.tell()
        self._parts.numberless.tell()


__all__ = ["StepDoubt", "XmAccountSteps", "XmStepParts"]
