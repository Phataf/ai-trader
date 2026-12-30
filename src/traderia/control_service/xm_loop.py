"""Boucle d'un compte XM : un passage dans un ordre fixe, sur un seul fil, et sept états (ADR 0058, § 7, 8 et 10).

Elle reçoit ses étapes par un port (``XmSteps``) et ne connaît ni la base, ni le courtier. Ordre d'un passage :

1. bail ; 2. passerelle ; 3. positions ; 4. sorties déjà dues ; 5. sorties nouvelles ; 6. positions en doute ;
7. issues inconnues ; 8. transactions et registre ; 9. prix et heure ; 10. intégrité ; 11. intentions, une à la fois ;
12. photographie du compte ; 13. battement. En dernier, à chaque passage, même sans base ni terminal : la surveillance
des fermetures qui attendent.

- **Les sorties d'abord.** Aucune étape qui ne sert qu'aux entrées ne passe avant elles, et aucune ne les retient : ni
  un prix absent, ni un mandat illisible, ni une panne ailleurs. C'est l'inverse de la boucle simulée, qui retient une
  fermeture sans prix.
- Les sorties dues sont relues après chaque étape qui peut en inscrire ou en libérer une, après l'intégrité et entre
  deux intentions. Une sortie déjà essayée ne l'est pas deux fois dans un passage. Une sortie qui attend est réessayée
  après les doutes, les issues inconnues et l'intégrité seulement : chaque essai relit le courtier.
- **Reprise** : au premier passage, au retour de la base et au retour du terminal. Deux preuves d'abord, le bail et le
  compte ; sans elles, rien ne part. Puis la passerelle reconstruite, le carnet et le mandat relus, les positions, les
  numéros manquants, les sorties, les issues inconnues et le registre. La reprise dure tant qu'une de ces étapes n'a
  pas réussi. Aucune intention n'est prise avant le passage qui suit sa fin.

**Ce qu'une étape peut dire.** ``True`` : fait. ``False`` : échec connu, déjà journalisé ; les entrées sont fermées pour
ce passage. Un doute qui dure n'est pas un échec : il est dans ``entry_doubts``. Trois exceptions ont un sens :

- ``BaseLostError`` : le passage s'arrête là, car rien ne part sans être écrit. La reprise est à refaire ;
- ``TerminalLostError`` : de même, car rien ne peut partir. La base, elle, reçoit encore le battement ;
- ``ServiceHaltError`` : tout s'arrête, sorties comprises, car continuer pourrait fermer deux fois ou toucher un autre
  compte.

**Toute autre exception est une panne imprévue** : les entrées se verrouillent jusqu'au redémarrage, et les sorties
continuent. Un arrêt brutal (``KeyboardInterrupt``) n'est jamais retenu.

**Sorties examinées.** Le gardien ne prend le relais que si elles ne l'ont pas été. Elles le sont quand les positions
ont été relues, les sorties nouvelles décidées, et chaque sortie due essayée ou retenue pour une cause qui n'est pas
une panne de notre côté. Une réconciliation en échec n'y change rien si aucune sortie ne l'attend.

**Carnet des sorties illisible** : les fermetures restent retenues, et les sorties ne sont pas examinées. Une annulation
ne vient pas de ce carnet : elle part quand même (``OrdersOnly``).

**Durées entre deux étapes** : comptées sur l'horloge sans recul. Une horloge remise à l'heure ne suspend ni le
balayage, ni l'intégrité.

**Fin d'un arrêt demandé** : ``xm_loop.ended``, une seule fois. Une boucle qui se tait sans cette ligne, ni
``xm_loop.halted``, est en panne. Elle ne dit pas que le programme du service s'est bien fermé ensuite.

``view`` se lit d'un autre fil, sans attendre : c'est un objet figé, remplacé d'un seul coup. Le signe de vie s'en
sert : une boucle figée ne peut pas se signaler elle-même.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from enum import StrEnum
from functools import partial
from typing import Final, Protocol
from uuid import UUID

from traderia.control_service.loop import DueExit, Intake, LoopBusyError
from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

_log = get_logger(__name__)
_ENTRIES_LOCKED: Final = "xm_loop.entries_locked"
_NONE: Final = timedelta(0)


class BaseLostError(RuntimeError):
    """La liaison à la base est tombée, ou ne s'ouvre pas. Une base trop lente fait échouer l'étape, sans interrompre le
    passage : chaque sortie s'essaie quand même."""


class TerminalLostError(RuntimeError):
    """Le terminal ou sa liaison au serveur ne répond plus."""


class Halt(StrEnum):
    LEASE_TAKEN = "LEASE_TAKEN"  # la base dit qu'un autre programme a pris le bail
    OTHER_ACCOUNT = "OTHER_ACCOUNT"  # le terminal montre un autre compte
    TWO_THREADS = "TWO_THREADS"  # deux fils appellent la passerelle


class ServiceHaltError(RuntimeError):
    def __init__(self, reason: Halt) -> None:
        super().__init__(reason.value)
        self.reason = reason


class LoopEndedError(RuntimeError):
    """La boucle a fini : aucun passage ne repart sans un nouveau service."""


class XmState(StrEnum):
    STARTING = "STARTING"  # bail ou compte pas encore prouvés une première fois
    RESUMING = "RESUMING"
    OPEN = "OPEN"
    EXITS_ONLY = "EXITS_ONLY"
    BASE_LOST = "BASE_LOST"
    ENTRIES_LOCKED = "ENTRIES_LOCKED"
    STOP_REQUESTED = "STOP_REQUESTED"


class XmStep(StrEnum):
    LEASE = "LEASE"
    ACCOUNT = "ACCOUNT"
    GATEWAY = "GATEWAY"
    SWEEP = "SWEEP"
    RELOAD = "RELOAD"
    POSITIONS = "POSITIONS"
    NUMBERS = "NUMBERS"
    EXITS = "EXITS"
    DECISIONS = "DECISIONS"
    CANCELLATIONS = "CANCELLATIONS"
    DOUBTS = "DOUBTS"
    OUTCOMES = "OUTCOMES"
    REGISTER = "REGISTER"
    MARKET = "MARKET"
    INTEGRITY = "INTEGRITY"
    INTENTS = "INTENTS"
    SNAPSHOT = "SNAPSHOT"
    HEARTBEAT = "HEARTBEAT"
    BASE_LOSS = "BASE_LOSS"
    STOPPING = "STOPPING"
    WATCH = "WATCH"
    LOOP = "LOOP"  # hors de toute étape


_OUTAGE_OVER: Final = frozenset(
    {
        XmStep.LEASE,
        XmStep.ACCOUNT,
        XmStep.GATEWAY,
        XmStep.RELOAD,
        XmStep.POSITIONS,
        XmStep.EXITS,
        XmStep.DECISIONS,
    }
)
"""Ce que la reprise doit avoir réussi pour que la durée d'une coupure reparte de zéro : la base relue et les sorties
examinées (décision du propriétaire). Une autre étape en échec n'y change rien : sinon, deux coupures brèves à des
heures d'écart s'additionneraient, et le compte serait fermé à tort."""

_RESUME: Final = _OUTAGE_OVER | {XmStep.NUMBERS, XmStep.OUTCOMES, XmStep.REGISTER}
"""Étapes que la reprise doit réussir. Le prix, l'heure et l'intégrité ferment les entrées par ailleurs : un marché
fermé ne fait pas durer la reprise."""

_ONLY_SHOWN: Final = frozenset({XmStep.SNAPSHOT})
"""La photographie sert à l'écran : en échec, elle ne dit rien du compte. Elle s'écrit après les intentions, donc
``entry_doubts`` la dit au passage suivant."""


class ExitAct(StrEnum):
    TRIED = "TRIED"  # envoyée, ou refusée de façon connue : pas deux fois dans un passage
    WAITS = "WAITS"  # retenue pour une cause nommée : issue relue mais toujours sans preuve, quota, marché fermé
    BLOCKED = "BLOCKED"  # une panne de notre côté : issue pas relue à ce passage, journal, clé ou signature en échec


_FREES: Final = frozenset({XmStep.DOUBTS, XmStep.OUTCOMES, XmStep.INTEGRITY})
"""Après ces étapes, une sortie qui attendait est réessayée : la cause a pu tomber, ou du temps a passé."""


@dataclass(frozen=True, slots=True, kw_only=True)
class OrdersOnly:
    """Carnet des sorties non relu : aucune fermeture n'est connue, et seules ces annulations peuvent partir."""

    orders: tuple[DueExit, ...]


class HoldReason(StrEnum):
    GATEWAY_CLOSED = "GATEWAY_CLOSED"
    POSITIONS_UNREAD = "POSITIONS_UNREAD"
    OWN_FAILURE = "OWN_FAILURE"  # ``ExitAct.BLOCKED`` à la fin du passage


@dataclass(frozen=True, slots=True, kw_only=True)
class Left:
    """Ce qui reste du compte. ``positions`` : pour chacune, tous les numéros sous lesquels elle est connue. Une
    fermeture ou un stop sans issue n'ouvre rien : il ne figure pas ici, et ne retient pas l'arrêt."""

    positions: tuple[frozenset[int], ...]
    proven_flat: bool  # deux lectures complètes sans aucune position, faites après le dernier envoi
    resting_orders: tuple[int, ...]  # ordres d'ouverture en attente chez le courtier
    unsettled_entries: tuple[UUID, ...]
    """Ce qui peut encore ouvrir une position : toute entrée sans état définitif prouvé (prête, « j'envoie », inconnue,
    suite abîmée), et toute commande illisible."""


class EndKind(StrEnum):
    FLAT = "FLAT"
    POSITIONS_LEFT = "POSITIONS_LEFT"  # chacune nommée par la seconde confirmation
    HALTED = "HALTED"


@dataclass(frozen=True, slots=True, kw_only=True)
class Ended:
    kind: EndKind
    halt: Halt | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class LoopView:
    """Ce qu'un autre fil voit de la boucle. ``finished_at`` : fin du dernier passage, sur l'horloge sans recul ;
    ``None`` avant la première. Un passage interrompu par la base ou le terminal est fini : seule une boucle figée
    n'avance plus."""

    state: XmState
    finished_at: float | None = None
    exits_examined: bool = False  # au dernier passage : positions relues, et chaque sortie due essayée ou nommée
    exits_once_examined: bool = False  # au moins une fois depuis le démarrage
    left: Left | None = None  # pendant un arrêt demandé ; ``None`` : illisible, ou pas lu à ce passage
    ended: Ended | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class XmLoopSettings:
    """Donnés par la configuration : aucun n'a de valeur par défaut."""

    sweep_period: timedelta
    set_aside_retry: timedelta
    integrity_period: timedelta
    max_intents_per_pass: int

    def __post_init__(self) -> None:
        if min(self.sweep_period, self.set_aside_retry, self.integrity_period) <= _NONE:
            raise ValueError("durée de la boucle nulle ou négative")
        if self.max_intents_per_pass < 1:
            raise ValueError("au moins une intention par passage")


class XmSteps(Protocol):
    def prove_lease(self) -> bool:
        """Bat et prouve le bail. ``False`` : la base répond, mais la preuve manque (ligne occupée trop longtemps). Les
        entrées sont fermées ; les sorties continuent, car leur départ prouve le bail. Un bail **pris** par un autre
        lève ``ServiceHaltError``."""
        ...

    def prove_account(self) -> bool:
        """Relit le compte du terminal ; un autre compte lève ``ServiceHaltError``."""
        ...

    def exits_open(self) -> bool: ...

    def entries_open(self) -> bool:
        """La passerelle seule n'a plus de doute."""
        ...

    def rebuild(self) -> bool:
        """Reconstruit la passerelle ; les commandes échues sont balayées aussi."""
        ...

    def sweep(self) -> bool: ...

    def reload(self) -> bool:
        """Relit le carnet des sorties et le mandat. Un mandat illisible n'est pas un échec : c'est un doute."""
        ...

    def read_positions(self) -> bool:
        """Lecture attestée ; un autre compte lève ``ServiceHaltError``."""
        ...

    def find_missing_numbers(self) -> bool:
        """Cherche chez le courtier le numéro d'ordre des entrées qui n'en ont pas. Un numéro introuvable est un doute,
        pas un échec : seule une lecture impossible en est un."""
        ...

    def due_exits(self) -> tuple[DueExit, ...] | OrdersOnly | None:
        """``None`` ou ``OrdersOnly`` : fermetures illisibles."""
        ...

    def act_on_exit(self, due: DueExit) -> ExitAct:
        """Une sortie dont la précédente attend sa réponse est ``BLOCKED`` tant que cette réponse n'a pas été relue à ce
        passage, puis ``WAITS`` si la relecture ne prouve rien."""
        ...

    def decide_exits(self) -> bool:
        """Inscrit au carnet les sorties nouvelles : arrêt d'urgence, stop manquant, règles du mandat. ``False`` dans
        deux cas : carnet non écrit, arrêt d'urgence non lu. Une sortie peut alors manquer, et rien n'est examiné.
        Mandat illisible, heure du serveur inconnue ou refusée, prix absent, position étrangère : ``True``, avec un
        doute. Sinon, un simple doute sur l'heure ferait fermer tout le compte par le gardien."""
        ...

    def cancel_resting_orders(self) -> bool:
        """Arrêt demandé : inscrit au carnet l'annulation de chaque ordre d'ouverture en attente."""
        ...

    def settle_doubtful_positions(self) -> bool:
        """Cherche la preuve qui lève un doute sur une position. Un doute qui dure n'est pas un échec."""
        ...

    def settle_unknown(self) -> bool:
        """Réconcilie les issues inconnues. Une issue qui le reste est un doute, pas un échec."""
        ...

    def refresh_register(self) -> bool:
        """Écrit les transactions, puis met le registre à jour."""
        ...

    def read_market(self) -> bool:
        """Prix et heure du serveur. Un marché fermé n'est pas un échec : c'est un doute."""
        ...

    def check_integrity(self) -> bool: ...

    def entry_doubts(self) -> tuple[str, ...]:
        """Tout ce qui ferme les entrées en ce moment, nommé : preuve du bail trop ancienne, sortie due, issue inconnue,
        position non reconnue, gardien, alerte, mandat, prix, heure. La boucle lit elle-même ``entries_open``."""
        ...

    def take_intent(self) -> Intake: ...

    def write_snapshot(self) -> bool: ...

    def beat(self, state: XmState) -> bool: ...

    def left(self) -> Left | None: ...

    def while_base_lost(self, *, account_proven: bool) -> None:
        """Appelée à chaque passage sans base. L'étape alerte, compte la durée et tient sa règle ; elle ne vise que son
        compte. Elle compte **d'abord**, sans la base ni le terminal : les deux peuvent manquer ensemble. Compte jamais
        vérifié depuis le lancement : elle alerte, mais la durée ne court pas ; le programme se verrouillerait pour
        rien."""
        ...

    def after_whole_pass(self, *, succeeded: bool) -> None:
        """Remet la durée de la coupure à zéro. Appelée après un passage entier qui a relu la base et examiné les
        sorties (``_OUTAGE_OVER``), même si une autre étape a échoué. ``succeeded`` : aucune étape n'a échoué, sauf
        peut-être la photographie, et la reprise est finie. Lui seul permet de croire le compte vide ou d'oublier un
        envoi commencé."""
        ...

    def watch_exits(self, *, decided: bool) -> None:
        """Dit les fermetures qui attendent et, au rythme fixé, que la boucle vit (``exit_alerts``). Appelée à la fin de
        chaque passage, sans la base ni le terminal. ``decided`` : les sorties nouvelles ont été décidées à ce passage.
        Un gardien en « alerte seule » se tait : cette ligne est alors la seule alerte."""
        ...


@dataclass(slots=True)
class _Pass:
    resume: bool
    stopping: bool  # arrêt demandé avant le début du passage
    failed: set[XmStep] = field(default_factory=set)
    read: bool = False  # positions relues à ce passage
    decided: bool = False  # sorties nouvelles décidées, pour toutes ces positions
    tried: set[DueExit] = field(default_factory=set)
    waiting: set[DueExit] = field(default_factory=set)  # retenues par l'étape
    blocked: set[DueExit] = field(default_factory=set)  # parmi elles : une panne de notre côté
    held: dict[DueExit, HoldReason] = field(default_factory=dict)  # personne ne les a regardées
    clear: bool = False  # aucun doute sur les entrées, à la fin du passage
    interrupted: bool = False
    base_lost: bool = False

    @property
    def examined(self) -> bool:
        """Faux si une panne a empêché de lire, de décider ou d'envoyer une sortie : le gardien doit alors pouvoir
        prendre le relais. ``blocked`` se retire d'ici seulement si la règle change."""
        blind = bool(self.failed & {XmStep.EXITS, XmStep.DECISIONS, XmStep.LOOP})
        return self.read and not (blind or self.held or self.blocked or self.interrupted)


class XmAccountLoop:
    def __init__(
        self,
        steps: XmSteps,
        *,
        account_ref: str,
        settings: XmLoopSettings,
        clock: Clock,
        monotonic: Callable[[], float],
    ) -> None:
        self._steps = steps
        self._ref = account_ref
        self._settings = settings
        self._clock = clock
        self._monotonic = monotonic
        self._started = False  # bail et compte prouvés une première fois
        self._owed = set(_RESUME)  # ce que la reprise doit encore réussir ; vide : elle est finie
        self._locked = False  # jusqu'au redémarrage
        self._swept_at: float | None = None  # sur l'horloge sans recul, comme les deux suivants
        self._rebuilt_at: float | None = None
        self._checked_at: float | None = None
        self._told_interruptions: set[str] = set()  # une coupure longue ne remplit pas le journal
        self._told_defects: set[tuple[XmStep, str]] = set()
        self._last_defect = (XmStep.LOOP, "")
        self._reminders = RepeatedAlerts(monotonic)
        self._busy = threading.Lock()
        self._stop = threading.Event()
        self._allowed: frozenset[int] = frozenset()
        self._view = LoopView(state=XmState.STARTING)

    # --- d'un autre fil

    @property
    def view(self) -> LoopView:
        return self._view

    def request_stop(self) -> None:
        """Plus aucune entrée, dès la prochaine intention. Une demande répétée ne change rien."""
        self._stop.set()

    def allow_left_open(self, tickets: frozenset[int]) -> None:
        """Seconde confirmation : les positions que l'arrêt peut laisser ouvertes, nommées une à une."""
        self._allowed = tickets

    # --- un passage

    def run_once(self) -> LoopView:
        if self._view.ended is not None:
            raise LoopEndedError("boucle finie")
        if not self._busy.acquire(blocking=False):
            raise LoopBusyError("un passage est déjà en cours pour ce compte")
        try:
            return self._one_pass(_Pass(resume=bool(self._owed), stopping=self._stop.is_set()))
        finally:
            self._busy.release()

    def _one_pass(self, current: _Pass) -> LoopView:
        left: Left | None = None
        ended: Ended | None = None
        try:
            try:
                self._run(current)
            except TerminalLostError as error:
                self._interrupted(current, "xm_loop.terminal_lost", error)
            except (BaseLostError, ServiceHaltError):
                raise
            except Exception as error:  # panne de la boucle elle-même
                self._defect(current, XmStep.LOOP, error)
            self._step(current, XmStep.HEARTBEAT, partial(self._steps.beat, self._state(current)))
            if current.stopping and not current.interrupted:
                left, ended = self._towards_the_end(current)
            if current.examined and not self._owed & _OUTAGE_OVER:
                failed = current.failed - _ONLY_SHOWN
                done = partial(self._steps.after_whole_pass, succeeded=not (failed or self._owed))
                self._told(current, XmStep.BASE_LOSS, done)
        except TerminalLostError as error:  # après les étapes : battement, constat d'arrêt ou fin de passage
            left = ended = None
            self._interrupted(current, "xm_loop.terminal_lost", error)
        except BaseLostError as error:
            current.base_lost, left = True, None
            self._interrupted(current, "xm_loop.base_lost", error)
            ended = self._while_base_lost(current)
        except ServiceHaltError as error:
            ended = self._halted(current, error)
        self._watch(current)
        self._remind_locked()
        view = LoopView(
            state=self._state(current),
            finished_at=self._monotonic(),
            exits_examined=current.examined,
            exits_once_examined=self._view.exits_once_examined or current.examined,
            left=left,
            ended=ended,
        )
        if not current.interrupted:
            self._told_interruptions.clear()
        self._show(view)
        return view

    def _run(self, current: _Pass) -> None:
        steps = self._steps
        proven = self._step(current, XmStep.LEASE, steps.prove_lease)
        if current.resume and not (proven and self._step(current, XmStep.ACCOUNT, steps.prove_account)):
            return  # sans ces deux preuves, rien ne part
        if not self._started:
            self._started = True
            self._show(replace(self._view, state=self._state(current)))  # vu avant la fin d'un premier passage lent
        self._gateway(current)
        if XmStep.RELOAD in self._owed:
            self._step(current, XmStep.RELOAD, steps.reload)
        current.read = self._step(current, XmStep.POSITIONS, steps.read_positions)
        if XmStep.NUMBERS in self._owed and current.read:
            self._step(current, XmStep.NUMBERS, steps.find_missing_numbers)
        self._exits(current)
        if steps.exits_open():
            self._freeing(current, XmStep.DOUBTS, steps.settle_doubtful_positions)
            self._freeing(current, XmStep.OUTCOMES, steps.settle_unknown)
        if current.examined:
            self._owed.discard(XmStep.EXITS)
        if self._set_aside(current):
            self._rebuild(current)
        self._step(current, XmStep.REGISTER, steps.refresh_register)
        self._step(current, XmStep.MARKET, steps.read_market)
        if self._due(self._checked_at, self._settings.integrity_period):
            self._checked_at = self._monotonic()
            self._freeing(current, XmStep.INTEGRITY, steps.check_integrity)
        self._intents(current)
        self._step(current, XmStep.SNAPSHOT, steps.write_snapshot)
        stuck = current.held | dict.fromkeys(current.blocked, HoldReason.OWN_FAILURE)
        if stuck:
            self._tell_held(stuck)
        current.clear = self._entry_allowed(current)

    # --- passerelle

    def _gateway(self, current: _Pass) -> None:
        """Fermée, elle se reconstruit à chaque passage : une sortie peut l'attendre."""
        if XmStep.GATEWAY in self._owed or not self._steps.exits_open():
            self._rebuild(current)
        elif self._due(self._swept_at, self._settings.sweep_period):
            self._swept_at = self._monotonic()
            if not self._step(current, XmStep.SWEEP, self._steps.sweep):
                self._rebuild(current)  # le journal n'est plus sûr

    def _rebuild(self, current: _Pass) -> None:
        self._rebuilt_at = self._swept_at = self._monotonic()
        self._step(current, XmStep.GATEWAY, self._steps.rebuild)

    def _set_aside(self, current: _Pass) -> bool:
        """Une commande mise de côté retient les entrées : on la réessaie, après les sorties et sans hâte."""
        waits = self._steps.exits_open() and self._entries_open(current) is False
        return waits and self._due(self._rebuilt_at, self._settings.set_aside_retry)

    def _entries_open(self, current: _Pass) -> bool | None:
        """``None`` : panne de cette lecture, qui ne sert qu'aux entrées."""
        return self._told(current, XmStep.INTENTS, self._steps.entries_open)

    # --- sorties

    def _exits(self, current: _Pass) -> None:
        self._leave(current)
        if current.read:
            self._freeing(current, XmStep.DECISIONS, self._steps.decide_exits)
            current.decided = XmStep.DECISIONS not in current.failed
        if self._stop.is_set():
            self._freeing(current, XmStep.CANCELLATIONS, self._steps.cancel_resting_orders)

    def _freeing(self, current: _Pass, step: XmStep, run: Callable[[], bool]) -> None:
        """Une étape qui peut inscrire ou libérer une sortie, puis les sorties."""
        self._step(current, step, run)
        self._leave(current, again=step in _FREES)

    def _leave(self, current: _Pass, *, again: bool = False) -> None:
        found = self._told(current, XmStep.EXITS, self._steps.due_exits)
        if not isinstance(found, tuple):  # carnet non relu : une fermeture peut manquer
            current.failed.add(XmStep.EXITS)
        if found is None:
            return
        due = found.orders if isinstance(found, OrdersOnly) else found
        current.waiting.intersection_update(due)
        current.blocked.intersection_update(due)
        current.held.clear()
        for item in due:
            if item in current.tried or (item in current.waiting and not again):
                continue
            current.waiting.discard(item)
            current.blocked.discard(item)
            why = self._hold(current, item)
            if why is not None:
                current.held[item] = why
                continue
            act = self._told(current, XmStep.EXITS, partial(self._steps.act_on_exit, item))
            if act is ExitAct.BLOCKED:
                current.blocked.add(item)
            (current.waiting if act in (ExitAct.WAITS, ExitAct.BLOCKED) else current.tried).add(item)

    def _hold(self, current: _Pass, due: DueExit) -> HoldReason | None:
        if not self._steps.exits_open():  # une sortie précédente a pu fermer la passerelle
            return HoldReason.GATEWAY_CLOSED
        if due.position_ticket is not None and not current.read:
            return HoldReason.POSITIONS_UNREAD
        return None

    # --- entrées

    def _intents(self, current: _Pass) -> None:
        if current.resume:
            return
        for _ in range(self._settings.max_intents_per_pass):
            if not self._entry_allowed(current):
                return
            intake = self._told(current, XmStep.INTENTS, self._steps.take_intent)
            if intake is Intake.FAILED:
                current.failed.add(XmStep.INTENTS)
            if intake is not Intake.TAKEN:
                return
            self._leave(current)

    def _entry_allowed(self, current: _Pass) -> bool:
        """Relu avant chaque intention : une étape, une sortie ou une demande d'arrêt a pu tout changer."""
        if self._stop.is_set() or self._locked or self._owed or current.failed or current.waiting:
            return False
        if not (current.examined and self._entries_open(current)):
            return False
        return self._told(current, XmStep.INTENTS, self._steps.entry_doubts) == ()

    # --- arrêt demandé

    def _towards_the_end(self, current: _Pass) -> tuple[Left | None, Ended | None]:
        """Seulement sur un passage commencé après la demande : ses positions sont lues après la dernière intention."""
        left = self._told(current, XmStep.STOPPING, self._steps.left)
        if left is None or not current.read or left.resting_orders or left.unsettled_entries:
            return left, None
        if not left.positions:
            return left, Ended(kind=EndKind.FLAT) if left.proven_flat else None
        named = all(numbers & self._allowed for numbers in left.positions)
        return left, Ended(kind=EndKind.POSITIONS_LEFT) if named else None

    # --- interruptions

    def _interrupted(self, current: _Pass, event: str, error: Exception) -> None:
        current.interrupted = True
        current.clear = False
        self._owed = set(_RESUME)
        self._tell_interruption(event, error)

    def _tell_interruption(self, event: str, error: Exception) -> None:
        if event not in self._told_interruptions:
            self._told_interruptions.add(event)
            _log.error(event, account_ref=self._ref, error=type(error).__name__)

    def _halted(self, current: _Pass, error: ServiceHaltError) -> Ended:
        current.interrupted = True
        _log.critical("xm_loop.halted", account_ref=self._ref, reason=error.reason.value)
        return Ended(kind=EndKind.HALTED, halt=error.reason)

    def _while_base_lost(self, current: _Pass) -> Ended | None:
        try:
            self._steps.while_base_lost(account_proven=self._started)
        except ServiceHaltError as error:
            return self._halted(current, error)
        except TerminalLostError as error:
            self._tell_interruption("xm_loop.terminal_lost", error)
        except BaseLostError:
            return None  # déjà dite ; le passage suivant recommence
        except Exception as error:  # rien d'autre ne part pendant la coupure ; le passage suivant recommence
            self._defect(current, XmStep.BASE_LOSS, error)
        return None

    def _watch(self, current: _Pass) -> None:
        """Rien ne l'empêche, et rien de ce qu'elle lève n'arrête la boucle."""
        try:
            self._steps.watch_exits(decided=current.decided)
        except Exception as error:
            self._defect(current, XmStep.WATCH, error)

    # --- outils

    def _state(self, current: _Pass) -> XmState:
        if not self._started:
            return XmState.STARTING
        if current.base_lost:
            return XmState.BASE_LOST
        if self._stop.is_set():
            return XmState.STOP_REQUESTED
        if self._locked:
            return XmState.ENTRIES_LOCKED
        if self._owed:
            return XmState.RESUMING
        return XmState.OPEN if current.clear else XmState.EXITS_ONLY

    def _step(self, current: _Pass, step: XmStep, run: Callable[[], bool]) -> bool:
        if self._told(current, step, run):
            self._owed.discard(step)
            return True
        current.failed.add(step)
        _log.warning("xm_loop.step_failed", account_ref=self._ref, step=step.value)
        return False

    def _told[T](self, current: _Pass, step: XmStep, run: Callable[[], T]) -> T | None:
        """Le résultat de l'étape ; ``None`` après une panne imprévue, qui verrouille les entrées sans rien arrêter."""
        try:
            return run()
        except (BaseLostError, TerminalLostError, ServiceHaltError):
            raise
        except Exception as error:
            self._defect(current, step, error)
            return None

    def _defect(self, current: _Pass, step: XmStep, error: Exception) -> None:
        self._locked = True
        current.failed.add(step)
        known = self._last_defect = (step, type(error).__name__)
        if known in self._told_defects:
            _log.warning(_ENTRIES_LOCKED, account_ref=self._ref, step=step.value, error=type(error).__name__)
            return
        self._told_defects.add(known)
        self._reminders.over(_ENTRIES_LOCKED)  # le rappel compte à partir d'ici
        self._remind_locked()

    def _remind_locked(self) -> None:
        """Seul un redémarrage rouvre les entrées : dite une seule fois, la ligne se perdrait."""
        if self._locked and self._reminders.due(_ENTRIES_LOCKED):
            step, error = self._last_defect
            _log.critical(_ENTRIES_LOCKED, account_ref=self._ref, step=step.value, error=error)

    def _due(self, last: float | None, period: timedelta) -> bool:
        return last is None or self._monotonic() - last >= period.total_seconds()

    def _show(self, view: LoopView) -> None:
        if view.state is not self._view.state:
            _log.info("xm_loop.state", account_ref=self._ref, before=self._view.state.value, after=view.state.value)
        self._view = view
        if view.ended is not None and view.ended.kind is not EndKind.HALTED:  # ``xm_loop.halted`` l'a déjà dit
            _log.info("xm_loop.ended", account_ref=self._ref, kind=view.ended.kind.value)

    def _tell_held(self, held: dict[DueExit, HoldReason]) -> None:
        now = self._clock.now()
        _log.error(
            "xm_loop.exits_held",
            account_ref=self._ref,
            position_tickets=sorted({due.position_ticket for due in held if due.position_ticket is not None}),
            order_tickets=sorted({due.order_ticket for due in held if due.order_ticket is not None}),
            why=sorted({reason.value for reason in held.values()}),
            longest_wait_seconds=int(max(now - due.due_since for due in held).total_seconds()),
        )


__all__ = [
    "BaseLostError",
    "EndKind",
    "Ended",
    "ExitAct",
    "Halt",
    "HoldReason",
    "Left",
    "LoopEndedError",
    "LoopView",
    "OrdersOnly",
    "ServiceHaltError",
    "TerminalLostError",
    "XmAccountLoop",
    "XmLoopSettings",
    "XmState",
    "XmStep",
    "XmSteps",
]
