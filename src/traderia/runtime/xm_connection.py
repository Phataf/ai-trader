"""La connexion du service XM en développement : le courtier factice, et lui seul (ADR 0058, § 3, 5 et 7).

Deux pièces :

- ``DevelopmentSession`` ouvre le courtier factice, vérifie le compte (``check_account``, la même règle que
  l'adaptateur réel) et donne un **numéro** à chaque connexion vérifiée. Une session perdue ne reprend jamais le sien :
  une lecture commencée avant la perte ne prouve plus rien. Le courtier factice ne prévient pas de sa perte ; elle se
  constate avant chaque tentative, en l'interrogeant ;
- ``XmConnection`` en donne trois gestes au service : ``open`` au démarrage, ``prove`` au début de chaque passage d'une
  reprise, ``close`` à l'arrêt. Hors reprise, c'est la lecture des positions qui atteste le compte.

**Le rythme des tentatives n'est pas recopié** : c'est ``SessionSupervisor``, du connecteur, tel quel. Attente
croissante, pause et alerte au-delà de la limite. ``prove`` ne dort jamais.

**Un autre compte arrête tout**, sorties comprises. Il peut se voir à la connexion, à une preuve du compte, ou plus
tôt, à la fin d'une lecture ; ``prove`` lève toujours la même erreur, et ne reconnecte plus. Seul un nouveau service
repart.

**Un terminal sans liaison n'est pas un autre compte.** Vu à la connexion, et seul écart, il se retente comme un
terminal injoignable.

Le courtier factice refuse une connexion sans dire pourquoi : ce refus est tenu pour passager. Sur XM, un identifiant
refusé arrêtera les tentatives. Aucun secret n'est lu ici, et rien de ce module ne charge l'adaptateur réel.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from traderia.config.accounts import SimulatedAccountConfig
from traderia.control.xm_development import XmDevelopmentError
from traderia.core.contracts.compliance import ReconnectPolicy
from traderia.core.ports import BrokerConnectionError, BrokerDisconnectedError, SecretValue
from traderia.mt5.account_reads import AccountChangedError, AccountReads
from traderia.mt5.accounts import check_account
from traderia.mt5.errors import AccountVerificationError, ErrorKind
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.session import ReconnectPendingError, SessionEvent, SessionState, SessionSupervisor
from traderia.observability.logging import get_logger

from .xm_scope import XmGround

_log = get_logger(__name__)

_NOTHING: Final = SecretValue("aucun : courtier factice")
_CHANGED: Final = ("ACCOUNT_CHANGED",)
_NO_LINK: Final = ("TERMINAL_DISCONNECTED",)  # raison de ``check_account``


class _UnreachableError(BrokerConnectionError):
    kind: Final = ErrorKind.TRANSIENT


class DevelopmentSession:
    def __init__(self, broker: FakeBroker, *, account: SimulatedAccountConfig) -> None:
        if type(broker) is not FakeBroker:
            raise XmDevelopmentError("connexion à autre chose que le faux courtier")
        self._broker = broker
        self._account = account
        self._number = 0
        self._verified = False
        self._refused: tuple[str, ...] | None = None
        self._reads = AccountReads(broker, account=account, session_epoch=lambda: self.session_epoch)

    @property
    def account(self) -> SimulatedAccountConfig:
        return self._account

    @property
    def reads(self) -> AccountReads:
        """Les lectures du compte, liées au numéro de cette session."""
        return self._reads

    @property
    def session_epoch(self) -> int:
        """0 tant qu'aucune session vérifiée n'est ouverte."""
        return self._number if self._verified else 0

    @property
    def verified(self) -> bool:
        return self._verified

    @property
    def session_open(self) -> bool:
        if self._verified:
            try:
                self._broker.terminal_info()
            except BrokerDisconnectedError:
                self.mark_lost()
        return self._verified

    @property
    def refused(self) -> tuple[str, ...] | None:
        """Pourquoi le compte a été refusé ; ``None`` : il ne l'a jamais été."""
        return self._refused

    def connect(self, login: int, server: str, password: SecretValue) -> None:
        self._verified = False
        try:
            self._broker.connect(login, server, password)
            reasons = check_account(self._broker.account_info(), self._broker.terminal_info(), self._account)
        except (BrokerConnectionError, BrokerDisconnectedError) as error:
            raise _UnreachableError("courtier factice injoignable") from error
        if reasons == _NO_LINK:
            self.disconnect()
            raise _UnreachableError("terminal sans liaison au serveur")
        if reasons:
            self.refuse(reasons)
            raise AccountVerificationError(reasons)
        self._number += 1
        self._verified = True

    def mark_lost(self) -> None:
        self._verified = False

    def refuse(self, reasons: tuple[str, ...]) -> None:
        self._refused = reasons
        self.disconnect()
        _log.critical("xm_connection.account_refused", account_ref=self._account.account_ref, reasons=reasons)

    def disconnect(self) -> None:
        self._verified = False
        self._broker.disconnect()


@dataclass(frozen=True, slots=True)
class _Declared:
    """Le compte déclaré, tel que la surveillance le demande. Il n'a aucun secret à lire."""

    account_ref: str
    login: int
    server: str
    secret_ref: str

    def require_filled(self) -> _Declared:
        return self


class _NoSecrets:
    def get(self, name: str) -> SecretValue:
        return _NOTHING

    def exists(self, name: str) -> bool:
        return False


class XmConnection:
    def __init__(
        self,
        ground: XmGround,
        session: DevelopmentSession,
        *,
        policy: ReconnectPolicy,
        monotonic: Callable[[], float],
        sleep: Callable[[float], None],
        rng: random.Random,
        on_event: Callable[[SessionEvent], None] | None = None,
    ) -> None:
        """``ground`` : ce que le démarrage a vérifié. Ses lectures doivent être celles de cette session : le courtier
        connecté est alors celui qui reçoit les ordres."""
        if ground.reads is not session.reads:
            raise XmDevelopmentError("connexion d'une autre session que celle vérifiée au démarrage")
        self._session = session
        self._reads = ground.reads
        account = session.account
        self._supervisor = SessionSupervisor(
            session,
            _Declared(account.account_ref, account.login, account.server, "aucun"),
            _NoSecrets(),
            policy,
            monotonic=monotonic,
            sleep=sleep,
            rng=rng,
            on_event=on_event,
        )

    def open(self, *, max_wait_seconds: float) -> None:
        """Au démarrage seulement : attend au plus ce temps, puis lève ``ReconnectPendingError``."""
        self._require_never_refused()
        try:
            self._supervisor.ensure_connected(max_wait_seconds=max_wait_seconds)
        except ReconnectPendingError:
            self._require_never_refused()
            raise
        self._attest()

    def prove(self) -> None:
        """Le terminal répond, et montre le compte déclaré. Une tentative de connexion au plus, sans dormir.
        ``AccountVerificationError`` : un autre compte. Toute autre erreur : pas de preuve à ce passage."""
        self._require_never_refused()
        state = self._supervisor.attempt()
        self._require_never_refused()
        if state is not SessionState.CONNECTED:
            raise ReconnectPendingError(state)
        self._attest()

    def close(self) -> None:
        self._session.disconnect()

    def _attest(self) -> None:
        try:
            self._reads.attest(self._session.session_epoch)
        except AccountChangedError as error:
            self._session.refuse(_CHANGED)
            raise AccountVerificationError(_CHANGED) from error

    def _require_never_refused(self) -> None:
        """Se lit avant toute tentative. Une lecture a pu voir un autre compte, puis le terminal se perdre : une session
        neuve l'effacerait."""
        if self._reads.account_changed and self._session.refused is None:
            self._session.refuse(_CHANGED)
        if self._session.refused is not None:
            raise AccountVerificationError(self._session.refused)


__all__ = ["DevelopmentSession", "XmConnection"]
