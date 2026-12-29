"""Combien de temps une intention XM attend ses faits, en tête de file (ADR 0058, § 8).

Une intention réclamée a toujours une issue écrite. Tant que ses faits se lisent, elle reste donc dans la file. Cette
attente a une fin : après ``longest``, ou quand il lui reste moins de ``left`` de validité. Elle est alors jugée sans
aucun fait, donc refusée, et le journal dit combien de temps elle a attendu, et pourquoi.

- **Depuis le premier regard de ce programme**, entrées ouvertes, à l'horloge sans recul. Pas depuis sa création : une
  intention publiée pendant que les entrées étaient fermées serait refusée sans un seul essai. Après un redémarrage, le
  compte repart, et ``left`` suffit.
- **Un passage sans regard le fait repartir** : entrées fermées, fermeture due, liaison perdue. Ce temps-là ne dit rien
  de ses lectures. ``left`` borne alors l'attente.
- **Pourquoi** : le quota était occupé (``QUOTA_BUSY``), ou les lectures ne finissaient pas (``READING``). Une lecture
  ratée n'est pas une attente : les faits sont prêts, il en manque un, et le juge le dit.
- **Plusieurs de suite** (``in_a_row``) : le quota ne suffit plus, ou les symboles sont trop nombreux. Ce n'est pas une
  alerte critique : aucune position n'est en danger.

**Limite : des intentions publiées ensemble.** Chacune demande sa propre passe, car la précédente change l'exposition.
Selon le nombre de symboles, une à quatre se jugent par minute (calcul, pas mesure). Les autres finissent ici, refusées,
et l'ordre de la file choisit lesquelles. Aucune n'est jugée sur les faits d'une autre.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from enum import StrEnum
from typing import Final

from traderia.core.contracts import TradeIntent
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


class Prepared(StrEnum):
    """Réclamer maintenant l'intention ? Oui pour ``READY`` et ``TOO_MANY_SYMBOLS``. Sinon elle reste dans la file."""

    READY = "READY"  # les faits sont lus ; si une lecture a échoué, il en manque, et le juge le dira
    READING = "READING"  # un symbole est à relire : jamais lu, trop vieux, ou une passe trop lente
    QUOTA_BUSY = "QUOTA_BUSY"
    TOO_MANY_SYMBOLS = "TOO_MANY_SYMBOLS"  # attendre ne servirait à rien


WAITS: Final = frozenset({Prepared.READING, Prepared.QUOTA_BUSY})


class EntryWait:
    """Une seule intention à la fois, celle de tête. Un seul fil. ``monotonic`` : une horloge sans recul."""

    def __init__(
        self,
        *,
        account_ref: str,
        longest: timedelta,
        left: timedelta,
        clock: Clock,
        monotonic: Callable[[], float],
    ) -> None:
        if min(longest, left) <= timedelta(0):
            raise ValueError("l'attente et la validité restante doivent être positives")
        self._ref = account_ref
        self._longest, self._left = longest.total_seconds(), left
        self._clock, self._monotonic = clock, monotonic
        self._head: int | None = None
        self._since = 0.0
        self._looked = self._resumes = False
        self._busy = 0  # regards où le quota était occupé
        self._told = False
        self._in_a_row = 0

    def new_pass(self) -> None:
        """À chaque passage, avant le regard, même si les entrées sont fermées."""
        self._resumes, self._looked = not self._looked, False

    def look(self, message_id: int) -> None:
        """À chaque regard, avant toute lecture."""
        self._looked = True
        if message_id != self._head:
            self._head, self._busy, self._told = message_id, 0, False
        elif not self._resumes:
            return
        self._since, self._resumes = self._monotonic(), False

    def over(self, wanted: TradeIntent, answer: Prepared) -> bool:
        """Ses faits ne sont pas prêts (``answer``) : faut-il cesser d'attendre ?"""
        self._busy += answer is Prepared.QUOTA_BUSY
        waited = self._monotonic() - self._since
        if waited < self._longest and wanted.expires_at - self._clock.now() >= self._left:
            return False
        if not self._told:  # une réclamation en échec ramène la même intention : elle ne se compte qu'une fois
            self._told = True
            self._in_a_row += 1
            _log.warning(
                "xm_entry_wait.over",
                account_ref=self._ref,
                intent_id=str(wanted.intent_id),
                waited_seconds=round(waited, 1),
                reason=answer.value,
                quota_busy=self._busy,
                in_a_row=self._in_a_row,
            )
        return True

    def ready(self) -> None:
        """Des faits ont été prêts à temps."""
        self._in_a_row = 0


__all__ = ["WAITS", "EntryWait", "Prepared"]
