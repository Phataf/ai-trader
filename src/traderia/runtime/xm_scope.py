"""Ouverture de la portée du service XM en développement : ce que le courtier et la base disent d'eux-mêmes
(ADR 0058, § 3).

Aucune règle n'est écrite ici. ``control.xm_development`` refuse un fait faux ou absent, ``storage.db.disposable`` juge
la base. Ce module lit et transmet, en une fois et avant toute lecture du compte :

- le type du port des ordres est comparé **exactement** à ``FakeBroker`` : une classe dérivée, ou un autre objet qui se
  dit simulé, ne transmet aucune provenance ;
- les lectures passent par ``AccountReads``, de type exact, et chacune vient de ce même objet, pour le même compte. Un
  objet inconnu qui dit contenir le courtier n'est pas cru ;
- chaque connexion se lit à part, sous son rôle (``read_database``) ; une seule lecture impossible rend toute la base
  illisible. **Aucune fonction ne reçoit les deux connexions** (§ 2) : l'ouverture ne reçoit que ce qu'elles ont dit.

Le service reçoit ``XmGround`` : le courtier et les lectures qu'il emploie sont ceux qui ont été vérifiés.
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
    """Le courtier et ses lectures, vérifiés, avec la portée qu'ils ont ouverte. Aucune connexion à la base."""

    scope: XmDevelopmentScope
    broker: FakeBroker
    reads: AccountReads

    def __post_init__(self) -> None:
        require_development(self.scope)
        if type(self.broker) is not FakeBroker:
            raise XmDevelopmentError("port des ordres autre que le faux courtier")
        if _reads_of(self.reads, self.broker, self.scope.account_ref) is None:
            raise XmDevelopmentError("lectures d'un autre objet ou d'un autre compte")


def read_database(
    engine: Engine, *, read: Callable[[Engine], DisposableFacts] = read_disposable_facts
) -> DisposableFacts | None:
    """Ce qu'une connexion dit de sa base. ``None`` si la lecture est impossible : elle se journalise, et la portée
    refuse."""
    try:
        return read(engine)
    except Exception as error:
        _log.critical("runtime.xm_base_unread", error_type=type(error).__name__)
        return None


def open_development(
    *,
    orders: object,
    reads: object,
    control: DisposableFacts | None,
    execution: DisposableFacts | None,
    account: SimulatedAccountConfig,
) -> XmGround:
    """``XmDevelopmentError`` au moindre écart, avec toutes les raisons. ``orders`` : port des ordres ; ``reads`` : ce
    par quoi le service lira le compte ; ``control`` et ``execution`` : ce que ``read_database`` a lu sous chaque
    rôle."""
    broker = orders if type(orders) is FakeBroker else None
    mine = _reads_of(reads, broker, account.account_ref) if type(account) is SimulatedAccountConfig else None
    scope = XmDevelopmentScope(
        broker_origin=None if broker is None else broker.data_origin,
        same_broker=mine is not None,
        account=account,
        database_refusals=None
        if control is None or execution is None
        else disposable_refusals({CONTROL_ROLE: control, EXECUTION_ROLE: execution}),
    )
    if broker is None or mine is None:  # la portée a déjà refusé
        raise XmDevelopmentError("courtier ou lectures refusés")
    return XmGround(scope=scope, broker=broker, reads=mine)


def _reads_of(reads: object, broker: FakeBroker | None, account_ref: str) -> AccountReads | None:
    """``reads`` si toutes ses lectures viennent de ``broker``, pour ce compte ; ``None`` sinon."""
    if type(reads) is not AccountReads or broker is None or not reads.comes_from(broker):
        return None
    return reads if reads.account_ref == account_ref else None


__all__ = ["CONTROL_ROLE", "EXECUTION_ROLE", "XmGround", "open_development", "read_database"]
