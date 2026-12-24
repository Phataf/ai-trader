"""Ouverture de la portée du service XM en développement : ce que le courtier et la base disent d'eux-mêmes
(ADR 0058, § 3).

Aucune règle n'est écrite ici. ``control.xm_development`` refuse un fait faux ou absent, ``storage.db.disposable`` juge
la base. Ce module lit et transmet, en une fois et avant toute lecture du compte :

- le type du port des ordres est comparé **exactement** à ``FakeBroker`` : une classe dérivée, ou un autre objet qui se
  dit simulé, ne transmet aucune provenance ;
- les lectures passent par ``AccountReads``, de type exact, et chacune vient de ce même objet, pour le même compte. Un
  objet inconnu qui dit contenir le courtier n'est pas cru ;
- chaque connexion est lue sous son rôle ; une seule lecture impossible rend toute la base illisible.

Le service reçoit ``XmGround`` et rien d'autre : le courtier, les lectures et les connexions qu'il emploie sont ceux qui
ont été vérifiés.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Final

from sqlalchemy import Engine

from traderia.config.accounts import SimulatedAccountConfig
from traderia.control.xm_development import XmDevelopmentError, XmDevelopmentScope, require_development
from traderia.mt5.account_reads import AccountReads
from traderia.mt5.fake_broker import FakeBroker
from traderia.observability.logging import get_logger
from traderia.storage.db.disposable import DisposableFacts, disposable_refusals, read_disposable_facts

_log = get_logger(__name__)

CONTROL_ROLE: Final = "tia_control"
EXECUTION_ROLE: Final = "tia_exec"


@dataclass(frozen=True, slots=True)
class XmGround:
    """Le courtier, ses lectures et les deux connexions vérifiés, avec la portée qu'ils ont ouverte."""

    scope: XmDevelopmentScope
    broker: FakeBroker
    reads: AccountReads
    control: Engine
    execution: Engine

    def __post_init__(self) -> None:
        require_development(self.scope)
        if type(self.broker) is not FakeBroker:
            raise XmDevelopmentError("port des ordres autre que le faux courtier")
        if _reads_of(self.reads, self.broker, self.scope.account_ref) is None:
            raise XmDevelopmentError("lectures d'un autre objet ou d'un autre compte")


def open_development(
    *,
    orders: object,
    reads: object,
    control: Engine,
    execution: Engine,
    account: SimulatedAccountConfig,
    read: Callable[[Engine], DisposableFacts] = read_disposable_facts,
) -> XmGround:
    """``XmDevelopmentError`` au moindre écart, avec toutes les raisons. ``orders`` : port des ordres ; ``reads`` : ce
    par quoi le service lira le compte."""
    broker = orders if type(orders) is FakeBroker else None
    mine = _reads_of(reads, broker, account.account_ref) if type(account) is SimulatedAccountConfig else None
    scope = XmDevelopmentScope(
        broker_origin=None if broker is None else broker.data_origin,
        same_broker=mine is not None,
        account=account,
        database_refusals=_database_refusals({CONTROL_ROLE: control, EXECUTION_ROLE: execution}, read),
    )
    if broker is None or mine is None:  # la portée a déjà refusé
        raise XmDevelopmentError("courtier ou lectures refusés")
    return XmGround(scope=scope, broker=broker, reads=mine, control=control, execution=execution)


def _reads_of(reads: object, broker: FakeBroker | None, account_ref: str) -> AccountReads | None:
    """``reads`` si toutes ses lectures viennent de ``broker``, pour ce compte ; ``None`` sinon."""
    if type(reads) is not AccountReads or broker is None or not reads.comes_from(broker):
        return None
    return reads if reads.account_ref == account_ref else None


def _database_refusals(engines: dict[str, Engine], read: Callable[[Engine], DisposableFacts]) -> tuple[str, ...] | None:
    try:
        return disposable_refusals({role: read(engine) for role, engine in engines.items()})
    except Exception as error:  # lecture impossible : la portée refuse, jamais en silence
        _log.critical("runtime.xm_base_unread", error_type=type(error).__name__)
        return None


__all__ = ["XmGround", "open_development"]
