"""Une sortie que le courtier a refusée parce que le marché est fermé attend l'ouverture, sans rien envoyer.

Sans cela, une fermeture due un week-end partirait environ une fois par minute, pour rien, et chaque demande compterait.

- **Le refus d'abord.** Tant que le courtier n'a pas répondu « marché fermé » à cette sortie, elle part : un horaire
  faux ne retient donc jamais un premier essai.
- **Puis l'horaire**, et seulement s'il est sûr. Un horaire inconnu ou illisible ne retient rien : les essais espacés
  continuent (``next_step``).
- **Dès que le marché n'est plus sûrement fermé**, le refus est oublié et la sortie part au passage même.

Rien ne se garde sur disque : un redémarrage coûte une demande de plus.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from traderia.control_service.loop import DueExit


class OpeningWait:
    def __init__(self, market_closed: Callable[[str], bool]) -> None:
        """``market_closed`` : vrai seulement s'il est **sûr** que ce symbole est fermé maintenant. Ne lève pas."""
        self._market_closed = market_closed
        self._refused: set[DueExit] = set()

    def refused(self, due: DueExit) -> None:
        """Le courtier vient de répondre « marché fermé »."""
        self._refused.add(due)

    def holds(self, due: DueExit, symbol: str | None) -> bool:
        """``symbol`` : ``None`` si la position ou l'ordre n'a pas été relu ; rien n'est alors retenu."""
        if due not in self._refused:
            return False
        if symbol is not None and self._market_closed(symbol):
            return True
        self._refused.discard(due)
        return False

    def keep(self, due: Iterable[DueExit]) -> None:
        """Oublie ce qui n'est plus dû."""
        self._refused.intersection_update(due)


__all__ = ["OpeningWait"]
