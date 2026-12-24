"""Mettre à jour le registre d'un compte sans intention : lire, calculer l'état, l'enregistrer. Rien n'est jugé.

Sans elle, le plus haut et le verrou de perte ne se relèveraient qu'aux jugements. Elle doit passer à chaque état publié
par le connecteur ; ce qui la déclenche viendra avec le planificateur.

- **Écritures** : une nouvelle écriture, un nouveau plus haut, un verrou de perte, ou un dernier état assez vieux. Le
  calcul, lui, a lieu à chaque fois.
- **Compte qui n'a pas le droit de négocier** (bouton coupé, accès en lecture) : il est suivi quand même. Une position
  ouverte peut toujours perdre. Les entrées, elles, restent refusées par le jugement.
- **Mandat expiré** (décision MANDAT-EXPIRÉ) : le registre est tenu sur le dernier mandat signé, que les faits du
  registre portent même expiré (``RegisterFacts``). Le compte rendu le dit, avec un avertissement qui ne porte que
  l'identifiant du mandat. Les entrées restent refusées par le jugement, qui ne lit que le mandat en vigueur. Sans
  aucun mandat ayant pris effet : ``MANDATE_MISSING``.

Le verrou de perte n'est **pas continu** : un creux entre deux publications n'est pas vu. Autres limites :
``traderia.control_service.register``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final

from traderia.control.readings import snapshot_refusal
from traderia.control_service.gathering import need, read
from traderia.control_service.ledger import LedgerFacts
from traderia.control_service.outcomes import (
    JudgementStoppedError,
    NotJudgedCode,
    NotRefreshed,
    ReadPiece,
    Refreshed,
    RefreshLog,
    RefreshResult,
)
from traderia.control_service.ports import BrokerFactsPort, RegisterFactsPort
from traderia.control_service.register import RegisterKeeper
from traderia.control_service.startup import ServiceAccounts, UnexpectedAccountError
from traderia.core.provenance import EnvironmentKind, environment_refusal
from traderia.observability.logging import get_logger

_log = get_logger(__name__)
N = NotJudgedCode
MAX_REWRITE_SECONDS: Final = 60  # un état par minute au moins, même sans nouveauté


class RegisterRefresher:
    def __init__(
        self,
        *,
        accounts: ServiceAccounts,
        broker: BrokerFactsPort,
        control: RegisterFactsPort,
        register: RegisterKeeper,  # le même que celui du jugement
        environment: EnvironmentKind,
        rewrite_after_seconds: int,
    ) -> None:
        if not 1 <= rewrite_after_seconds <= MAX_REWRITE_SECONDS:
            raise ValueError(f"rewrite_after_seconds hors bornes [1, {MAX_REWRITE_SECONDS}]")
        self._accounts = accounts
        self._broker = broker
        self._control = control
        self._register = register
        self._environment = environment
        self._rewrite_after = timedelta(seconds=rewrite_after_seconds)
        self.log = RefreshLog()

    def refresh(self, account_ref: str) -> RefreshResult:
        result: RefreshResult
        try:
            result = self._refresh(account_ref)
        except JudgementStoppedError as stop:
            result = NotRefreshed(account_ref, stop.code, stop.cause)
        except Exception as error:  # journalisée par son seul type
            _log.error("register_refresh_error", account_ref=account_ref, error_type=type(error).__name__)
            result = NotRefreshed(account_ref, N.SERVICE_ERROR)
        self.log.record(result)
        return result

    def _refresh(self, ref: str) -> Refreshed:
        try:
            self._accounts.others(ref)
        except UnexpectedAccountError as error:
            raise JudgementStoppedError(N.ACCOUNT_UNEXPECTED) from error
        broker = need(
            read(ReadPiece.BROKER, lambda: self._broker.broker_facts(ref, None, frozenset())), ReadPiece.BROKER
        )
        resting = need(broker.resting, ReadPiece.RESTING_ORDERS).orders
        account = need(broker.account, ReadPiece.ACCOUNT)
        deals = need(broker.deals, ReadPiece.DEALS)
        wanted = frozenset({*(p.symbol for p in account.positions), *(o.symbol for o in resting)})
        control = need(read(ReadPiece.CONTROL, lambda: self._control.register_facts(ref, wanted)), ReadPiece.CONTROL)
        owners = need(control.command_owners, ReadPiece.COMMAND_OWNERS)
        mandate = control.mandate
        if mandate is None:
            raise JudgementStoppedError(N.MANDATE_MISSING)
        if control.mandate_expired:
            _log.warning("register_refresh_expired_mandate", mandate_id=mandate.mandate_id)

        def refusal(now: datetime) -> str | None:
            if environment_refusal(account.data_origin, self._environment) is not None:
                return "FOREIGN"
            return snapshot_refusal(
                account,
                account_ref=ref,
                mode=mandate.mode,
                origin=account.data_origin,
                now=now,
                limits=self._register.limits,
                trading=False,
            )

        update = self._register.update(
            LedgerFacts(
                mandate=mandate,
                account=account,
                resting=resting,
                deals=deals,
                owners=owners,
                symbols=broker.symbols or {},
                measures=control.measures or {},
            ),
            refusal=refusal,
            rewrite_after=self._rewrite_after,
        )
        state = update.reading.state
        return Refreshed(
            account_ref=ref,
            mandate_id=state.mandate_id,
            as_of=state.as_of,
            written=update.written,
            locked=state.entries_locked_by_loss_budget,
            mandate_expired=control.mandate_expired,
        )
