"""Terminal perdu, ou coupé du serveur : les lectures du compte, et ce qu'elles en montrent (ADR 0058, § 7).

- **Une coupure d'Internet ne fait commencer aucune reprise.** Le terminal répond encore : la boucle n'appelle pas
  ``XmConnection.prove``, et seule la lecture des positions voit que le serveur n'est plus relié.
- Cette lecture se fait donc par ``WatchedAccount``. Il rend les lectures telles quelles, sans question de plus, et note
  ce que le terminal a répondu.
- ``watch`` s'appelle à la fin de **chaque** passage, entier ou interrompu. Depuis quand cela dure, et faut-il le dire :
  ``control_service.xm_link_watch``.
- Base perdue, plus rien n'interroge le terminal : la dernière réponse vaut toujours. Cette perte a sa propre alerte.
"""

from __future__ import annotations

from collections.abc import Callable

from traderia.control_service.xm_link_watch import LinkWatch
from traderia.core.ports import BrokerAccountInfo, BrokerOrder, BrokerPosition, BrokerTerminalInfo
from traderia.mt5.account_reads import ReadAttestation

from .xm_connection import DevelopmentSession


class WatchedAccount:
    """À donner à qui lit les positions à chaque passage. Un seul fil."""

    def __init__(self, session: DevelopmentSession, *, monotonic: Callable[[], float]) -> None:
        self._session = session
        self._reads = session.reads
        self._link = LinkWatch(account_ref=session.account.account_ref, monotonic=monotonic)
        self._linked = True  # rien n'a encore montré le contraire ; ``DevelopmentSession.verified`` dit le reste

    # ---------------------------------------------------------------------------------------- lectures

    @property
    def session_epoch(self) -> int:
        return self._reads.session_epoch

    def terminal_info(self) -> BrokerTerminalInfo:
        self._linked = False  # une question sans réponse ne montre aucune liaison
        info = self._reads.terminal_info()
        self._linked = info.connected
        return info

    def account_info(self) -> BrokerAccountInfo:
        return self._reads.account_info()

    def attest(self, epoch: int) -> ReadAttestation:
        return self._reads.attest(epoch)

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        return self._reads.positions(symbol=symbol, magic=magic, comment=comment)

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        return self._reads.open_orders(symbol=symbol, magic=magic, comment=comment)

    # ------------------------------------------------------------------------------------------ alerte

    @property
    def link_proven(self) -> bool:
        """Session vérifiée, et serveur relié à la dernière réponse. N'interroge rien. Faux : cette panne a sa propre
        alerte, donc celle des sorties qui ne se décident plus peut se taire."""
        return self._session.verified and self._linked

    def watch(self) -> None:
        """N'interroge rien : redit ce que le terminal a déjà répondu."""
        self._link.passed(
            proven=self.link_proven,
            other_account=self._session.refused is not None or self._reads.account_changed,
        )


__all__ = ["WatchedAccount"]
