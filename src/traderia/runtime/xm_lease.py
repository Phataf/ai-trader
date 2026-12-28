"""Le bail d'un compte XM, prouvé assez récemment pour qu'une sortie parte (ADR 0058, § 8).

La boucle bat le bail une fois, au début de chaque passage. Si le passage dure, la base refuse deux choses trente
secondes après ce battement : la place dans le quota que prend chaque lecture d'un vrai terminal, et le départ d'une
sortie. ``ready`` se demande donc trois fois : avant de relire les positions, juste avant de signer, puis juste avant de
faire partir la commande, car une lecture ou une signature peut durer.

- **Preuve récente** : rien n'est demandé à la base. La limite est celle de l'envoi (``mt5.lease_window``), plus courte
  que celle de la base.
- **Preuve trop ancienne** : le bail se bat de nouveau, ici, sans rien changer d'autre au passage. La sortie n'attend
  donc pas le suivant : un passage toujours lent la retiendrait sans fin.
- **Battement manqué** : ``False``, et rien ne se signe. La sortie reste due. Il ne se retente pas dans ce passage : il
  peut attendre longtemps une ligne occupée, et chaque sortie l'attendrait à son tour. Le passage suivant commence par
  un battement.
- **Bail pris par un autre programme** : la base refuse le battement, et le service s'arrête (``xm_failures``). Un bail
  perdu ne redevient jamais jeune.

L'âge se compte sur l'horloge sans recul, depuis l'instant pris **avant** le dernier battement réussi d'ici. Le départ
d'une sortie bat aussi le bail, et cette pièce ne le sait pas : au pire, un battement de trop ; ou, si celui demandé ici
avait manqué, la sortie suivante attend quand même le passage d'après. Une preuve que ``ConnectorLease`` a effacée après
un autre échec ne compte pas ici : la base, elle, juge l'heure du battement.
"""

from __future__ import annotations

from collections.abc import Callable

from traderia.mt5.lease_window import lease_fresh_at
from traderia.observability.logging import get_logger

from .xm_failures import XmFailures
from .xm_steps import Lease

_log = get_logger(__name__)


class LeaseInHand:
    """Le bail que reçoivent les étapes de la boucle, et ce que l'envoi d'une sortie lui demande. Un seul fil."""

    def __init__(self, lease: Lease, *, account_ref: str, failures: XmFailures, monotonic: Callable[[], float]) -> None:
        self._lease = lease
        self._ref = account_ref
        self._failures = failures
        self._monotonic = monotonic
        self._proven_at: float | None = None
        self._missed = False  # un battement demandé par une sortie a manqué, à ce passage

    # --- les étapes : au début de chaque passage

    @property
    def generation(self) -> int | None:
        return self._lease.generation

    def acquire(self) -> int:
        asked_at = self._monotonic()
        generation = self._lease.acquire()
        self._proven_at = asked_at
        return generation

    def heartbeat(self) -> None:
        self._missed = False
        self._beat()

    def _beat(self) -> None:
        asked_at = self._monotonic()
        self._lease.heartbeat()
        self._proven_at = asked_at

    # --- les sorties

    def proven_at(self) -> float | None:
        return self._proven_at

    def ready(self) -> bool:
        """``False`` : la base répond, mais le bail n'est pas prouvé. Une base perdue ou un bail pris interrompent."""
        if lease_fresh_at(self, self._monotonic):
            return True
        if not self._missed:
            self._missed = not self._failures.done("lease", self._beaten_again)
        return not self._missed

    def _beaten_again(self) -> bool:
        self._beat()
        _log.warning("xm_lease.beaten_again", account_ref=self._ref)  # ce passage dure
        return True


__all__ = ["LeaseInHand"]
