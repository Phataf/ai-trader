"""Alerte des fermetures dues qui attendent (demande du propriétaire, avant le premier ordre en démo XM).

Ce module mesure et écrit ; la notification au propriétaire lit ces lignes ailleurs. Quatre événements, une ligne de
journal chacun, avec le compte, le ticket d'origine de la sortie et l'instant où elle est devenue due :

- ``exit_alert.overdue`` : la fermeture est due depuis 60 secondes. Répété toutes les 5 minutes tant qu'elle l'est, avec
  la cause du moment ;
- ``exit_alert.sent`` : une fermeture due depuis 60 secondes ou plus vient de partir. **L'alerte reste ouverte** :
  partie n'est pas exécutée ;
- ``exit_alert.cleared`` : la sortie n'est plus due. Le carnet ne la termine que sur la preuve que la position a
  disparu (``ExitBook.done``) ;
- ``exit_alert.watching`` : toutes les 60 secondes, même quand rien n'attend. Son silence est une alerte, car il dit que
  la boucle ne tourne plus. ``exits_decided`` faux en est une autre : depuis 60 secondes, aucune décision de sortie
  n'est allée au bout (positions illisibles, décision en échec). Une fermeture peut être due sans que personne le sache.

Le service XM le dit aussi par une ligne à part, critique (``say_undecided``) : ``xm_exits.not_decided``, répétée toutes
les 5 minutes, puis ``xm_exits.decided_again``.

**Le temps se compte depuis le moment où la fermeture est devenue due**, lu au carnet, jamais depuis le dernier essai :
un redémarrage ne le remet pas à zéro, et chaque fermeture en retard se redit au premier passage. L'horloge monotone
compte aussi, au cas où l'heure du poste reculerait.

**Base coupée au moment de la décision** : la fermeture n'est pas encore au carnet, seulement parmi les événements que
la base n'a pas confirmés (``unconfirmed``). Elle compte quand même, sous la même clé qu'après sa confirmation. Tant
qu'il reste un tel événement, la cause est la base. Si le programme s'arrête avant que la base revienne, cette décision
est perdue : la suivante repart de zéro.

**Décision mise de côté** (``put_off``) : la base refuse encore une écriture plus ancienne du compte, donc celle-ci
n'est ni au carnet, ni parmi ``unconfirmed``. Elle se nomme comme les autres, avec l'heure de son premier refus, et la
garde une fois écrite. Elle attend la base, et la règle des longues coupures la compte, tant qu'une écriture du compte
reste refusée. Quand plus aucune règle ne la demande, elle finit par ``NOT_DECIDED_AGAIN`` : rien n'est prouvé fermé. Si
la base a tout accepté depuis et qu'une règle ne peut plus juger, elle attend encore, et la cause n'est plus la base.

**Carnet illisible** (``look(None)``) : les fermetures déjà connues restent en retard et se répètent ; ``watching`` dit
``book_read`` faux. « Illisible » ne vaut jamais « rien n'attend ». Après un redémarrage sur une base coupée, le carnet
n'a pas encore été relu : aucune ligne d'ici ne nomme une position. ``unread_book`` le fait, après 60 secondes.

Aucune décision ne dépend de ce module : il ne retient ni ne presse aucune sortie.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Final

from traderia.control.exit_book import ExitEvent, ExitOpened
from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.control_service.unread_book import UnreadBook
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

_log = get_logger(__name__)

OVERDUE_AFTER_SECONDS: Final = 60.0
REPEAT_SECONDS: Final = 300.0
WATCHING_SECONDS: Final = 60.0
DECIDED_WITHIN_SECONDS: Final = 60.0
POSITION_GONE: Final = "POSITION_GONE"
NOT_DECIDED_AGAIN: Final = "NOT_DECIDED_AGAIN"
_NOT_DECIDED: Final = "xm_exits.not_decided"


class WaitCause(StrEnum):
    BASE_SLOW = "BASE_SLOW"
    BASE_DOWN = "BASE_DOWN"
    BROKER_DOWN = "BROKER_DOWN"  # lecture du courtier ou prix en échec
    BROKER_REFUSED = "BROKER_REFUSED"  # le courtier a répondu non, pour une autre raison que le marché fermé
    MARKET_CLOSED = "MARKET_CLOSED"
    NO_PRICE = "NO_PRICE"  # aucun prix du symbole, ou heure refusée et prix immobile : l'ordre ne peut pas s'écrire
    QUOTA_BUSY = "QUOTA_BUSY"  # la lecture qu'il faut attend une place
    PREVIOUS_UNSETTLED = "PREVIOUS_UNSETTLED"  # une fermeture est déjà partie : son issue reste à établir
    NEXT_TRY = "NEXT_TRY"  # la dernière n'est pas partie : la suivante attend son heure, de 1 à 60 secondes
    POSITION_DOUBT = "POSITION_DOUBT"  # la position lue est peut-être une autre
    OTHER = "OTHER"


type DueSince = tuple[int, datetime]
"""Ticket d'origine de la sortie, et instant où elle est devenue due : la clé d'une alerte."""


@dataclass(slots=True)
class _Waiting:
    since: datetime
    seen_at: float
    told_at: float | None = None


class ExitAlerts:
    """Les fermetures dues d'un compte. Un seul fil : celui de sa boucle."""

    def __init__(
        self,
        account_ref: str,
        *,
        unconfirmed: Callable[[], Sequence[ExitEvent]],
        clock: Clock,
        monotonic: Callable[[], float],
    ) -> None:
        """``unconfirmed`` : ``ExitRecovery.unconfirmed`` de ce compte."""
        self._ref = account_ref
        self._unconfirmed = unconfirmed
        self._clock = clock
        self._monotonic = monotonic
        self._waiting: dict[DueSince, _Waiting] = {}
        self._put_off: frozenset[DueSince] = frozenset()  # parmi ``_waiting`` : ni au carnet, ni en attente d'écriture
        self._causes: dict[DueSince, WaitCause] = {}
        self._watched_at: float | None = None
        self._decided_at: float | None = None
        self._started_at = monotonic()
        self._undecided = RepeatedAlerts(monotonic)
        self.unread_book = UnreadBook(account_ref, monotonic)

    @property
    def why_waiting(self) -> Mapping[DueSince, WaitCause]:
        """Pourquoi chaque fermeture due au dernier ``look`` attend, d'après son dernier essai. ``BASE_DOWN`` : son
        inscription au carnet n'est pas écrite. ``PREVIOUS_UNSETTLED`` : une fermeture est déjà partie. Une décision
        mise de côté n'attend la base que tant qu'une écriture du compte n'est pas confirmée : ensuite, c'est une règle
        qui ne peut pas la redemander."""
        behind = self._put_off if self._unconfirmed() else frozenset()
        unwritten = self._unwritten() | behind
        return {
            key: WaitCause.BASE_DOWN if key in unwritten else self._causes.get(key, WaitCause.OTHER)
            for key in self._waiting
        }

    def held_back(self, due: DueSince, cause: WaitCause) -> None:
        """Cet essai n'a rien envoyé, ou rien ne prouve que la fermeture est partie ; voici pourquoi. Entre deux essais,
        la cause du dernier reste : la pause ne l'a pas réglée."""
        known = self._causes.get(due)
        if cause is WaitCause.NEXT_TRY and known not in (None, WaitCause.PREVIOUS_UNSETTLED):
            return
        self._causes[due] = cause

    def left(self, due: DueSince) -> None:
        """Une fermeture vient de partir ; la position reste à relire."""
        self._causes[due] = WaitCause.PREVIOUS_UNSETTLED
        if self._waited(due) >= OVERDUE_AFTER_SECONDS:
            _log.warning("exit_alert.sent", **self._line(due))

    def decided(self) -> None:
        """Une décision de sortie est allée au bout, pour toutes les positions lues."""
        self._decided_at = self._monotonic()

    def say_undecided(self, *, quiet: bool) -> None:
        """À chaque passage du service XM : plus aucune sortie ne se décide depuis 60 secondes. Compté depuis la
        dernière décision, ou depuis le démarrage s'il n'y en a encore eu aucune. ``quiet`` : une coupure, qui a sa
        propre alerte, et aucune fermeture ne peut attendre ; le compteur continue."""
        since = self._started_at if self._decided_at is None else self._decided_at
        waited = self._monotonic() - since
        if waited < DECIDED_WITHIN_SECONDS:
            if self._undecided.over(_NOT_DECIDED):
                _log.info("xm_exits.decided_again", account_ref=self._ref)
        elif not quiet and self._undecided.due(_NOT_DECIDED):
            _log.critical(_NOT_DECIDED, account_ref=self._ref, waited_seconds=int(waited))

    def look(self, due: Iterable[DueSince] | None, *, put_off: Iterable[DueSince] = ()) -> None:
        """À chaque passage, après les sorties. ``None`` : carnet illisible. ``put_off`` : ``ExitRecovery.put_off``.
        Un ticket déjà connu autrement ne se nomme pas deux fois."""
        now = self._monotonic()
        known = self._unwritten().union(due or ())
        known |= self._set_aside(known, put_off)
        if due is not None:
            self._forget(known)
        for key in known:
            self._waiting.setdefault(key, _Waiting(since=key[1], seen_at=now))
        overdue = [key for key in sorted(self._waiting) if self._waited(key) >= OVERDUE_AFTER_SECONDS]
        for key in overdue:
            waiting = self._waiting[key]
            if waiting.told_at is None or now - waiting.told_at >= REPEAT_SECONDS:
                waiting.told_at = now
                _log.critical("exit_alert.overdue", **self._line(key))
        if self._watched_at is None or now - self._watched_at >= WATCHING_SECONDS:
            self._watched_at = now
            _log.info(
                "exit_alert.watching",
                account_ref=self._ref,
                overdue_count=len(overdue),
                book_read=due is not None,
                exits_decided=self._decided_at is not None and now - self._decided_at < DECIDED_WITHIN_SECONDS,
            )

    def _unwritten(self) -> frozenset[DueSince]:
        return frozenset((e.position_ticket, e.at) for e in self._unconfirmed() if isinstance(e, ExitOpened))

    def _set_aside(self, known: frozenset[DueSince], put_off: Iterable[DueSince]) -> frozenset[DueSince]:
        """Les décisions mises de côté à ce passage. Celle qui vient de s'écrire garde son attente et son heure : la
        même alerte continue."""
        written = {key[0]: key for key in known}
        kept = frozenset(key for key in put_off if key[0] not in written)
        for key in sorted(self._put_off - kept):
            if key[0] not in written and self._waited(key) >= OVERDUE_AFTER_SECONDS:
                _log.warning("exit_alert.cleared", **self._line(key), outcome=NOT_DECIDED_AGAIN)
            waiting = self._waiting.pop(key)
            if key[0] in written:
                self._waiting.setdefault(written[key[0]], waiting)
        self._put_off = kept
        return kept

    def _forget(self, due: frozenset[DueSince]) -> None:
        """Ne garde que ce qui est encore dû."""
        for key in sorted(self._waiting.keys() - due):
            if self._waited(key) >= OVERDUE_AFTER_SECONDS:
                _log.warning("exit_alert.cleared", **self._line(key), outcome=POSITION_GONE)
            del self._waiting[key]
        self._causes = {key: cause for key, cause in self._causes.items() if key in due}

    def _known(self, due: DueSince) -> _Waiting:
        """Son attente. Écrite à ce passage après avoir été mise de côté, elle est encore sous son ancienne heure."""
        aside = next((key for key in self._put_off if key[0] == due[0]), due)
        fresh = _Waiting(since=due[1], seen_at=self._monotonic())
        return self._waiting.get(due) or self._waiting.get(aside, fresh)

    def _waited(self, due: DueSince) -> float:
        waiting = self._known(due)
        return max((self._clock.now() - waiting.since).total_seconds(), self._monotonic() - waiting.seen_at)

    def _line(self, due: DueSince) -> dict[str, str | int]:
        ticket, since = due[0], self._known(due).since
        cause = WaitCause.BASE_DOWN if self._unconfirmed() else self._causes.get(due, WaitCause.OTHER)
        return {
            "account_ref": self._ref,
            "position_ticket": ticket,
            "due_since": since.isoformat(),
            "waited_seconds": int(self._waited(due)),
            "cause": cause.value,
        }


__all__ = ["DueSince", "ExitAlerts", "WaitCause"]
