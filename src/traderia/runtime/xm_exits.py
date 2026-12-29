"""Les sorties d'un compte XM : ce que la boucle lui demande de lire, de décider et de faire partir (ADR 0058, § 5 à 8).

Assemblage seulement. Les règles vivent ailleurs : arrêt d'urgence (``emergency_exits``), stop absent (``stop_exits``),
mandat (``mandate_exits``), durée d'une coupure (``base_outage``), retards (``exit_alerts``).

- **Une lecture par passage** (``xm_reading``), la même pour toutes les règles. ``begin`` oublie celle d'avant : après
  une lecture manquée, rien ne se décide.
- **Un compte cru vide ne l'est plus** dès qu'une lecture, au début ou à la fin du passage, montre une position ou une
  liste vide que rien ne prouve (``not_empty``). Une panne qui ne dit rien du compte ne change rien.
- **Chaque règle se juge**, même si une autre échoue ou tombe en panne : un arrêt d'urgence illisible n'empêche pas de
  fermer une position sans stop.
- **Une liste des ordres incomplète ne retient aucune sortie** (§ 5, point 9) : elle ferme les entrées et retient la fin
  d'un arrêt, et seuls les ordres lus peuvent s'annuler. Le passage reste « examiné », mais il ne prouve pas le compte
  vide.
- **Deux sortes d'ennui.** Une sortie que le carnet ne porte pas est un échec : elle peut manquer. Tout le reste est un
  doute, qui ferme les entrées et ne retient aucune sortie.
- **Une sortie qui n'est pas partie** attend (``WAITS``) si la cause est dehors : marché fermé, aucun prix, quota
  occupé, position peut-être autre, réponse relue à ce passage et toujours sans preuve. Elle est ``BLOCKED`` si la panne
  est la nôtre, ou si la réponse précédente n'a pas été relue : le gardien doit alors pouvoir prendre le relais.
- **La réserve des lectures va tour à tour** aux fermetures dues (``exit_turns``), le danger d'abord (``exit_order``) :
  une sortie qui échoue toujours ne prend pas la place des autres. Une sortie qui attend ne relit plus rien ; ce que sa
  lecture apprenait au carnet vient de la lecture de ce passage.
- **Une fermeture qui a échoué garde sa réponse jusqu'au passage suivant** : la relire aussitôt prendrait les lectures
  de la boucle pour la même réponse. Exceptions, ce qu'une étape du même passage peut lever (``_FREED``).
- **Marché fermé** : après un premier refus du courtier, rien ne part tant que l'horaire le dit fermé
  (``opening_wait``).
- **Entre deux essais, la réponse du dernier reste** (``NEXT_TRY``) : sinon la pause effacerait une panne qui dure, et
  la durée du gardien repartirait de zéro à chaque fois. Après un redémarrage, personne ne sait : ``BLOCKED``.
- **Rien ne se garde sur disque ici.** Au redémarrage, le carnet et le courtier disent tout.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from functools import partial
from typing import Final, Protocol
from uuid import UUID

from traderia.control.absence import FlatWatch
from traderia.control.exit_book import ExitBookError, ExitStoreError
from traderia.control.exits import ExitDuty
from traderia.control.position_identity import AmbiguousPositionError, is_same, known_numbers, numbers_of, the_one
from traderia.control_service.base_outage import BaseOutage
from traderia.control_service.emergency_exits import EmergencyExits
from traderia.control_service.exit_alerts import DueSince, ExitAlerts, WaitCause
from traderia.control_service.exit_order import ExitRank, rank
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.loop import DueExit, due_closes
from traderia.control_service.mandate_exits import HeldPosition, MandateExits, Undecided
from traderia.control_service.stop_exits import StopExits
from traderia.control_service.unread_book import AccountSeen
from traderia.control_service.xm_loop import BaseLostError, ExitAct, ServiceHaltError, TerminalLostError
from traderia.core.ports import BrokerOrder, BrokerPosition
from traderia.observability.logging import get_logger

from .exit_sending import positions_to_come
from .exit_turns import ExitTurns
from .opening_wait import OpeningWait
from .xm_failures import KNOWN, XmFailures
from .xm_reading import AccountReading, UnprovenListError

_log = get_logger(__name__)

_NOT_JUDGED: Final = frozenset({Undecided.NO_MANDATE, Undecided.HOLDING_UNKNOWN})
"""Le mandat n'a pas jugé chaque position : une décision mise de côté attend peut-être toujours."""

_BEFORE_ANY_EXIT: Final = frozenset({"lease", "account", "positions"})
"""Étapes sans lesquelles rien ne se décide ni ne s'essaie, sous leur nom dans ``XmFailures``."""

GATEWAY_READ: Final = "gateway_positions"
"""La lecture des positions que la passerelle refait pour se rouvrir, sous son nom dans ``XmFailures.noting``."""

_OUTSIDE: Final = frozenset(
    {WaitCause.MARKET_CLOSED, WaitCause.NO_PRICE, WaitCause.QUOTA_BUSY, WaitCause.POSITION_DOUBT}
)

_FREED: Final = frozenset({WaitCause.POSITION_DOUBT, WaitCause.BASE_SLOW, WaitCause.BASE_DOWN})
"""Ce qui peut cesser au même passage : une position se reconnaît, la base répond de nouveau. La sortie se retente."""


class ExitDoubt(StrEnum):
    """Ce qui ferme les entrées, vu des positions et du carnet. S'y ajoutent les ``Undecided`` du mandat."""

    POSITIONS_UNREAD = "POSITIONS_UNREAD"
    BOOK_UNREAD = "BOOK_UNREAD"
    BOOK_UNWRITTEN = "BOOK_UNWRITTEN"  # la fin d'une sortie n'a pas pu s'écrire
    EXIT_DUE = "EXIT_DUE"
    FOREIGN_POSITION = "FOREIGN_POSITION"
    UNEXPLAINED_POSITION = "UNEXPLAINED_POSITION"
    STOP_NOT_CONFIRMED = "STOP_NOT_CONFIRMED"
    ENTRIES_UNREAD = "ENTRIES_UNREAD"  # rien ne dit quelles positions sont expliquées
    ORDERS_UNREAD = "ORDERS_UNREAD"  # la liste des ordres en attente manque, ou montre un ordre inconnu


class Reading(Protocol):
    def read(self) -> AccountReading: ...


class ExitSending(Protocol):
    def attempt(self, due: DueExit) -> tuple[bool, WaitCause | None]: ...


class OriginProof(Protocol):
    def prove(self) -> bool:
        """``SpacedOrigins`` : ``True`` si une position est maintenant reconnue comme une autre."""
        ...


class OrderCancelling(Protocol):
    """Annuler un ordre d'ouverture en attente : sa décision, puis son envoi, par le même chemin signé qu'une sortie."""

    def decide(self, orders: Sequence[BrokerOrder], *, stopping: bool) -> bool:
        """``orders`` : les ordres en attente lus à ce passage. La liste peut être incomplète : un ordre qui n'y est pas
        n'est pas pour autant parti. ``stopping`` : arrêt demandé ; sinon, seul un arrêt d'urgence « tout fermer » en
        annule. ``False`` : une annulation peut manquer."""
        ...

    def due(self) -> tuple[DueExit, ...]:
        """De mémoire : ne lit ni la base ni le courtier, et ne lève pas. Un ordre disparu y reste tant que son sort
        n'est pas prouvé : il a pu devenir une position."""
        ...

    def act(self, due: DueExit) -> ExitAct: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ExitParts:
    """``held`` : les positions réduites à ce que le mandat demande (``held_positions.HeldPositions.of``).
    ``server_offset`` : l'écart de l'heure du serveur, ``None`` s'il est en doute. ``hedging`` : le compte vérifié tient
    ses positions une à une. ``link_proven`` : la session et la liaison au serveur l'étaient à la dernière réponse.
    Sans elle, une coupure sur un compte vide donne une alerte de trop, jamais un silence. ``turns`` : celui que reçoit
    aussi ``DueReads`` ; sans lui, l'ordre reste celui d'avant. Ces deux pièces seules sont facultatives."""

    recovery: ExitRecovery
    reader: Reading
    sender: ExitSending
    cancels: OrderCancelling
    emergency: EmergencyExits
    stops: StopExits
    mandate: MandateExits
    held: Callable[[Iterable[BrokerPosition]], Iterable[HeldPosition]]
    server_offset: Callable[[], int | None]
    hedging: Callable[[], bool]
    origins: OriginProof
    alerts: ExitAlerts
    opening: OpeningWait
    outage: BaseOutage
    failures: XmFailures
    link_proven: Callable[[], bool] | None = None
    turns: ExitTurns = field(default_factory=ExitTurns)


class XmExits:
    """Un compte, un seul fil : celui de sa boucle."""

    def __init__(self, parts: ExitParts, *, account_ref: str, magic: int) -> None:
        self._parts = parts
        self._ref = account_ref
        self._magic = magic
        self._reading: AccountReading | None = None
        self._undecided: frozenset[Undecided] = frozenset()
        self._unwritten = False  # la fin d'une sortie n'a pas pu s'écrire
        self._unread: frozenset[UUID] | None = None  # réponses pas relues ; ``None`` : aucune ne l'a été à ce passage
        self._base_lost = False
        self._answers: dict[DueExit, ExitAct] = {}  # du dernier essai de chaque sortie encore due
        self._asked: set[DueSince | None] = set()  # fermetures essayées à ce passage
        self._kept: set[DueExit] = set()  # celles dont la réponse vaut jusqu'au passage suivant
        self._proven = False  # bail et compte prouvés depuis le lancement : la boucle ne lit rien avant
        self._stopping = False  # arrêt demandé : il ne se reprend pas
        self._flat = FlatWatch()

    # --- le passage

    def begin(self) -> None:
        """À la première étape de chaque passage."""
        self._reading, self._unread, self._base_lost = None, None, False
        self._asked.clear()
        self._kept.clear()
        self._parts.turns.begin()
        self._parts.failures.begin()

    def read(self) -> bool:
        self._reading, self._proven = None, True
        done = False
        try:
            done = self._parts.failures.done("positions", self._read)
        finally:  # un terminal perdu aussi : relié, il peut rendre une liste vide avant d'avoir tout reçu
            if not done:
                self._flat.forget()
        return done

    def _read(self) -> bool:
        try:
            reading = self._parts.reader.read()
        except (BaseLostError, TerminalLostError, ServiceHaltError):  # ne disent rien du compte
            raise
        except Exception as error:
            if isinstance(error, UnprovenListError) or not isinstance(error, KNOWN):  # imprévue : a pu suivre la liste
                self.not_empty()
            raise
        self._reading = reading
        if reading.positions or reading.orders_seen:
            self._parts.outage.sending()
        self._flat.look(reading.snapshot)
        self._unwritten = not self._noted(reading)
        book = self._parts.recovery.book
        if book is not None:
            waiting = positions_to_come(reading.orders, reading.unknown_orders)
            book.learn(self._ref, reading.numbers, orders=waiting)
        return True

    def _noted(self, reading: AccountReading) -> bool:
        """Le carnet termine les sorties dont l'absence est prouvée. Un échec ne retient pas celles qui restent dues."""
        try:
            return self._parts.recovery.positions_read(self._ref, reading.snapshot)
        except (ExitStoreError, ExitBookError) as error:
            self._parts.failures.raise_if_interrupted(error)
            _log.critical("xm_exits.end_not_written", account_ref=self._ref, error_type=type(error).__name__)
            return False

    def positions(self) -> tuple[BrokerPosition, ...]:
        """Celles de ce passage, pour ``SpacedOrigins``."""
        return () if self._reading is None else self._reading.positions

    # --- décider

    def decide(self) -> bool:
        """``False`` : une sortie peut manquer au carnet."""
        reading = self._reading
        if reading is None:
            return False
        done = True
        broken: Exception | None = None
        for rule in (self._emergency, self._missing_stops, self._mandate, self._orders):
            try:
                done = self._parts.failures.done(rule.__name__, partial(rule, reading)) and done
            except (BaseLostError, TerminalLostError, ServiceHaltError):
                raise
            except Exception as error:  # levée après la dernière règle, jamais perdue
                broken = broken or error
        if broken is not None:
            raise broken
        return done

    def _emergency(self, reading: AccountReading) -> bool:
        return self._parts.emergency.decide(reading.numbers, hedging=self._parts.hedging())

    def _missing_stops(self, reading: AccountReading) -> bool:
        stops = self._parts.stops
        return stops.unjudged(reading.stops) if reading.entries is None else stops.decide(reading.stops)

    def _mandate(self, reading: AccountReading) -> bool:
        held = self._parts.held(reading.positions)
        found = self._parts.mandate.judge(held, server_offset_seconds=self._parts.server_offset())
        self._undecided = found.undecided
        return not found.unwritten

    def _orders(self, reading: AccountReading) -> bool:
        """Liste absente : aucune annulation ne se décide, et ce n'est pas une sortie qui manque. ``xm_reading`` le
        dit."""
        return reading.orders_missing or self._parts.cancels.decide(reading.orders, stopping=self._stopping)

    def cancel_resting_orders(self) -> bool:
        """Arrêt demandé. ``False`` aussi quand la liste n'est pas complète : une annulation peut manquer."""
        self._stopping, reading = True, self._reading
        if reading is None:
            return False
        return self._parts.failures.done("cancellations", partial(self._orders, reading)) and reading.orders_whole

    def settle_doubts(self) -> bool:
        """Cherche si une position inconnue vient d'une autre entrée signée ; les sorties retenues partent alors."""

        def proven() -> bool:
            if self._parts.origins.prove():
                self._parts.recovery.recognise_again(self._ref)
            return True

        return self._reading is None or self._parts.failures.done("doubtful_positions", proven)

    # --- faire partir

    def due(self) -> tuple[DueExit, ...] | None:
        """``None`` : carnet non relu. Ne lit ni la base ni le courtier. Dans l'ordre d'``exit_order`` ; à égalité,
        celle qui n'a pas eu la réserve des lectures depuis le plus longtemps, puis celle qui n'a pas de stop."""
        closes = due_closes(self._parts.recovery, self._ref)
        if closes is None:
            return None
        waiting = self._parts.turns.order(sorted(closes, key=self._protected))
        return tuple(sorted((*waiting, *self.due_orders()), key=self._rank))

    def due_orders(self) -> tuple[DueExit, ...]:
        """Les annulations seules. Elles ne viennent pas du carnet et n'y écrivent rien : non relu, il ne les retient
        pas."""
        return self._parts.cancels.due()

    def _rank(self, due: DueExit) -> ExitRank:
        if due.position_ticket is None:
            return ExitRank.CANCELLATION
        duty = self._duty(due)
        tries = 0 if duty is None else self._parts.turns.tries(duty)
        return rank(tries, no_stop=not self._protected(due))

    def _protected(self, due: DueExit) -> bool:
        """La lecture de ce passage montre son stop. Sans lecture, ou si deux positions répondent à la même sortie, il
        est en doute : elle passe avant toute annulation."""
        held = self._held(due)
        return held is not None and held.stop_loss is not None

    def untried(self) -> int:
        """Combien de positions du programme, lues à ce passage, n'ont encore eu aucune fermeture signée : chacune peut
        en demander une à tout moment. Zéro sans lecture ou sans carnet : les nouveaux essais ne laissent alors rien."""
        book, reading = self._parts.recovery.book, self._reading
        if book is None or reading is None:
            return 0
        tried = frozenset(number for one in book.open_duties(self._ref) if one.commands for number in one.numbers)
        ours = (numbers_of(one) for one in reading.positions if one.magic == self._magic)
        return sum(not is_same(tried, one) for one in ours)

    def _duty(self, due: DueExit) -> ExitDuty | None:
        """La sortie du carnet dont il s'agit ; ``None`` aussi sans carnet relu."""
        book = self._parts.recovery.book
        duties = () if book is None else book.open_duties(self._ref)
        return next((one for one in duties if self._is_of(one, due)), None)

    @staticmethod
    def _is_of(duty: ExitDuty, due: DueExit) -> bool:
        """La sortie du carnet dont il s'agit. Deux positions peuvent avoir porté le même ticket : l'identifiant, s'il a
        été lu, dit laquelle."""
        named = due.position_identifier
        return duty.position_ticket == due.position_ticket and named in {None, duty.position_identifier}

    def act(self, due: DueExit) -> ExitAct:
        self._asked.add(due.alert_key)
        if due in self._kept and due in self._answers:
            return self._answers[due]
        if self._parts.opening.holds(due, self._symbol(due)):
            self._held_back(due, WaitCause.MARKET_CLOSED)
            return ExitAct.WAITS
        last = self._answers.pop(due, ExitAct.BLOCKED)  # une interruption l'oublie
        try:
            if due.position_ticket is None:
                return self._parts.cancels.act(due)
            done, cause = self._parts.sender.attempt(due)
        except TerminalLostError:
            self._held_back(due, WaitCause.BROKER_DOWN)
            raise
        except BaseLostError:
            self._held_back(due, WaitCause.BASE_DOWN)
            raise
        except KNOWN as error:
            self._held_back(due, WaitCause.OTHER)
            self._parts.failures.raise_if_interrupted(error)
            _log.critical(
                "xm_exits.not_sent",
                account_ref=self._ref,
                position_ticket=due.position_ticket,
                order_ticket=due.order_ticket,
                error_type=type(error).__name__,
            )
            return ExitAct.BLOCKED
        if cause is WaitCause.MARKET_CLOSED:
            self._parts.opening.refused(due)
        if done and cause is WaitCause.OTHER:  # la seule autre lecture, « plus due », n'a pas d'alerte
            self._held_back(due, WaitCause.BROKER_REFUSED)
        if cause is WaitCause.PREVIOUS_UNSETTLED:  # ce n'est pas un essai : il attend la réponse du précédent
            self._answers[due] = last
            return ExitAct.WAITS if self._reread(due) else ExitAct.BLOCKED
        answer = last if cause is WaitCause.NEXT_TRY else self._answer(cause, done=done)
        self._answers[due] = answer
        if cause not in _FREED and self._parts.turns.served(due.position_ticket):
            self._kept.add(due)
        return answer

    def _symbol(self, due: DueExit) -> str | None:
        """Celui de la lecture de ce passage ; ``None`` si la cible n'y est pas, ou si deux positions y répondent : rien
        n'est alors retenu."""
        if self._reading is None:
            return None
        if due.position_ticket is None:
            return next((one.symbol for one in self._reading.orders if one.ticket == due.order_ticket), None)
        held = self._held(due)
        return None if held is None else held.symbol

    def _held(self, due: DueExit) -> BrokerPosition | None:
        """La position de cette fermeture, à la lecture de ce passage. Elle se reconnaît comme pour l'envoi, à son
        identifiant : une autre, qui porte aujourd'hui son ancien ticket, n'est pas prise pour elle."""
        if self._reading is None or due.position_ticket is None:
            return None
        known = known_numbers(due.position_ticket, due.position_identifier)
        try:
            return the_one(known, self._reading.positions, due.position_identifier)
        except AmbiguousPositionError:
            return None

    @staticmethod
    def _answer(cause: WaitCause | None, *, done: bool) -> ExitAct:
        """Toute cause qui n'est pas nommée ici est une panne de notre côté."""
        if cause is None or (done and cause is WaitCause.OTHER):  # partie, refusée par le courtier, ou plus due
            return ExitAct.TRIED
        return ExitAct.WAITS if cause in _OUTSIDE else ExitAct.BLOCKED

    def _reread(self, due: DueExit) -> bool:
        """Les fermetures déjà parties pour cette sortie ont été relues à ce passage. Si l'une ne l'a pas été, une
        sortie qui n'en porte aucune attend peut-être celle-là : dans ce doute, non."""
        book = self._parts.recovery.book
        if self._unread is None or book is None:
            return False
        duty = self._duty(due)
        issued = frozenset(one.command_id for one in duty.commands) if duty is not None else frozenset()
        return not self._unread or (bool(issued) and issued.isdisjoint(self._unread))

    def _held_back(self, due: DueExit, cause: WaitCause) -> None:
        key = due.alert_key
        if key is not None:
            self._parts.alerts.held_back(key, cause)

    def sending(self) -> None:
        """Juste avant chaque envoi, entrée ou sortie."""
        self.not_empty()

    def not_empty(self) -> None:
        """Le compte ne peut plus être cru vide : un envoi commence, ou une lecture montre une position, ou une liste
        vide que rien ne prouve. Un ordre en attente seul ne touche que la règle des longues coupures : il n'est pas une
        position, et retient déjà la fin d'un arrêt."""
        self._flat.forget()
        self._parts.outage.sending()

    def outcomes_read(self, unread: frozenset[UUID] = frozenset()) -> None:
        """Les réponses attendues viennent d'être relues chez le courtier, prouvées ou non, sauf ``unread``."""
        self._unread = unread

    # --- dire

    @property
    def reading(self) -> AccountReading | None:
        return self._reading

    @property
    def proven_flat(self) -> bool:
        return self._reading is not None and self._flat.proven

    def orders_left(self) -> tuple[int, ...]:
        """Ceux de la lecture de ce passage, puis ceux dont l'annulation n'est pas finie, disparus compris."""
        seen = () if self._reading is None else tuple(order.ticket for order in self._reading.orders)
        due = (one.order_ticket for one in self._parts.cancels.due() if one.order_ticket is not None)
        return tuple(dict.fromkeys((*seen, *due)))

    def doubts(self) -> tuple[str, ...]:
        """Ce qui ferme les entrées, vu d'ici ; rien ne se lit."""
        due, reading = self.due(), self._reading
        found: dict[ExitDoubt, object] = {
            ExitDoubt.BOOK_UNREAD: due is None,
            ExitDoubt.BOOK_UNWRITTEN: self._unwritten,
            ExitDoubt.EXIT_DUE: due,
            ExitDoubt.POSITIONS_UNREAD: reading is None,
            ExitDoubt.STOP_NOT_CONFIRMED: self._parts.stops.faulty,
        }
        if reading is not None:
            found[ExitDoubt.ENTRIES_UNREAD] = reading.entries is None
            found[ExitDoubt.ORDERS_UNREAD] = not reading.orders_whole
            found[ExitDoubt.FOREIGN_POSITION] = reading.foreign(self._magic)
            found[ExitDoubt.UNEXPLAINED_POSITION] = reading.unexplained(self._magic)
        names = {doubt.value for doubt, seen in found.items() if seen} | {one.value for one in self._undecided}
        return tuple(sorted(names))

    def _seen(self) -> AccountSeen | None:
        """Pour l'alerte : ce que la lecture de ce passage montre, ordres inconnus compris."""
        reading = self._reading
        if reading is None:
            return None
        return AccountSeen(
            positions=frozenset(one.ticket for one in reading.positions),
            orders=frozenset(one.ticket for one in reading.orders).union(reading.unknown_orders),
            orders_whole=reading.orders_whole,
        )

    # --- la base

    def base_lost(self, *, account_proven: bool) -> None:
        """Un passage sans base. N'a besoin ni d'elle, ni du terminal."""
        self._base_lost = True
        self._flat.forget()
        self._parts.outage.lost(account_proven=account_proven)

    def whole_pass(self, *, succeeded: bool, settled: bool) -> None:
        """``settled`` : aucune issue inconnue. Sans la liste complète des ordres, le passage ne compte pas comme
        réussi : il ne prouve pas le compte vide, et n'efface pas une preuve d'avant."""
        reading = self._reading
        whole = reading is not None and reading.orders_whole
        empty = reading is not None and not reading.positions and not self.orders_left() and settled
        self._parts.outage.whole_pass(succeeded=succeeded and whole, empty=empty)

    def watch(self, *, decided: bool, gateway_closed: bool = False) -> None:
        """À la fin de chaque passage, sans base ni terminal. ``gateway_closed`` : aucune sortie ne peut partir."""
        parts, due = self._parts, self.due()
        if due is not None:
            self._answers = {one: answer for one, answer in self._answers.items() if one in due}
            parts.opening.keep(due)
            parts.turns.keep(due)
            parts.alerts.unread_book.read()
        else:
            parts.alerts.unread_book.unread(self._seen(), decided=parts.recovery.decided_unread(self._ref))
        if decided:
            parts.alerts.decided()
            if self._undecided.isdisjoint(_NOT_JUDGED):
                parts.recovery.all_decided(self._ref)
        parts.alerts.say_undecided(quiet=self._cut_with_nothing_to_close(due))
        keys = None if due is None else [key for one in due if (key := one.alert_key) is not None]
        parts.alerts.look(keys, put_off=parts.recovery.put_off(self._ref))
        if self._base_lost:
            return
        if self._none_can_leave(due, gateway_closed=gateway_closed):
            parts.outage.refused()
        else:
            parts.outage.answered()
            parts.outage.exits_waiting(self._causes_of_this_pass(keys or ()))

    def _none_can_leave(self, due: tuple[DueExit, ...] | None, *, gateway_closed: bool) -> bool:
        """La base répond, mais aucune fermeture n'a pu être décidée ou essayée à ce passage. Un terminal perdu ne
        compte pas : la base n'y est pour rien. **La passerelle** ne dit pas pourquoi elle ne se rouvre pas. Elle relit
        les positions après toutes ses écritures, sauf une dernière lecture du journal : si c'est le terminal qui y a
        manqué, la base avait tout accepté, et ce passage ne compte pas non plus."""
        reading, causes = self._reading, self._parts.alerts.why_waiting.values()
        if reading is None:
            return self._proven and self._parts.failures.base_refused(_BEFORE_ANY_EXIT)
        if due is None:  # sans position ni ordre, il n'y a rien à fermer ni à annuler
            return bool(reading.positions or reading.orders) or not reading.orders_whole
        blamed = gateway_closed and not self._parts.failures.broker_failed(GATEWAY_READ)
        return blamed and any(cause is not WaitCause.PREVIOUS_UNSETTLED for cause in causes)

    def _causes_of_this_pass(self, due: Collection[DueSince]) -> dict[DueSince, WaitCause]:
        """La cause gardée est celle du dernier essai. Sans essai à ce passage, elle ne dit plus rien de la base : la
        durée garde sa valeur, sans avancer. Une décision pas encore écrite se réessaie à chaque lecture."""

        def tried(key: DueSince) -> bool:
            return key in self._asked if key in due else self._reading is not None

        found = self._parts.alerts.why_waiting
        return {key: cause if tried(key) else WaitCause.OTHER for key, cause in found.items()}

    def _cut_with_nothing_to_close(self, due: tuple[DueExit, ...] | None) -> bool:
        """La base ou la liaison manque : une autre alerte le dit. Elle suffit si le carnet est relu, sans rien de dû,
        et si le compte est vide. Sinon, une fermeture a pu devenir due pendant la coupure sans entrer au carnet : arrêt
        d'urgence, échéance du mandat, stop absent."""
        linked = self._parts.link_proven
        cut = self._base_lost or (linked is not None and not linked())
        return cut and due == () and self._parts.outage.account_empty


__all__ = ["GATEWAY_READ", "ExitDoubt", "ExitParts", "ExitSending", "OrderCancelling", "XmExits"]
