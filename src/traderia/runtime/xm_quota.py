"""La place d'un envoi dans le quota, sans jamais endormir la boucle d'un compte XM.

Un envoi attend sa place pendant sa préparation, dans le seul fil de la boucle : jusqu'à une minute. Pendant ce temps,
ni le bail, ni les lectures, ni les autres sorties n'avancent, et la commande signée peut échoir. Deux gestes
l'évitent, et ne servent qu'ensemble : cette pièce les donne tous les deux.

- ``room`` se demande **avant de signer** une sortie. Sans place, rien ne se signe : aucun échec ne compte, et la sortie
  reste due. Elle juge **l'instant de la préparation**, et non celui de la question : des lectures viennent avant, et la
  place se libère pendant ce temps. Jugée tout de suite, une seule fermeture partirait par passage.
- ``within`` entoure la préparation de **tout** envoi, et la vérification du compte qui la précède et la suit : chacune
  son bloc. Une commande signée ne vit que trente secondes, et une fermeture qui dort retient toutes les autres.
  ``room`` ne voit que les compteurs de ce programme ; le budget commun, en base, peut encore demander d'attendre.
  L'envoi est alors refusé ici au lieu de dormir. ``room`` répond ensuite non jusqu'à la fin de cette attente : un seul
  échec compté, jamais une suite. **Une minute au plus** : aucun plafond ne compte plus loin. La base mesure avec sa
  propre horloge ; si elle recule, l'attente demandée ne veut rien dire, et ne doit pas retenir les sorties.

L'attente demandée à une entrée ne retient pas les sorties : elles ont leur réserve. Un seul fil.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final, Protocol

from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import ManagementAction, RequestCategory
from traderia.mt5.dispatch import Command
from traderia.mt5.quota_patience import BRIEF, QuotaBusyError, QuotaPatience
from traderia.mt5.rate_limit import MINUTE_SECONDS

_EXITS: Final = frozenset({ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE, ManagementAction.CANCEL_PENDING})


class Limiter(Protocol):
    def wait_seconds(self, category: RequestCategory, symbol: str | None = None, *, for_exit: bool = False) -> float:
        """Attente avant une requête, sans la compter."""
        ...


class SendQuota:
    def __init__(self, limiter: Limiter, patience: QuotaPatience, *, monotonic: Callable[[], float]) -> None:
        """``patience`` : celle qui dort pour ce même ``limiter``. Une autre ne bornerait rien."""
        self._limiter = limiter
        self._patience = patience
        self._monotonic = monotonic
        self._closed_until = monotonic()

    def room(self, first: float = 0.0) -> bool:
        """Une sortie partirait sans faire attendre la boucle. Ne prend rien. ``first`` : les secondes que prendront au
        moins les lectures d'avant la préparation (``exit_reads.seconds_before_preparing``)."""
        if self._monotonic() < self._closed_until:
            return False
        return self._limiter.wait_seconds(RequestCategory.TRADE, for_exit=True) - first <= BRIEF.total_seconds()

    def within[T](self, act: Callable[[Command], T]) -> Callable[[Command], T]:
        """La même préparation, ou la même vérification, qui n'attend jamais plus de ``BRIEF`` en tout, prix compris.
        Elle n'ouvre donc aucun autre bloc bref."""

        def brief(command: Command) -> T:
            try:
                with self._patience.brief():
                    return act(command)
            except QuotaBusyError as busy:
                if busy.wait is not None and isinstance(command, ManagementCommand) and command.action in _EXITS:
                    self._closed_until = self._monotonic() + min(busy.wait, MINUTE_SECONDS)
                raise

        return brief


__all__ = ["Limiter", "SendQuota"]
