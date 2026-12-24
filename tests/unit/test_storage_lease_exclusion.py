"""Exclusion après une perte prouvée (plan v2.1 du bail).

Une perte prouvée est un refus ``lock_not_available`` du battement ou de la prise, pour un processus qui tenait le
bail : une autre génération le tient (un battement périmé seul ne fait jamais refuser le battement). Elle exclut le
processus : prise, battement, réservation et libération sont refusés localement, sans appel à la base, et seul un
nouveau processus peut reprendre. Un refus de réservation efface seulement la preuve. Un processus qui n'a jamais tenu
le bail et dont la prise est refusée (bail encore frais) n'est pas exclu : il pourra prendre le bail plus tard.

Ce classement suppose que ``lock_not_available`` ne vient que des fonctions SQL du bail : la prise et le battement
retirent toute limite d'attente de verrou de leur transaction (``test_storage_lease_lock_wait.py``), sans ``NOWAIT``.
Les gardes de source ci-dessous le vérifient ; si l'une échoue, le classement est à revoir.
"""

from __future__ import annotations

import importlib
import inspect
import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.mt5_support import FakeTime
from traderia.storage.db.budget import ConnectorLease, LeaseError, PgSharedBudget, SharedBudgetUnavailableError

pytestmark = pytest.mark.unit

LOST = "55P03"
MIGRATION = importlib.import_module("traderia.storage.db.migrations.versions.0007_broker_budgets")


class OrigError(Exception):
    def __init__(self, sqlstate: str | None) -> None:
        super().__init__("refus")
        self.sqlstate = sqlstate


class Result:
    def scalar_one(self) -> int:
        return 7


class CountingEngine:
    def __init__(self, time: FakeTime) -> None:
        self.time = time
        self.fail: str | bool | None = False
        self.calls = 0

    @contextmanager
    def begin(self) -> Iterator[CountingEngine]:
        yield self

    def execute(self, statement: Any, params: Any = None) -> Result:
        if str(statement).startswith("SET LOCAL"):  # réglage de la transaction : ni appel du bail, ni attente
            return Result()
        self.calls += 1
        self.time.sleep(1)
        if self.fail is not False:
            sqlstate = self.fail if isinstance(self.fail, str) else None
            raise DBAPIError("SELECT", params, OrigError(sqlstate))
        return Result()


def lease() -> tuple[ConnectorLease, CountingEngine]:
    time = FakeTime()
    engine = CountingEngine(time)
    held = ConnectorLease(
        engine=cast(Engine, engine),
        terminal_ref="terminal-a",
        account_ref="xm-demo-a",
        process_id=uuid4(),
        monotonic=time.monotonic,
    )
    return held, engine


def assert_excluded(held: ConnectorLease, engine: CountingEngine) -> None:
    """Exclu : ni prise, ni battement, ni réservation, ni libération n'appellent la base ; seul un nouveau processus
    reprend. Il ne peut donc jamais rafraîchir la ligne d'un successeur."""
    engine.fail = False  # le successeur bat : un appel réussirait peut-être, il n'est même pas tenté
    calls = engine.calls
    with capture_logs() as logs:
        for call in (held.acquire, held.heartbeat):
            with pytest.raises(LeaseError, match="processus exclu"):
                call()
        with pytest.raises(SharedBudgetUnavailableError):
            PgSharedBudget(lease=held, vps_ref="vps-a").reserve({"trade": 1}, NOW)
        held.release()
    assert engine.calls == calls  # aucun appel SQL
    assert held.proven_at() is None
    assert held.excluded()
    critical = [(e["event"], e["call"]) for e in logs if e["log_level"] == "critical"]
    assert critical == [
        ("connector_lease_call_refused_excluded", "acquire"),
        ("connector_lease_call_refused_excluded", "heartbeat"),
        ("connector_lease_call_refused_excluded", "reserve"),
    ]


def test_a_heartbeat_refused_as_lost_excludes_the_process() -> None:
    held, engine = lease()
    held.acquire()
    engine.fail = LOST
    with pytest.raises(LeaseError):
        held.heartbeat()
    assert_excluded(held, engine)
    assert_excluded(held, engine)  # durablement : jamais de nouvelle tentative


def test_a_holder_refused_at_a_new_take_is_excluded() -> None:
    held, engine = lease()
    held.acquire()
    engine.fail = LOST
    with pytest.raises(LeaseError):
        held.acquire()
    assert_excluded(held, engine)


def test_a_reservation_refused_as_lost_only_erases_the_proof() -> None:
    """Battement périmé sans successeur : la réservation est refusée, le battement ne l'est pas. Aucune exclusion :
    le battement suivant appelle la base et, s'il réussit, rend la preuve ; la réservation suivante appelle la base."""
    held, engine = lease()
    held.acquire()
    budget = PgSharedBudget(lease=held, vps_ref="vps-a")
    engine.fail = LOST
    with pytest.raises(SharedBudgetUnavailableError):
        budget.reserve({"trade": 1}, NOW)
    assert held.proven_at() is None
    assert not held.excluded()
    engine.fail = False
    calls = engine.calls
    held.heartbeat()
    assert held.proven_at() is not None
    assert budget.reserve({"trade": 1}, NOW) == 7.0
    assert engine.calls == calls + 2


def test_a_process_that_never_held_the_lease_is_not_excluded_by_a_refused_take() -> None:
    """Successeur au démarrage, bail encore frais : refus, puis prise réussie quand le bail est périmé."""
    held, engine = lease()
    engine.fail = LOST
    with pytest.raises(LeaseError):
        held.acquire()
    assert not held.excluded()
    engine.fail = False
    calls = engine.calls
    assert held.acquire() == 7
    assert engine.calls == calls + 1
    assert held.proven_at() is not None


def test_an_unknown_failure_does_not_exclude() -> None:
    held, engine = lease()
    held.acquire()
    engine.fail = None
    with pytest.raises(LeaseError):
        held.heartbeat()
    assert not held.excluded()
    engine.fail = False
    assert held.acquire() == 7
    assert held.proven_at() is not None


# --- garde : 55P03 ne vient que des fonctions du bail et de la réservation -----------------------------------------
FORBIDDEN = re.compile(r"lock_timeout|nowait", re.IGNORECASE)
LEASE_FUNCTIONS = (
    "acquire_connector_lease",
    "heartbeat_connector_lease",
    "release_connector_lease",
    "reserve_broker_budget",
)
NAMED = re.compile(r"(?:connector_lease|reserve_broker_budget)\b", re.IGNORECASE)
"""Le nom d'une fonction du bail, dans n'importe quelle instruction."""
LEASE_TABLE = re.compile(r"connector_leases", re.IGNORECASE)
READ_ONLY = re.compile(r"\b(?:FROM|JOIN)\s+tia\.connector_leases\b|\btia\.connector_leases%ROWTYPE\b", re.IGNORECASE)
"""Les seules mentions admises de la table du bail : la lire ou la verrouiller. Un déclencheur, une règle ou une
contrainte posés sur elle pourraient lever ``55P03`` ou rétablir une limite de verrou pendant la prise et le battement.
Tout le reste est refusé, y compris un nom de table seul dans une liste, dont une boucle ferait un déclencheur."""


@pytest.mark.parametrize("name", ["ACQUIRE", "HEARTBEAT", "RELEASE", "RESERVE"])
def test_the_lease_and_reservation_sql_functions_set_no_lock_timeout_and_no_nowait(name: str) -> None:
    sql = getattr(MIGRATION, name)
    assert isinstance(sql, str) and sql.startswith("CREATE FUNCTION")
    assert FORBIDDEN.search(sql) is None, f"{name} : 55P03 ne prouverait plus une perte du bail"


@pytest.mark.parametrize("code", [ConnectorLease, PgSharedBudget])
def test_the_lease_and_reservation_python_code_sets_no_lock_timeout_and_no_nowait(code: type) -> None:
    """La seule limite permise, zéro, est une constante du module (``test_storage_lease_lock_wait.py``)."""
    assert FORBIDDEN.search(inspect.getsource(code)) is None, f"{code.__name__} : classement de 55P03 à revoir"


def touching_the_lease(versions: Path) -> list[str]:
    """Migrations, hors 0007, qui nomment une fonction du bail ou font autre chose que lire sa table."""
    found = []
    for path in sorted(versions.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        if path.name != "0007_broker_budgets.py" and (
            NAMED.search(source) or LEASE_TABLE.search(READ_ONLY.sub("", source))
        ):
            found.append(path.name)
    return found


def later(versions: Path, source: str) -> list[str]:
    (versions / "0099_later.py").write_text(source, encoding="utf-8")
    return touching_the_lease(versions)


def test_no_later_migration_touches_the_lease() -> None:
    """La garde ne lit que la 0007 : elle doit rester la seule à définir ces fonctions et cette table."""
    versions = Path(inspect.getfile(MIGRATION)).parent
    assert (versions / "0007_broker_budgets.py").is_file()
    assert touching_the_lease(versions) == []


@pytest.mark.parametrize("function", LEASE_FUNCTIONS)
@pytest.mark.parametrize(
    "verb",
    ["CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", "ALTER FUNCTION", "DROP FUNCTION", "drop function if exists"],
)
def test_the_guard_sees_a_later_migration_that_changes_a_function(tmp_path: Path, verb: str, function: str) -> None:
    assert later(tmp_path, f'SQL = """{verb} tia.{function}(p_ref text)"""\n') == ["0099_later.py"]


@pytest.mark.parametrize("table", ["tia.connector_leases", "connector_leases", 'tia."connector_leases"'])
@pytest.mark.parametrize(
    "statement",
    [
        "CREATE TRIGGER t BEFORE UPDATE ON {} FOR EACH ROW EXECUTE FUNCTION tia.f()",
        "CREATE OR REPLACE TRIGGER t BEFORE UPDATE\n    ON {} FOR EACH ROW EXECUTE FUNCTION tia.f()",
        "CREATE CONSTRAINT TRIGGER t AFTER UPDATE ON {} FOR EACH ROW EXECUTE FUNCTION tia.f()",
        "CREATE RULE r AS ON UPDATE TO {} DO ALSO SELECT tia.f()",
        "CREATE OR REPLACE RULE r AS ON UPDATE TO {} DO ALSO SELECT tia.f()",
        "ALTER TABLE {} ADD CONSTRAINT c CHECK (tia.f(generation))",
        "ALTER TABLE ONLY {} ENABLE TRIGGER t",
        "DROP TABLE {}",
    ],
)
def test_the_guard_sees_a_later_migration_that_changes_the_table(tmp_path: Path, statement: str, table: str) -> None:
    assert later(tmp_path, f"SQL = '''{statement.format(table)}'''\n") == ["0099_later.py"]


def test_the_guard_sees_the_table_named_in_a_loop(tmp_path: Path) -> None:
    loop = 'for table in ("orders", "connector_leases"):\n'
    body = '    op.execute(f"CREATE TRIGGER t BEFORE UPDATE ON tia.{table}")\n'
    assert later(tmp_path, loop + body) == ["0099_later.py"]


def test_the_guard_lets_a_later_migration_read_and_lock_the_table(tmp_path: Path) -> None:
    sql = "DECLARE lease tia.connector_leases%ROWTYPE; SELECT * FROM tia.connector_leases AS l FOR SHARE"
    assert later(tmp_path, f'SQL = """{sql}"""\n') == []
