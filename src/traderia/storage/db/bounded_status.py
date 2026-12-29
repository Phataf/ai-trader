"""Lecture du statut d'une stratégie, bornée pour l'appelant quoi que fasse la base.

Les réglages d'un moteur ne bornent ni une liaison figée, ni la vérification d'une connexion avant usage. Or les sorties
attendent sur le fil qui juge les entrées. La lecture part donc sur un fil à elle : l'appelant attend une durée fixée,
puis continue. Sans réponse à temps, le statut est illisible, et l'appelant refuse l'entrée.

- **Une seule lecture à la fois.** Tant qu'une lecture ne rend pas la main, toute autre demande est refusée aussitôt,
  pour toutes les stratégies : aucun second fil ne part.
- **Une réponse tardive ne sert à personne.** Chaque demande a sa propre case ; une réponse n'atteint jamais une autre
  demande, quelle que soit l'heure où elle arrive.
- **Une borne par passage**, en plus de celle de chaque lecture : des lectures lentes mais réussies ne retardent pas
  les sorties sans fin. Un appelant qui n'ouvre jamais de passage épuise le sien, puis tout est refusé.
- Le fil ne retient pas la fin du programme.

Un seul fil appelant. Ce module ne journalise rien : ``blocked_for`` dit à l'appelant depuis quand une lecture bloque,
``late_error`` qu'elle a fini par une erreur imprévue. D'une telle erreur, seul le type est gardé : son texte peut
porter ce qui vient d'être lu.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Final

from .strategy_status import StrategyStatusError

THREAD_NAME: Final = "traderia-strategy-status"
_LONGEST_READ: Final = timedelta(seconds=2)
_LONGEST_PASS: Final = timedelta(seconds=5)


class StrategyStatusUnansweredError(StrategyStatusError):
    """Pas de réponse dans le temps donné : statut illisible, sans rien dire de la liaison."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ReadLimits:
    """``per_read`` : attente d'une lecture. ``per_pass`` : attente de toutes les lectures d'un passage."""

    per_read: timedelta
    per_pass: timedelta

    def __post_init__(self) -> None:
        if not timedelta(0) < self.per_read <= _LONGEST_READ:
            raise ValueError(f"per_read : plus de 0 et {_LONGEST_READ.total_seconds():g} s au plus")
        if not self.per_read <= self.per_pass <= _LONGEST_PASS:
            raise ValueError(f"per_pass : au moins per_read et {_LONGEST_PASS.total_seconds():g} s au plus")


class BoundedStrategyReads[T]:
    """``read`` prend l'identifiant et la version d'une stratégie. ``monotonic`` : horloge sans recul, en secondes."""

    def __init__(self, read: Callable[[str, str], T], *, limits: ReadLimits, monotonic: Callable[[], float]) -> None:
        self._read = read
        self._monotonic = monotonic
        self._per_read = limits.per_read.total_seconds()
        self._per_pass = limits.per_pass.total_seconds()
        self._left = self._per_pass
        self._abandoned: _Ask[T] | None = None  # la dernière demande restée sans réponse à temps
        self._late: str | None = None

    def begin_pass(self) -> None:
        """À appeler au début de chaque passage de la boucle."""
        self._left = self._per_pass

    def read(self, strategy_id: str, version: str) -> T:
        """Rend la réponse, ou lève ``StrategyStatusError`` ; une erreur de la lecture garde son type."""
        if self.blocked_for() is not None:
            raise StrategyStatusUnansweredError("une lecture précédente n'a pas rendu la main")
        self._keep_late_error()
        allowed = min(self._per_read, self._left)
        if allowed <= 0:
            raise StrategyStatusUnansweredError("temps de lecture du passage épuisé")
        ask = _Ask(self._read, strategy_id, version, self._monotonic())
        try:
            threading.Thread(target=ask.run, name=THREAD_NAME, daemon=True).start()
        except RuntimeError as error:
            raise StrategyStatusUnansweredError("fil de lecture non démarré") from error
        answered = ask.done.wait(allowed)
        elapsed = self._monotonic() - ask.started
        self._left -= elapsed
        if not answered or elapsed > allowed:
            self._abandoned = ask
            raise StrategyStatusUnansweredError("pas de réponse à temps")
        return ask.answer()

    def blocked_for(self) -> timedelta | None:
        """Depuis quand la dernière lecture n'a pas rendu la main ; ``None`` si elle l'a rendue."""
        if self._abandoned is None or self._abandoned.done.is_set():
            return None
        return timedelta(seconds=self._monotonic() - self._abandoned.started)

    def late_error(self) -> str | None:
        """Type de la dernière erreur imprévue arrivée après la borne, rendu une seule fois. L'appelant l'écrit au
        journal : personne d'autre ne la dira."""
        self._keep_late_error()
        found, self._late = self._late, None
        return found

    def _keep_late_error(self) -> None:
        if self._abandoned is not None and self._abandoned.done.is_set():
            self._late = self._abandoned.died or self._late
            self._abandoned = None


class _Ask[T]:
    """Une demande et sa réponse. Seul son propre fil y écrit, avant ``done``."""

    def __init__(self, read: Callable[[str, str], T], strategy_id: str, version: str, started: float) -> None:
        self.started = started
        self.done = threading.Event()
        self.died: str | None = None  # type d'une erreur imprévue
        self._read = read
        self._about = (strategy_id, version)
        self._found: list[T] = []
        self._error: StrategyStatusError | None = None

    def run(self) -> None:
        try:
            self._found.append(self._read(*self._about))
        except StrategyStatusError as error:
            self._error = error
        except Exception as error:  # dit ensuite, type seul : Python écrirait le texte
            self.died = type(error).__name__
        finally:
            self.done.set()

    def answer(self) -> T:
        if self._error is not None:
            raise self._error
        if not self._found:
            raise StrategyStatusError(f"lecture arrêtée par une erreur imprévue : {self.died}")
        return self._found[0]


__all__ = ["THREAD_NAME", "BoundedStrategyReads", "ReadLimits", "StrategyStatusUnansweredError"]
