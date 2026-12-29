"""Lecture brute d'un compte pour le service XM : onze lectures, et rien qui agisse sur le compte (ADR 0058, § 5).

- **Lecture seule par construction.** Le lecteur prend neuf fonctions de lecture sur un courtier et ne garde pas le
  courtier. Il n'offre ni connexion, ni vérification d'ordre, ni envoi. ``calc_margin`` est un calcul du terminal : la
  marge qu'un lot demanderait. Aucun ordre n'est créé ni vérifié.
- **Rien n'est interprété.** Valeurs brutes du terminal, heures comprises. Toute erreur remonte telle quelle : c'est
  l'appelant qui sait si une information manquante ferme les entrées ou arrête le passage.
- **La même session et le même compte.** ``session_epoch`` est le numéro que tient celui qui ouvre la connexion ; il
  change à chaque connexion vérifiée. ``attest`` relit le compte à la fin d'une lecture. Un autre compte, vu une seule
  fois, arrête toute lecture pour la vie de ce lecteur, sorties comprises : elles pourraient toucher le mauvais compte.
  Une session neuve ne l'efface pas ; seul un nouveau service repart.

``comes_from`` dit si toutes les lectures viennent d'un courtier donné : le démarrage compare ainsi l'objet qui lit et
celui qui reçoit les ordres.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from types import MethodType
from typing import Protocol

from traderia.config.accounts import SimulatedAccountConfig
from traderia.core.contracts.account import TRADE_MODE_BY_RAW
from traderia.core.contracts.enums import DataOrigin, ReportedTradeMode
from traderia.core.ports import (
    BrokerAccountInfo,
    BrokerDeal,
    BrokerOrder,
    BrokerOrderType,
    BrokerPosition,
    BrokerSymbolInfo,
    BrokerTerminalInfo,
    BrokerTick,
)
from traderia.observability.logging import get_logger

from .errors import AttestationError, NotVerifiedError

_log = get_logger(__name__)


class AccountSource(Protocol):
    """Ce que le lecteur prend à un courtier : sa provenance et neuf lectures."""

    @property
    def data_origin(self) -> DataOrigin: ...

    def terminal_info(self) -> BrokerTerminalInfo: ...

    def account_info(self) -> BrokerAccountInfo: ...

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]: ...

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]: ...

    def history_orders(
        self, start: int, end: int, *, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]: ...

    def history_deals(
        self,
        start: int,
        end: int,
        *,
        magic: int | None = None,
        comment: str | None = None,
        position_ticket: int | None = None,
    ) -> tuple[BrokerDeal, ...]: ...

    def symbol_info(self, symbol: str) -> BrokerSymbolInfo: ...

    def last_tick(self, symbol: str) -> BrokerTick: ...

    def calc_margin(self, order_type: BrokerOrderType, symbol: str, volume: Decimal, price: Decimal) -> Decimal: ...


class AccountChangedError(AttestationError):
    """Le terminal est connecté à un autre compte que celui déclaré : plus rien ne se lit par ce lecteur."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ReadAttestation:
    account_ref: str
    session_epoch: int


class AccountReads:
    __slots__ = (
        "_account",
        "_account_info",
        "_calc_margin",
        "_changed",
        "_epoch",
        "_history_deals",
        "_history_orders",
        "_last_tick",
        "_open_orders",
        "_origin",
        "_positions",
        "_symbol_info",
        "_terminal_info",
    )

    def __init__(
        self, source: AccountSource, *, account: SimulatedAccountConfig, session_epoch: Callable[[], int]
    ) -> None:
        """``session_epoch`` : numéro de la session vérifiée en cours, 0 s'il n'y en a aucune."""
        if type(account) is not SimulatedAccountConfig:
            raise TypeError("le service en développement ne lit qu'un compte de session")
        self._account = account
        self._epoch = session_epoch
        self._changed = False
        self._origin = source.data_origin
        self._terminal_info = source.terminal_info
        self._account_info = source.account_info
        self._positions = source.positions
        self._open_orders = source.open_orders
        self._history_orders = source.history_orders
        self._history_deals = source.history_deals
        self._symbol_info = source.symbol_info
        self._last_tick = source.last_tick
        self._calc_margin = source.calc_margin

    @property
    def account_ref(self) -> str:
        return self._account.account_ref

    @property
    def data_origin(self) -> DataOrigin:
        return self._origin

    @property
    def session_epoch(self) -> int:
        return self._epoch()

    @property
    def account_changed(self) -> bool:
        """Un autre compte a été vu, ne serait-ce qu'une fois."""
        return self._changed

    def comes_from(self, broker: object) -> bool:
        """Les neuf lectures sont toutes des méthodes de cet objet-là."""
        reads: tuple[object, ...] = (
            self._terminal_info,
            self._account_info,
            self._positions,
            self._open_orders,
            self._history_orders,
            self._history_deals,
            self._symbol_info,
            self._last_tick,
            self._calc_margin,
        )
        return all(isinstance(read, MethodType) and read.__self__ is broker for read in reads)

    def attest(self, epoch: int) -> ReadAttestation:
        """Une lecture commencée sous la session ``epoch`` s'est faite tout entière dans cette session, et le compte
        connecté est toujours celui déclaré. Un compte illisible lève l'erreur du courtier et ne prouve rien."""
        self._require_account()
        self._require_session(epoch)
        read = self._account_info()
        self._require_session(epoch)
        if (
            read.login != self._account.login
            or read.server != self._account.server
            or TRADE_MODE_BY_RAW.get(read.trade_mode_raw) is not ReportedTradeMode.DEMO
        ):
            self._changed = True
            _log.critical("account_reads.account_changed", account_ref=self.account_ref, session_epoch=epoch)
            raise AccountChangedError("le terminal n'est plus connecté au compte déclaré")
        return ReadAttestation(account_ref=self.account_ref, session_epoch=epoch)

    def _require_session(self, epoch: int) -> None:
        if epoch == 0 or epoch != self.session_epoch:
            raise AttestationError("lecture non attestable : session perdue ou renouvelée pendant la lecture")

    def _require_account(self) -> None:
        if self._changed:
            raise NotVerifiedError("un autre compte a été vu : plus aucune lecture sans un nouveau service")

    # ------------------------------------------------------------------------------------- lectures du courtier

    def terminal_info(self) -> BrokerTerminalInfo:
        self._require_account()
        return self._terminal_info()

    def account_info(self) -> BrokerAccountInfo:
        self._require_account()
        return self._account_info()

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        self._require_account()
        return self._positions(symbol=symbol, magic=magic, comment=comment)

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        self._require_account()
        return self._open_orders(symbol=symbol, magic=magic, comment=comment)

    def history_orders(
        self, start: int, end: int, *, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        self._require_account()
        return self._history_orders(start, end, magic=magic, comment=comment)

    def history_deals(
        self,
        start: int,
        end: int,
        *,
        magic: int | None = None,
        comment: str | None = None,
        position_ticket: int | None = None,
    ) -> tuple[BrokerDeal, ...]:
        self._require_account()
        return self._history_deals(start, end, magic=magic, comment=comment, position_ticket=position_ticket)

    def symbol_info(self, symbol: str) -> BrokerSymbolInfo:
        self._require_account()
        return self._symbol_info(symbol)

    def last_tick(self, symbol: str) -> BrokerTick:
        """Dernier prix connu, heure du serveur brute : aucune conversion, aucun jugement sur son âge."""
        self._require_account()
        return self._last_tick(symbol)

    def calc_margin(self, order_type: BrokerOrderType, symbol: str, volume: Decimal, price: Decimal) -> Decimal:
        """Marge que le terminal demanderait, dans la devise du compte : un calcul, jamais un ordre."""
        self._require_account()
        return self._calc_margin(order_type, symbol, volume, price)


__all__ = ["AccountChangedError", "AccountReads", "AccountSource", "ReadAttestation"]
