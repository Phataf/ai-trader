"""Boucle d'un compte **simulé** : un passage dans un ordre fixe, sur un seul fil.

**Jamais sur XM.** Elle retient une fermeture quand le prix manque, parce qu'un courtier factice l'exécuterait à un
prix inventé. Chez un vrai courtier, le serveur a son propre prix et la règle est l'inverse : une sortie part toujours
(``exit_recovery``). ``SimulatedAccountLoop`` refuse donc toute base d'un autre type que ``SIMULATION``. Un service XM
aura sa propre boucle, sans cette règle.

Elle reçoit ses étapes par un port (``LoopSteps``), que la racine de composition remplit (ADR 0044). Ordre :

1. cotations ; 2. reconstruction de la passerelle si elle est fermée et que son délai est passé ; 3. balayage des
commandes échues ; 4. positions ; 5. sorties dues, puis celles que le mandat vient d'exiger ; 6. issues inconnues ;
7. intégrité ; 8. registre ; 9. intentions ; 10. photographie du compte ; 11. battement.

- **Les sorties d'abord** : rien de ce qui ne sert qu'aux entrées ne passe avant elles.
- **Une sortie déjà due n'attend jamais le mandat** : les sorties du carnet partent d'abord, puis l'étape lit le mandat
  et inscrit celles qu'il exige, qui partent au même passage. Un mandat illisible ou lent ne retient que ces dernières.
- **Balayage en échec** : le journal n'est plus sûr, donc reconstruction au même passage, avant toute sortie.
- **Entrées encore fermées après les sorties** (issue inconnue, commande mise de côté) : reconstruction de nouveau, à
  son propre délai. Elle vient après les sorties, car une reconstruction en échec ferme la passerelle.
- **Prix** : la source dit s'il est à jour, si le marché est fermé ou si elle a échoué. Un prix dit à jour mais plus
  vieux que l'âge réglé, ou daté du futur, est un échec pour tout le passage. L'âge se relit au moment de chaque
  fermeture et avant chaque intention, car les étapes précédentes ont pu durer. Sans prix à jour, une fermeture due ne
  part pas et reste due. Une annulation part, car elle ne lit aucun prix.
- **Échec connu** : l'étape rend ``False`` après son propre journal ; le passage continue et se dit dégradé. L'étape des
  intentions a trois issues (``Intake``) : une file injoignable ne se confond jamais avec une file vide.
- **Défaut** : l'étape lève. Le compte s'arrête visiblement, sans battement, et l'alerte nomme les tickets dus et les
  commandes sans issue, jamais un montant. Un défaut pendant l'étape des sorties est mis de côté : les autres sorties
  partent, le mandat est lu, celles qu'il exige sont inscrites et partent aussi, puis l'arrêt a lieu sur le **premier**
  défaut. Un arrêt brutal (``KeyboardInterrupt``) n'est jamais retenu.

**Santé.** Un passage est sain si aucune étape n'a échoué, si aucune sortie n'est retenue, si **plus rien n'est dû** une
fois l'étape des sorties finie, et si les entrées sont ouvertes. Le carnet est relu pour le savoir : une fermeture qui
attend son prochain essai, dont l'issue est inconnue, ou qui revient refusée ou annulée reste due, et le compte rendu la
nomme (``still_due``), à part des étapes en échec. Elle ne ferme pas les entrées par cette voie : la règle « sortie
due » (``EXIT_DUE``) les refuse déjà. Un carnet illisible n'est jamais « rien de dû » : l'étape échoue. Une fermeture
exécutée reste due jusqu'à la preuve de l'absence de la position (``control.absence``) : les passages entre les deux
sont dégradés, et c'est la vérité. Un marché fermé n'est pas un échec.

**Limites.** Après l'arrêt sur un défaut, plus aucune sortie ne part : seuls les stops du courtier protègent encore les
positions. Une étape lente, comme l'intégrité, retarde une sortie décidée pendant qu'elle tourne jusqu'au passage
suivant ; sa durée est au compte rendu. Entre deux intentions d'un même passage, aucune sortie n'est relue.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import StrEnum
from functools import partial
from typing import Final, Protocol
from uuid import UUID

from traderia.control_service.exit_alerts import DueSince, ExitAlerts, WaitCause
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.core.ports import Clock
from traderia.core.provenance import EnvironmentKind
from traderia.observability.logging import get_logger

_log = get_logger(__name__)
_NONE: Final = timedelta(0)


class LoopStoppedError(RuntimeError):
    """Le compte s'est arrêté sur un défaut : aucun passage ne repart sans une nouvelle composition."""


class LoopBusyError(RuntimeError):
    """Un passage est en cours : un second ne commence jamais dedans."""


class LoopEnvironmentError(RuntimeError):
    """Boucle demandée ailleurs que sur une base de type ``SIMULATION``."""


class Quotes(StrEnum):
    CURRENT = "CURRENT"
    CLOSED = "CLOSED"  # marché fermé, dit par la source
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True, kw_only=True)
class QuoteReading:
    state: Quotes
    last_quote_at: datetime | None  # instant de la dernière cotation poussée


class Step(StrEnum):
    QUOTES = "QUOTES"
    SWEEP = "SWEEP"
    REBUILD = "REBUILD"
    POSITIONS = "POSITIONS"
    EXITS = "EXITS"
    DECISIONS = "DECISIONS"  # sorties exigées par le mandat
    SETTLEMENT = "SETTLEMENT"
    INTEGRITY = "INTEGRITY"
    REGISTER = "REGISTER"
    INTENTS = "INTENTS"
    SNAPSHOT = "SNAPSHOT"
    HEARTBEAT = "HEARTBEAT"


class Intake(StrEnum):
    """Issue de l'étape « intention ». Une file injoignable n'est pas une file vide."""

    TAKEN = "TAKEN"  # une intention réclamée et traitée jusqu'au bout, refus compris
    EMPTY = "EMPTY"  # rien à réclamer
    FAILED = "FAILED"  # échec connu, déjà journalisé


class PassHealth(StrEnum):
    HEALTHY = "HEALTHY"
    DEGRADED = "DEGRADED"
    STOPPED = "STOPPED"


class HoldReason(StrEnum):
    GATEWAY_CLOSED = "GATEWAY_CLOSED"
    NO_CURRENT_PRICE = "NO_CURRENT_PRICE"
    POSITIONS_UNREAD = "POSITIONS_UNREAD"


_CAUSES: Final = {
    HoldReason.GATEWAY_CLOSED: WaitCause.BASE_DOWN,  # journal des commandes à relire
    HoldReason.NO_CURRENT_PRICE: WaitCause.BROKER_DOWN,
    HoldReason.POSITIONS_UNREAD: WaitCause.BROKER_DOWN,
}


@dataclass(frozen=True, slots=True, kw_only=True)
class DueExit:
    """Une sortie due : fermer ou réduire une position, ou annuler un ordre en attente."""

    position_ticket: int | None
    order_ticket: int | None
    due_since: datetime  # instant où elle est devenue due, tel que son journal le porte
    position_identifier: int | None = None  # deux positions peuvent avoir porté le même ticket ; ``None`` : jamais lu

    def __post_init__(self) -> None:
        if (self.position_ticket is None) == (self.order_ticket is None):
            raise ValueError("une sortie due a une seule cible : une position ou un ordre")

    @property
    def alert_key(self) -> DueSince | None:
        """``None`` : annulation d'un ordre, qui ne protège aucune position ouverte."""
        return None if self.position_ticket is None else (self.position_ticket, self.due_since)


@dataclass(frozen=True, slots=True, kw_only=True)
class WaitingExit:
    due: DueExit
    why: HoldReason
    waited: timedelta


@dataclass(frozen=True, slots=True, kw_only=True)
class PassReport:
    health: PassHealth
    failed: tuple[Step, ...]
    held_exits: tuple[WaitingExit, ...]
    still_due: tuple[DueExit, ...]  # dues après l'étape des sorties, hors celles retenues
    intents: int
    integrity_seconds: float | None  # ``None`` : pas de vérification à ce passage


@dataclass(frozen=True, slots=True, kw_only=True)
class LoopSettings:
    """Donnés par la configuration : aucun n'a de valeur par défaut."""

    quote_max_age: timedelta
    rebuild_retry: timedelta
    set_aside_retry: timedelta
    sweep_period: timedelta
    integrity_period: timedelta
    max_intents_per_pass: int

    def __post_init__(self) -> None:
        spans = (self.quote_max_age, self.rebuild_retry, self.sweep_period, self.integrity_period)
        if min(spans) <= _NONE or self.max_intents_per_pass < 1:
            raise ValueError("réglage de la boucle nul ou négatif")
        if self.set_aside_retry < self.rebuild_retry:
            raise ValueError("réglage de la boucle : une commande mise de côté ne se réessaie pas plus tôt")


class LoopSteps(Protocol):
    """Un booléen dit si l'étape a tout fait ; ``False`` est un échec connu, déjà journalisé. Lever est un défaut.
    ``take_intent`` a trois issues (``Intake``) : une file vide n'est pas un échec."""

    def push_quotes(self) -> QuoteReading: ...

    def rebuild(self) -> bool:
        """Reconstruit la passerelle, balayage et carnet des sorties compris."""
        ...

    def sweep(self) -> bool: ...

    def read_positions(self) -> bool: ...

    def due_exits(self) -> tuple[DueExit, ...] | None:
        """``None`` : illisibles."""
        ...

    def decide_exits(self) -> bool:
        """Inscrit au carnet les sorties que le mandat exige sur les positions lues à ce passage."""
        ...

    def act_on_exit(self, due: DueExit) -> bool:
        """Avis, signature et envoi d'une sortie ; ``True`` aussi quand l'avis est d'attendre."""
        ...

    def settle_unknown(self) -> bool:
        """Réconcilie les issues inconnues, puis rouvre les entrées si rien ne reste sans issue."""
        ...

    def exits_open(self) -> bool: ...

    def entries_open(self) -> bool:
        """Passerelle **et** carnet des sorties ouverts aux entrées."""
        ...

    def check_integrity(self) -> bool: ...

    def refresh_register(self) -> bool: ...

    def take_intent(self) -> Intake:
        """Réclame et traite une intention, accusé de réception compris."""
        ...

    def write_snapshot(self) -> bool: ...

    def beat(self, *, healthy: bool) -> bool: ...

    def unsettled_commands(self) -> tuple[UUID, ...] | None: ...


@dataclass(slots=True)
class _Pass:
    failed: list[Step] = field(default_factory=list)
    held: list[WaitingExit] = field(default_factory=list)
    still_due: list[DueExit] = field(default_factory=list)
    defects: list[Exception] = field(default_factory=list)  # étape des sorties : levés une fois l'étape finie
    intents: int = 0
    integrity_seconds: float | None = None

    def report(self, health: PassHealth) -> PassReport:
        return PassReport(
            health=health,
            failed=tuple(self.failed),
            held_exits=tuple(self.held),
            still_due=tuple(self.still_due),
            intents=self.intents,
            integrity_seconds=self.integrity_seconds,
        )


class SimulatedAccountLoop:
    def __init__(
        self,
        steps: LoopSteps,
        *,
        environment: EnvironmentKind,
        account_ref: str,
        settings: LoopSettings,
        clock: Clock,
        monotonic: Callable[[], float],
        alerts: ExitAlerts | None = None,
    ) -> None:
        """``alerts`` : mesure et dit les fermetures qui attendent ; aucune décision n'en dépend."""
        if environment is not EnvironmentKind.SIMULATION:
            raise LoopEnvironmentError("boucle simulée : base de type SIMULATION exigée")
        self._steps = steps
        self._ref = account_ref
        self._settings = settings
        self._clock = clock
        self._monotonic = monotonic
        self._alerts = alerts
        self._rebuilt_at: datetime | None = None  # dernier essai, réussi ou non
        self._swept_at: datetime | None = None
        self._checked_at: datetime | None = None
        self._running = self._stopped = self._stop_requested = False

    def request_stop(self) -> None:
        """Le passage en cours, ou le suivant, finit sans réclamer d'intention. Aucune position n'est fermée."""
        self._stop_requested = True

    def run_once(self) -> PassReport:
        if self._running:
            raise LoopBusyError("un passage est déjà en cours pour ce compte")
        if self._stopped:
            raise LoopStoppedError("compte arrêté sur un défaut")
        self._running, current = True, _Pass()
        try:
            return current.report(self._run(current))
        except Exception as error:  # défaut : jamais une boucle qui continue en silence
            self._stopped = True
            self._tell_stopped(error)
            return current.report(PassHealth.STOPPED)
        finally:
            self._running = False

    # --- un passage

    def _run(self, current: _Pass) -> PassHealth:
        steps, settings = self._steps, self._settings
        quotes = self._quotes(current)
        if not steps.exits_open():
            if self._due(self._rebuilt_at, settings.rebuild_retry):
                self._rebuild(current)
        elif self._due(self._swept_at, settings.sweep_period) and not self._step(current, Step.SWEEP, self._sweep):
            self._rebuild(current)
        positions = self._step(current, Step.POSITIONS, steps.read_positions)
        self._exits(current, quotes, positions=positions)
        if steps.exits_open():
            self._step(current, Step.SETTLEMENT, steps.settle_unknown)
            if not steps.entries_open() and self._due(self._rebuilt_at, settings.set_aside_retry):
                self._rebuild(current)
        if self._due(self._checked_at, settings.integrity_period):
            self._integrity(current)
        self._step(current, Step.REGISTER, steps.refresh_register)
        if quotes.state is Quotes.CURRENT and positions and not {Step.EXITS, Step.DECISIONS} & set(current.failed):
            self._intents(current, quotes)
        self._step(current, Step.SNAPSHOT, steps.write_snapshot)
        healthy = not (current.failed or current.held or current.still_due) and steps.entries_open()
        beaten = self._step(current, Step.HEARTBEAT, lambda: steps.beat(healthy=healthy))
        return PassHealth.HEALTHY if healthy and beaten else PassHealth.DEGRADED

    def _quotes(self, current: _Pass) -> QuoteReading:
        reading = self._steps.push_quotes()
        if reading.state is Quotes.CURRENT and not self._priced(reading):
            reading = replace(reading, state=Quotes.FAILED)  # pour tout le passage, même si l'horloge la rattrape
        self._step(current, Step.QUOTES, lambda: reading.state is not Quotes.FAILED)
        return reading

    def _priced(self, reading: QuoteReading) -> bool:
        """Un prix à jour **maintenant** : à relire au moment de s'en servir."""
        at = reading.last_quote_at
        return (
            reading.state is Quotes.CURRENT
            and at is not None
            and _NONE <= self._clock.now() - at <= self._settings.quote_max_age
        )

    def _rebuild(self, current: _Pass) -> None:
        self._rebuilt_at = self._swept_at = self._clock.now()  # elle balaie aussi
        self._step(current, Step.REBUILD, self._steps.rebuild)

    def _sweep(self) -> bool:
        self._swept_at = self._clock.now()
        return self._steps.sweep()

    def _integrity(self, current: _Pass) -> None:
        self._checked_at, begun = self._clock.now(), self._monotonic()
        self._step(current, Step.INTEGRITY, self._steps.check_integrity)
        current.integrity_seconds = self._monotonic() - begun

    def _exits(self, current: _Pass, quotes: QuoteReading, *, positions: bool) -> None:
        first = self._steps.due_exits()
        done = first is not None and self._leave(current, first, quotes, positions=positions)
        if positions:
            decided = self._apart(current, partial(self._step, current, Step.DECISIONS, self._steps.decide_exits))
            if decided and self._alerts is not None:
                self._alerts.decided()
            done = self._apart(current, partial(self._new_exits, current, first or (), quotes)) and done
        self._watch()  # même si le compte s'arrête ensuite sur un défaut
        if current.defects:
            raise current.defects[0]
        self._tell_held(current.held)
        read = self._read_still_due(current)
        self._step(current, Step.EXITS, lambda: done and read)

    def _new_exits(self, current: _Pass, known: tuple[DueExit, ...], quotes: QuoteReading) -> bool:
        due = self._steps.due_exits()
        new = tuple(item for item in due or () if item not in known)
        return self._leave(current, new, quotes, positions=True) and due is not None

    def _leave(self, current: _Pass, due: tuple[DueExit, ...], quotes: QuoteReading, *, positions: bool) -> bool:
        done = True
        for item in due:
            why = self._hold(item, quotes, positions=positions)
            if why is not None:
                current.held.append(WaitingExit(due=item, why=why, waited=self._clock.now() - item.due_since))
                self._held_back(item, why, quotes)
                continue
            done = self._apart(current, partial(self._steps.act_on_exit, item)) and done
        return done

    def _held_back(self, due: DueExit, why: HoldReason, quotes: QuoteReading) -> None:
        key = due.alert_key
        if self._alerts is None or key is None:
            return
        closed = why is HoldReason.NO_CURRENT_PRICE and quotes.state is Quotes.CLOSED
        self._alerts.held_back(key, WaitCause.MARKET_CLOSED if closed else _CAUSES[why])

    def _watch(self) -> None:
        if self._alerts is None:
            return
        due = self._left(self._steps.due_exits)
        self._alerts.look(None if due is None else [item.alert_key for item in due if item.alert_key is not None])

    def _apart(self, current: _Pass, run: Callable[[], bool]) -> bool:
        """Met un défaut de côté : le reste de l'étape des sorties a lieu, puis le compte s'arrête sur le premier."""
        try:
            return run()
        except Exception as error:  # levé à la fin de ``_exits``, jamais perdu
            current.defects.append(error)
            _log.error("loop.exit_defect", account_ref=self._ref, error=type(error).__name__)
            return False

    def _read_still_due(self, current: _Pass) -> bool:
        """Ce qui reste dû une fois les sorties passées ; ``False`` si le carnet est illisible."""
        due = self._steps.due_exits()
        if due is None:
            return False
        held = {waiting.due for waiting in current.held}
        current.still_due = [item for item in due if item not in held]
        if current.still_due:
            positions, orders = _tickets(tuple(current.still_due))
            _log.warning(
                "loop.exits_still_due", account_ref=self._ref, position_tickets=positions, order_tickets=orders
            )
        return True

    def _hold(self, due: DueExit, quotes: QuoteReading, *, positions: bool) -> HoldReason | None:
        if not self._steps.exits_open():  # une sortie précédente a pu fermer la passerelle
            return HoldReason.GATEWAY_CLOSED
        if due.position_ticket is None:
            return None
        if not self._priced(quotes):
            return HoldReason.NO_CURRENT_PRICE
        return None if positions else HoldReason.POSITIONS_UNREAD

    def _intents(self, current: _Pass, quotes: QuoteReading) -> None:
        while (
            not self._stop_requested
            and current.intents < self._settings.max_intents_per_pass
            and self._steps.entries_open()
        ):
            if not self._step(current, Step.QUOTES, lambda: self._priced(quotes)) or not self._take(current):
                return
            current.intents += 1

    def _take(self, current: _Pass) -> bool:
        intake = self._steps.take_intent()
        self._step(current, Step.INTENTS, lambda: intake is not Intake.FAILED)
        return intake is Intake.TAKEN

    # --- outils

    def _due(self, last: datetime | None, period: timedelta) -> bool:
        return last is None or self._clock.now() - last >= period

    def _step(self, current: _Pass, step: Step, run: Callable[[], bool]) -> bool:
        if run():
            return True
        current.failed.append(step)
        _log.warning("loop.step_failed", account_ref=self._ref, step=step.value)
        return False

    def _tell_held(self, held: list[WaitingExit]) -> None:
        if not held:
            return
        positions, orders = _tickets(tuple(waiting.due for waiting in held))
        _log.error(
            "loop.exits_held",
            account_ref=self._ref,
            position_tickets=positions,
            order_tickets=orders,
            why=sorted({waiting.why.value for waiting in held}),
            longest_wait_seconds=int(max(waiting.waited for waiting in held).total_seconds()),
        )

    def _tell_stopped(self, error: Exception) -> None:
        due, unsettled = self._left(self._steps.due_exits), self._left(self._steps.unsettled_commands)
        positions, orders = (None, None) if due is None else _tickets(due)
        _log.critical(
            "loop.account_stopped",
            account_ref=self._ref,
            error=type(error).__name__,
            position_tickets=positions,
            order_tickets=orders,
            unsettled_commands=None if unsettled is None else [str(command_id) for command_id in unsettled],
        )

    def _left[T](self, read: Callable[[], T | None]) -> T | None:
        """Ce qui reste à l'arrêt ; ``None`` si le défaut empêche aussi de le lire."""
        try:
            return read()
        except Exception as error:
            _log.warning("loop.left_unreadable", account_ref=self._ref, error=type(error).__name__)
            return None


def due_closes(recovery: ExitRecovery, account_ref: str) -> tuple[DueExit, ...] | None:
    """Fermetures dues du compte, telles que le carnet les porte ; ``None`` tant que le journal n'est pas relu. Une
    annulation d'ordre n'a pas de place au carnet : elle ne vient pas d'ici."""
    book = recovery.book
    if book is None:
        return None
    dated = (
        (duty, book.due_since(account_ref, duty.position_ticket, identifier=duty.position_identifier))
        for duty in book.open_duties(account_ref)
    )
    return tuple(
        DueExit(
            position_ticket=duty.position_ticket,
            position_identifier=duty.position_identifier,
            order_ticket=None,
            due_since=since,
        )
        for duty, since in dated
        if since is not None
    )


def _tickets(due: tuple[DueExit, ...]) -> tuple[list[int], list[int]]:
    return (
        [item.position_ticket for item in due if item.position_ticket is not None],
        [item.order_ticket for item in due if item.order_ticket is not None],
    )


__all__ = [
    "DueExit",
    "HoldReason",
    "Intake",
    "LoopBusyError",
    "LoopEnvironmentError",
    "LoopSettings",
    "LoopSteps",
    "LoopStoppedError",
    "PassHealth",
    "PassReport",
    "QuoteReading",
    "Quotes",
    "SimulatedAccountLoop",
    "Step",
    "WaitingExit",
    "due_closes",
]
