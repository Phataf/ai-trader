"""Photographie du compte **simulé**, écrite en base pour l'écran (ADR 0044). Rien ne se décide sur elle.

Elle s'écrit telle qu'elle est lue sur le courtier factice, sous le rôle ``tia_exec``. Une autre provenance que
``SIMULATED``, ou un autre compte, est un défaut de composition : ``write`` lève et rien n'est écrit. Un compte
illisible ou une base en échec rend ``False`` ; l'écran garde alors la photographie précédente, avec son âge.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from sqlalchemy.exc import SQLAlchemyError

from traderia.core.contracts import AccountSnapshot, DataOrigin
from traderia.core.contracts.base import ContractModel
from traderia.core.provenance import EnvironmentKind
from traderia.observability.logging import get_logger
from traderia.storage.db.records import RecordConflictError

from .simulated_facts import SimulatedFactsRefusedError

_log = get_logger(__name__)


class SnapshotStore(Protocol):
    def put(self, model: ContractModel) -> object: ...


class SimulatedSnapshots:
    def __init__(
        self,
        *,
        environment: EnvironmentKind,
        account_ref: str,
        read: Callable[[], AccountSnapshot | None],
        store: SnapshotStore,
    ) -> None:
        if environment is not EnvironmentKind.SIMULATION:
            raise SimulatedFactsRefusedError("photographie simulée : base de type SIMULATION exigée")
        self._ref = account_ref
        self._read = read
        self._store = store

    def write(self) -> bool:
        snapshot = self._read()
        if snapshot is None:
            _log.warning("simulated_snapshot.account_unread", account_ref=self._ref)
            return False
        if snapshot.data_origin is not DataOrigin.SIMULATED:
            raise SimulatedFactsRefusedError("photographie d'une autre provenance que SIMULATED")
        if snapshot.account_ref != self._ref:
            raise SimulatedFactsRefusedError("photographie d'un autre compte")
        try:
            self._store.put(snapshot)
        except (SQLAlchemyError, RecordConflictError) as error:
            _log.warning("simulated_snapshot.not_written", account_ref=self._ref, error_type=type(error).__name__)
            return False
        return True


__all__ = ["SimulatedSnapshots", "SnapshotStore"]
