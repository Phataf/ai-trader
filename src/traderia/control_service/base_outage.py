"""Longue coupure de la base : compter, alerter, puis poser l'arrêt « tout fermer » (ADR 0058, § 7 et 8).

Rien ne part sans être écrit en base. Pendant une coupure, seuls protègent le stop du courtier, le propriétaire, et le
gardien s'il est qualifié. Après 15 minutes, le service pose l'arrêt d'urgence de **son** compte, et le gardien ferme.

**Ce qui compte.** Deux durées, jugées séparément :

- la **coupure** : la base ne répond pas ; ou elle répond, mais aucune fermeture ne peut être ni décidée, ni essayée
  (``refused``). Ce passage-là compte comme un passage sans base ;
- chaque **fermeture due** que la base a empêchée de partir, coupée ou trop lente pour l'écrire. Elle compte dès son
  premier essai manqué, que la base réponde ailleurs ou non, et jusqu'à ce qu'elle soit écrite ou que sa position soit
  prouvée fermée. Mise de côté entre deux essais, elle compte encore. Un marché fermé ou un doute sur la position ne la
  font pas avancer.

**Comment.** Sur des échecs répétés, à l'horloge sans recul. Entre deux échecs, 120 secondes comptent au plus : un
passage peut durer deux minutes avant d'être dit figé, et une veille du poste n'est pas une coupure. Marché fermé, rien
n'avance et rien ne se pose : rien ne pourrait se fermer.

**Combien.** 15 minutes ; 5 quand ``weekend_ahead`` dit que les fermetures du week-end sont dues.

**Ce qui remet la coupure à zéro** : un passage entier où la base a répondu, reprise finie et sorties examinées. Un
retour plus bref garde la valeur. Une base qui répond au début d'un passage et manque ensuite, à chaque fois, compte
comme une coupure.

**Sans arrêt**, l'alerte seule :

- le compte était vide au dernier passage complet réussi, et aucun envoi n'a commencé depuis ;
- le bail et le compte n'ont pas encore été prouvés depuis le lancement : la durée ne court pas ;
- le gardien n'est pas qualifié : le propriétaire ferme.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

from traderia.control_service.exit_alerts import DueSince, WaitCause
from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.observability.logging import get_logger

_log = get_logger(__name__)

LIMIT: Final = timedelta(minutes=15)
WEEKEND_LIMIT: Final = timedelta(minutes=5)
COUNTED_GAP: Final = timedelta(seconds=120)

_BASE: Final = frozenset({WaitCause.BASE_SLOW, WaitCause.BASE_DOWN})


@dataclass(slots=True)
class _Lasting:
    seconds: float = 0.0
    failed_at: float | None = None  # le dernier échec ; ``None`` : la base a répondu depuis

    def failed(self, now: float, *, counts: bool) -> None:
        if self.failed_at is not None and counts:
            self.seconds += min(now - self.failed_at, COUNTED_GAP.total_seconds())
        self.failed_at = now


class BaseOutage:
    """Un compte, un seul fil : celui de sa boucle. Aucun appel n'a besoin de la base ni du terminal."""

    def __init__(
        self,
        account_ref: str,
        *,
        lock: Callable[[], Collection[str]],
        guardian_qualified: bool,
        market_closed: Callable[[], bool],
        weekend_ahead: Callable[[], bool],
        monotonic: Callable[[], float],
    ) -> None:
        """``lock`` : pose l'arrêt « tout fermer » de ce compte (``KillSwitch.trigger``, qui ne se répète pas) et rend
        ce qui n'est pas en place ; il se refait à chaque passage jusqu'à ne plus rien rendre. ``market_closed`` : vrai
        seulement si c'est sûr, et pour **tous** les symboles des positions ouvertes. ``weekend_ahead`` : le mandat
        interdit le week-end, et ses fermetures sont dues, ou leur heure est inconnue (``weekend_close_reason``)."""
        self._ref = account_ref
        self._lock = lock
        self._qualified = guardian_qualified
        self._market_closed = market_closed
        self._weekend_ahead = weekend_ahead
        self._monotonic = monotonic
        self._cut = _Lasting()
        self._slow: dict[DueSince, _Lasting] = {}
        self._empty = False  # prouvé au dernier passage complet réussi
        self._sent = False  # un envoi a commencé depuis ce passage, ou une lecture l'a contredit
        self._locked = False
        self._alerts = RepeatedAlerts(monotonic)

    @property
    def account_empty(self) -> bool:
        """Vide au dernier passage complet réussi, et rien n'a été envoyé ni vu depuis."""
        return self._empty

    # --- ce que la boucle rapporte

    def sending(self) -> None:
        """Appelée avant chaque envoi, et par toute lecture qui contredit un compte vide : il ne peut plus être cru
        vide."""
        self._empty, self._sent = False, True

    def answered(self) -> None:
        """Un passage s'est fini sans que la base manque : la durée garde sa valeur, sans avancer."""
        self._cut.failed_at = None

    def lost(self, *, account_proven: bool) -> None:
        """Un passage sans base."""
        closed = self._market_closed()
        if account_proven:
            self._failed(closed=closed)
        if self._alerts.due("lasting"):
            _log.critical(
                "base_outage.lasting",
                account_ref=self._ref,
                counted_seconds=int(self._cut.seconds),
                limit_seconds=int(self._limit()),
                account_proven=account_proven,
                account_empty=self._empty,
            )
        if account_proven and not closed:
            self._judge()

    def refused(self) -> None:
        """Un passage où la base répond, bail et compte déjà prouvés depuis le lancement, et où aucune fermeture n'a pu
        être décidée ou essayée. Les fermetures qui attendent ont leur propre alerte : aucune ligne de plus ici."""
        closed = self._market_closed()
        self._failed(closed=closed)
        if not closed:
            self._judge()

    def _failed(self, *, closed: bool) -> None:
        now = self._monotonic()
        for lasting in (self._cut, *self._slow.values()):  # une fermeture trop lente à écrire attend aussi
            lasting.failed(now, counts=not closed)

    def exits_waiting(self, causes: Mapping[DueSince, WaitCause]) -> None:
        """Un passage où la base répond. ``causes`` : ``ExitAlerts.why_waiting``, lues après ``look`` ; une cause
        « base » n'y vaut que pour une fermeture essayée à ce passage."""
        now, closed = self._monotonic(), self._market_closed()
        unwritten = {key: cause for key, cause in causes.items() if cause is not WaitCause.PREVIOUS_UNSETTLED}
        self._slow = {key: lasting for key, lasting in self._slow.items() if key in unwritten}
        for key, cause in unwritten.items():
            if cause in _BASE:
                self._slow.setdefault(key, _Lasting()).failed(now, counts=not closed)
            elif key in self._slow:
                self._slow[key].failed_at = None  # retenue par autre chose : la valeur reste
        if not closed:
            self._judge()

    def whole_pass(self, *, succeeded: bool, empty: bool) -> None:
        """Reprise finie, sorties examinées, base présente jusqu'au bout. ``succeeded`` : aucune étape n'a échoué.
        ``empty`` : ni position, ni ordre en attente, ni issue inconnue, lus à ce passage."""
        if self._alerts.over("lasting"):
            _log.warning("base_outage.ended", account_ref=self._ref, counted_seconds=int(self._cut.seconds))
        self._cut = _Lasting()
        if not self._slow:
            self._locked = False
            self._alerts.over("limit")
        if succeeded:  # un envoi de ce passage a pu suivre la lecture : le suivant la refera
            self._empty, self._sent = empty and not self._sent, False

    # --- la règle

    def _limit(self) -> float:
        return (WEEKEND_LIMIT if self._weekend_ahead() else LIMIT).total_seconds()

    def _judge(self) -> None:
        cut = 0.0 if self._empty else self._cut.seconds
        longest = max((cut, *(lasting.seconds for lasting in self._slow.values())))
        if longest < self._limit() or self._locked:
            return
        if self._alerts.due("limit"):
            _log.critical(
                "base_outage.limit_reached",
                account_ref=self._ref,
                counted_seconds=int(longest),
                closing=self._qualified,  # faux : le propriétaire ferme
            )
        if not self._qualified:
            return
        missing = self._lock()
        self._locked = not missing
        if missing:
            _log.critical("base_outage.stop_not_in_place", account_ref=self._ref, failures=len(missing))


__all__ = ["COUNTED_GAP", "LIMIT", "WEEKEND_LIMIT", "BaseOutage"]
