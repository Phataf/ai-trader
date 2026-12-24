"""Photographie du compte simulé, écrite pour l'écran : ``traderia.runtime.simulated_snapshot``.

- Seule une photographie ``SIMULATED`` du compte servi s'écrit, sur une base ``SIMULATION``. Toute autre provenance est
  un défaut de composition : l'écriture est refusée et rien n'atteint la base.
- Un compte illisible, ou une base qui refuse, est un échec connu : ``False``, avec un avertissement qui ne porte que
  le compte et le type d'erreur.

La base refuse elle aussi une provenance étrangère à son type (migration 0003) ; ce n'est pas prouvé ici.
"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.factories import account
from traderia.core.contracts import AccountSnapshot, DataOrigin
from traderia.core.contracts.base import ContractModel
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.simulated_facts import SimulatedFactsRefusedError
from traderia.runtime.simulated_snapshot import SimulatedSnapshots
from traderia.storage.db.records import RecordConflictError

pytestmark = pytest.mark.unit

A = "xm-demo-a"


class Store:
    def __init__(self, error: Exception | None = None) -> None:
        self.written: list[ContractModel] = []
        self.error = error

    def put(self, model: ContractModel) -> object:
        if self.error is not None:
            raise self.error
        self.written.append(model)
        return None


def writer(
    snapshot: AccountSnapshot | None, store: Store, *, environment: EnvironmentKind = EnvironmentKind.SIMULATION
) -> SimulatedSnapshots:
    return SimulatedSnapshots(environment=environment, account_ref=A, read=lambda: snapshot, store=store)


def test_the_snapshot_of_the_simulated_account_is_written_as_read() -> None:
    store, snapshot = Store(), account(account_ref=A)
    assert snapshot.data_origin is DataOrigin.SIMULATED
    assert writer(snapshot, store).write() is True
    assert store.written == [snapshot]


@pytest.mark.parametrize("origin", [origin for origin in DataOrigin if origin is not DataOrigin.SIMULATED])
def test_any_other_origin_is_refused_and_never_written(origin: DataOrigin) -> None:
    store = Store()
    foreign = account(account_ref=A).model_copy(update={"data_origin": origin})
    with pytest.raises(SimulatedFactsRefusedError, match="provenance"):
        writer(foreign, store).write()
    assert store.written == []


def test_the_snapshot_of_another_account_is_refused() -> None:
    store = Store()
    with pytest.raises(SimulatedFactsRefusedError, match="compte"):
        writer(account(account_ref="xm-demo-b"), store).write()
    assert store.written == []


@pytest.mark.parametrize("environment", [kind for kind in EnvironmentKind if kind is not EnvironmentKind.SIMULATION])
def test_only_a_simulation_base_receives_a_simulated_snapshot(environment: EnvironmentKind) -> None:
    with pytest.raises(SimulatedFactsRefusedError, match="SIMULATION"):
        writer(account(account_ref=A), Store(), environment=environment)


def test_an_unread_account_writes_nothing() -> None:
    store = Store()
    with capture_logs() as logs:
        assert writer(None, store).write() is False
    assert store.written == []
    assert [(e["event"], e["log_level"], e["account_ref"]) for e in logs] == [
        ("simulated_snapshot.account_unread", "warning", A)
    ]


@pytest.mark.parametrize(
    "error", [OperationalError("requête", {}, Exception("adresse-de-la-base")), RecordConflictError("contenu")]
)
def test_a_refused_write_is_told_by_its_type_only(error: Exception) -> None:
    with capture_logs() as logs:
        assert writer(account(account_ref=A), Store(error)).write() is False
    assert logs == [
        {
            "event": "simulated_snapshot.not_written",
            "log_level": "warning",
            "account_ref": A,
            "error_type": type(error).__name__,
        }
    ]


def test_a_defect_of_the_store_is_never_swallowed() -> None:
    with pytest.raises(ZeroDivisionError):
        writer(account(account_ref=A), Store(ZeroDivisionError())).write()
