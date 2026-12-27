"""Signe de vie du service XM : quel état écrire, et quand se taire (ADR 0058, § 10).

Un fil à part, jamais celui de la boucle : une boucle figée ne peut pas se signaler elle-même. Ce module ne connaît ni
le fichier, ni le gardien, ni la base. Il lit ``XmAccountLoop.view``, décide, et laisse écrire ``GuardianLoop.tick`` du
connecteur, seulement quand un état est dû. Lu dans cet ordre :

| Ce que dit la boucle | État écrit |
| --- | --- |
| finie après un bail pris, un autre compte ou deux fils | rien : le compte n'est peut-être plus à nous |
| finie après un arrêt demandé | « arrêt » |
| bail ou compte jamais prouvés | rien |
| aucun passage fini depuis deux minutes | rien : elle est figée |
| sorties jamais examinées | « démarrage » |
| base coupée | « dégradé », même si le terminal est injoignable aussi |
| sorties pas examinées à ce passage | « en pause » |
| entrées permises | « connecté » |
| tout le reste | « dégradé » |

- **Se taire n'arrête pas l'arrêt d'urgence** : ses verrous s'accordent encore, au même rythme. Seul ce fil les accorde,
  car l'accord prend un verrou : une boucle figée dedans bloquerait le signe de vie.
- **Une panne imprévue ne tue pas ce fil** (``safe_turn``) : elle se dit en critique, avec le type de l'erreur et jamais
  son texte. Les verrous s'accordent encore. Les entrées restent fermées (``failures``) jusqu'à un tour entièrement
  réussi : un signe écrit et les verrous accordés, sans aucun échec. D'ici là, aucun signe ne dit « connecté ».
- **Limite.** ``GuardianLoop`` écrit le signe avant d'accorder les verrous. Si la panne vient pendant cet accord, un
  « connecté » vient donc de partir. Les entrées se ferment aussitôt, et le signe suivant, cinq secondes après, dit
  « dégradé ». S'il ne peut pas s'écrire, le « connecté » reste dans le fichier et vieillit : le gardien compte alors un
  silence.
- **Ce qui se dit au propriétaire** : la boucle figée, la panne imprévue, et trente secondes d'échecs de suite. Un signe
  qui n'est pas récrit vieillit : au-delà de soixante secondes, un mandat peut demander au gardien de tout fermer. Donc
  l'alerte part avant. Chacune se répète toutes les cinq minutes tant qu'elle dure, et sa fin a son nom :
  ``loop_back``, ``whole_again``, ``signs_back``. Un échec isolé s'écrit sans alerte.
- Les deux minutes se comptent sur l'horloge sans recul, depuis la fin du dernier passage, et au plus tôt depuis la
  vérification du compte : une boucle figée dès son premier passage se tait aussi. ``monotonic`` est donc
  la même horloge que celle de la boucle.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from typing import Final, Literal, Protocol

from traderia.control_service.repeated_alerts import REPEAT, RepeatedAlerts
from traderia.control_service.xm_loop import EndKind, LoopView, XmState
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

_log = get_logger(__name__)

type PulseState = Literal["STARTING", "CONNECTED", "DEGRADED", "PAUSED", "STOPPING"]

FROZEN_AFTER: Final = timedelta(minutes=2)
SYNC_PERIOD: Final = timedelta(seconds=5)
FAILING_AFTER: Final = timedelta(seconds=30)  # échecs de suite, du signe ou de l'accord des verrous

_ALIVE: Final = frozenset({"CONNECTED", "DEGRADED"})
"""Les deux états qui remettent à zéro le compteur du gardien."""


class Signs(Protocol):
    """``GuardianLoop`` du connecteur : écrit l'état demandé quand un signe est dû, puis accorde les verrous."""

    def tick(self) -> tuple[str, ...]: ...


class Locks(Protocol):
    """``KillSwitch`` : accorde les verrous de l'arrêt d'urgence sans écrire de signe."""

    def sync(self) -> tuple[str, ...]: ...


class XmPulse:
    def __init__(
        self, *, account_ref: str, view: Callable[[], LoopView], clock: Clock, monotonic: Callable[[], float]
    ) -> None:
        self._ref = account_ref
        self._view = view
        self._clock = clock
        self._monotonic = monotonic
        self._state: PulseState | None = None
        self._asked = False  # un signe a été demandé à ce tour
        self._verified_at: float | None = None  # compte vu vérifié pour la première fois
        self._synced_at: float | None = None
        self._alerts = RepeatedAlerts(monotonic)
        self._failing_since: float | None = None  # premier échec d'une suite sans aucun succès
        self._alive_since: datetime | None = None
        self._failures: tuple[str, ...] = ()
        self._broken: str | None = None  # type de la dernière panne imprévue, jusqu'à un tour entièrement réussi
        self._told: dict[str, float] = {}  # par type, l'instant du dernier rappel critique

    @property
    def alive_since(self) -> datetime | None:
        """Heure UTC du premier « connecté » ou « dégradé » demandé depuis le dernier silence ; ``None`` : aucun.

        Une entrée attend que le gardien ait lu un signe écrit à partir de cette heure. Sinon, son compteur, déjà
        dépassé, lui ferait fermer la position aussitôt ouverte. C'est vrai au démarrage, et après chaque silence."""
        return self._alive_since

    @property
    def failures(self) -> tuple[str, ...]:
        """Ce qui a échoué au dernier signe ou au dernier accord, et la panne imprévue dont aucun tour entier n'est venu
        après. Non vide : le service ferme les entrées."""
        broken = self._broken
        return self._failures if broken is None else (f"signe de vie : panne imprévue ({broken})", *self._failures)

    def connector_state(self, account_ref: str) -> PulseState:
        """L'état à écrire, demandé par ``GuardianLoop`` au moment où il écrit."""
        if account_ref != self._ref or self._state is None:
            raise RuntimeError("aucun signe de vie n'est dû pour ce compte")
        self._asked = True
        now = self._clock.now()
        if self._state in _ALIVE and (self._alive_since is None or now < self._alive_since):
            self._alive_since = now  # une horloge reculée laisserait sinon cette heure dans le futur
        return "DEGRADED" if self._state == "CONNECTED" and self.failures else self._state

    def turn(self, signs: Signs, locks: Locks) -> tuple[str, ...]:
        """Un tour ; rend ce qui y a échoué. Une panne imprévue en sort : le fil passe par ``safe_turn``."""
        self._state = self._judge()
        if self._state not in _ALIVE:
            self._alive_since = None
        if self._state is not None:
            self._asked = False
            failures = signs.tick()
            if self._asked or failures:  # entre deux signes, l'échec du dernier reste connu
                self._note(failures)
            if self._asked and not failures:
                self._whole()
            return failures
        return self._settle(locks)

    def safe_turn(self, signs: Signs, locks: Locks) -> None:
        """À appeler chaque seconde, d'un seul fil. Après une panne imprévue, les verrous s'accordent quand même :
        elle a pu venir avant eux. Un arrêt brutal (``KeyboardInterrupt``) n'est pas retenu."""
        for attempt in (partial(self.turn, signs, locks), partial(self._settle, locks)):
            try:
                attempt()
            except Exception as error:  # ce fil ne meurt pas sans bruit : l'arrêt d'urgence compte sur lui
                self._break(type(error).__name__)
            else:
                return

    def _settle(self, locks: Locks) -> tuple[str, ...]:
        """Accorde les verrous sans écrire de signe, toutes les cinq secondes au plus."""
        now = self._monotonic()
        if self._synced_at is not None and now - self._synced_at < SYNC_PERIOD.total_seconds():
            return ()
        self._synced_at = now
        failures = locks.sync()
        self._note(failures)
        return failures

    def run(self, stop: threading.Event, signs: Signs, locks: Locks, *, period_seconds: float = 1.0) -> None:
        """Jusqu'à l'arrêt, à demander **avant de rendre le bail**. Rien ne s'écrit de plus à la fin : le dernier signe
        d'une boucle figée ne doit pas être rafraîchi par un « arrêt »."""
        while not stop.is_set():
            self.safe_turn(signs, locks)
            stop.wait(period_seconds)

    def _judge(self) -> PulseState | None:
        view = self._view()
        if view.ended is not None:
            return None if view.ended.kind is EndKind.HALTED else "STOPPING"
        if view.state is XmState.STARTING or self._still(view):
            return None
        return _named(view)

    def _still(self, view: LoopView) -> bool:
        now = self._monotonic()
        if self._verified_at is None:
            self._verified_at = now
        last = self._verified_at if view.finished_at is None else max(view.finished_at, self._verified_at)
        still = now - last >= FROZEN_AFTER.total_seconds()
        if still and self._alerts.due("frozen"):
            _log.critical("xm_pulse.loop_frozen", account_ref=self._ref, still_seconds=int(now - last))
        elif not still and self._alerts.over("frozen"):
            _log.warning("xm_pulse.loop_back", account_ref=self._ref)
        return still

    def _break(self, error_type: str) -> None:
        self._alive_since = None  # une entrée attendra que le gardien ait lu un signe écrit après cette panne
        self._broken = error_type
        now, last = self._monotonic(), self._told.get(error_type)
        if last is not None and now - last < REPEAT.total_seconds():
            return
        self._told[error_type] = now
        _log.critical("xm_pulse.broken", account_ref=self._ref, error_type=error_type)

    def _whole(self) -> None:
        if self._broken is not None:
            _log.warning("xm_pulse.whole_again", account_ref=self._ref, error_type=self._broken)
        self._broken = None
        self._told.clear()
        if self._alerts.over("failing"):  # ici seulement : un signe est parti, pas seulement les verrous
            _log.warning("xm_pulse.signs_back", account_ref=self._ref)

    def _note(self, failures: tuple[str, ...]) -> None:
        if failures and failures != self._failures:
            _log.error("xm_pulse.failed", account_ref=self._ref, failures=len(failures))
        self._failures = failures
        if not failures:
            self._failing_since = None
            return
        now = self._monotonic()
        if self._failing_since is None:
            self._failing_since = now
        failing = now - self._failing_since
        if failing >= FAILING_AFTER.total_seconds() and self._alerts.due("failing"):
            _log.critical(
                "xm_pulse.failing", account_ref=self._ref, failures=len(failures), failing_seconds=int(failing)
            )


def _named(view: LoopView) -> PulseState:
    if not view.exits_once_examined:
        return "STARTING"
    if view.state is XmState.BASE_LOST:
        return "DEGRADED"
    if not view.exits_examined:
        return "PAUSED"
    return "CONNECTED" if view.state is XmState.OPEN else "DEGRADED"


__all__ = ["FAILING_AFTER", "FROZEN_AFTER", "SYNC_PERIOD", "Locks", "PulseState", "Signs", "XmPulse"]
