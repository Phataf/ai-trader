"""Réserve des sorties sur PostgreSQL (ADR 0024, amendement du 14/12, « Avant tout branchement », point 5).

Les vrais plafonds de ``config/compliance.yaml``, le vrai limiteur, la vraie fonction de réservation. La base compte en
temps réel ; l'horloge du limiteur est fictive et avance toute seule, si bien que ses propres seaux n'arrêtent jamais
personne ici : chaque refus vient de la base.

Prouvé, pour les demandes de trading et, quand c'est dit, pour les lectures :

- part ordinaire pleine : une demande ordinaire attend, une sortie passe, et toute la réserve lui reste ;
- part du connecteur, compte ou système plein : la sortie attend aussi ;
- trois comptes, un processus chacun, entrées et sorties en même temps : aucun plafond dépassé sur 60 s glissantes ;
- plafond absent : ce qui le demande est refusé, sans rien écrire ;
- arrêt et redémarrage au milieu : la minute entamée reste entamée.
"""

from __future__ import annotations

import multiprocessing
import threading
import time
import uuid
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text

from tests.mt5_support import policy
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.enums import RequestCategory as Q
from traderia.mt5.rate_limit import BudgetScope, RateLimiter
from traderia.storage.db.budget import (
    ConnectorLease,
    LeaseError,
    PgSharedBudget,
    SharedBudgetUnavailableError,
    ceiling_rows,
    compliance_sha256,
    sync_ceilings,
)

pytestmark = pytest.mark.integration

AT = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)
CONFIG_SHA = compliance_sha256(Path(__file__).resolve().parents[2] / "config" / "compliance.yaml")
VPS, NAMES, ROLE = "vps-1", ("a", "b", "c"), "tia_exec"
PATIENCE = 60.0
SHARES = [pytest.param(Q.TRADE, 3, 9, id="trading"), pytest.param(Q.INFO, 118, 199, id="lectures")]
ACCOUNT, SYSTEM = 19, 60  # demandes de trading par minute : un compte, puis tous ensemble


class FullError(Exception):
    """La base dit d'attendre."""

    def __init__(self, seconds: float) -> None:
        super().__init__(f"attendre {seconds:.1f} s")
        self.seconds = seconds


class Told:
    """Le budget de la base, qui lève au lieu de faire attendre : personne ici ne dort une vraie minute."""

    def __init__(self, shared: PgSharedBudget) -> None:
        self._shared = shared

    def reserve(self, ceilings: Mapping[str, int], at_utc: datetime) -> float:
        seconds = self._shared.reserve(ceilings, at_utc)
        if seconds > 0:
            raise FullError(seconds)
        return seconds


class LocalClock:
    """Avance de ce que le limiteur veut dormir. Sûre entre fils."""

    def __init__(self) -> None:
        self._lock, self._now = threading.Lock(), 0.0

    def monotonic(self) -> float:
        with self._lock:
            return self._now

    def sleep(self, seconds: float) -> None:
        with self._lock:
            self._now += seconds


class Connector:
    """Un connecteur : son bail, son limiteur neuf, et la base."""

    def __init__(self, engine: Engine, name: str) -> None:
        clock = LocalClock()
        self.scope = BudgetScope(VPS, f"term-{name}", f"compte-{name}")
        self.lease = ConnectorLease(engine, self.scope.terminal_ref, self.scope.account_ref, uuid.uuid4())
        self.lease.acquire()
        self.shared = PgSharedBudget(self.lease, VPS)
        self._limiter = RateLimiter(
            policy(),
            monotonic=clock.monotonic,
            sleep=clock.sleep,
            wall_clock=lambda: AT,
            shared=Told(self.shared),
            scope=self.scope,
        )

    def asks(self, category: Q, *, for_exit: bool = False) -> float:
        """0 : la demande passe. Sinon, l'attente que la base impose."""
        try:
            self._limiter.acquire(category, for_exit=for_exit)
        except FullError as full:
            return full.seconds
        return 0.0

    def granted(self, count: int, category: Q, *, for_exit: bool = False) -> int:
        """Combien de ``count`` demandes passent."""
        return [self.asks(category, for_exit=for_exit) for _ in range(count)].count(0.0)


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as database:
        yield database


def rows() -> dict[str, tuple[int, int]]:
    return ceiling_rows(
        policy(),
        vps_refs=[VPS],
        terminal_refs=[f"term-{name}" for name in NAMES],
        account_refs=[f"compte-{name}" for name in NAMES],
    )


def ceilings(db: PgTestDatabase, *, without: str | None = None) -> None:
    kept = {key: value for key, value in rows().items() if without is None or not key.endswith(without)}
    assert without is None or len(kept) < len(rows())
    sync_ceilings(db.as_role("tia_ops"), kept, config_sha256=CONFIG_SHA)


def connector(db: PgTestDatabase, name: str = "a") -> Connector:
    return Connector(db.as_role(ROLE), name)


def busiest_minute(db: PgTestDatabase, key: str) -> int:
    """Le plus de lignes de cette clé dans 60 secondes qui se suivent, où qu'elles commencent."""
    with db.engine.connect() as connection:
        found = connection.execute(
            text(
                "SELECT coalesce(max(held), 0) FROM (SELECT count(*) OVER (ORDER BY reserved_at RANGE BETWEEN "
                "interval '59.999999 seconds' PRECEDING AND CURRENT ROW) AS held "
                "FROM tia.broker_budget_reservations WHERE budget_key = :key) AS windows"
            ),
            {"key": key},
        ).scalar_one()
    return int(found)


def written(db: PgTestDatabase) -> int:
    with db.engine.connect() as connection:
        return int(connection.execute(text("SELECT count(*) FROM tia.broker_budget_reservations")).scalar_one())


def already_taken(db: PgTestDatabase, one: Connector, keys: Sequence[str], *, seconds_ago: float) -> None:
    """Une demande passée, écrite par l'administrateur : aucun service ne choisit l'heure d'une réservation."""
    with db.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tia.broker_budget_reservations (budget_key, vps_ref, terminal_ref, account_ref, "
                "process_id, generation, reserved_at, connector_wall_at) SELECT unnest(CAST(:keys AS text[])), :vps, "
                ":terminal, :account, :process, :generation, clock_timestamp() - make_interval(secs => :ago), :wall"
            ),
            {
                "keys": list(keys),
                "vps": VPS,
                "terminal": one.scope.terminal_ref,
                "account": one.scope.account_ref,
                "process": one.lease.process_id,
                "generation": one.lease.token(),
                "ago": seconds_ago,
                "wall": AT,
            },
        )


# --- un compte --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("category", "ordinary", "whole"), SHARES)
def test_a_full_ordinary_share_stops_the_others_and_leaves_the_whole_reserve_to_exits(
    db: PgTestDatabase, category: Q, ordinary: int, whole: int
) -> None:
    ceilings(db)
    one = connector(db)
    assert one.granted(ordinary, category) == ordinary
    assert 0 < one.asks(category) <= 60
    assert one.granted(whole - ordinary, category, for_exit=True) == whole - ordinary
    assert 0 < one.asks(category, for_exit=True) <= 60  # la part du connecteur est pleine : la sortie attend aussi
    assert busiest_minute(db, f"account:compte-a:{category}:ordinary") == ordinary
    assert busiest_minute(db, f"account:compte-a:{category}:connector") == whole
    assert busiest_minute(db, f"account:compte-a:{category}") == whole


@pytest.mark.parametrize(("category", "ordinary", "whole"), SHARES)
def test_exits_may_take_the_whole_share_and_the_others_then_wait(
    db: PgTestDatabase, category: Q, ordinary: int, whole: int
) -> None:
    ceilings(db)
    one = connector(db)
    assert one.granted(whole + 1, category, for_exit=True) == whole
    assert one.granted(ordinary, category) == 0
    assert busiest_minute(db, f"account:compte-a:{category}:ordinary") == 0  # une sortie n'y prend jamais rien


def test_the_account_ceiling_stops_even_an_exit(db: PgTestDatabase) -> None:
    """Douze demandes d'un autre programme du même compte. Le gardien n'écrit rien ici : elles le représentent. Elles ne
    prennent que la clé du compte : le terminal a le même plafond, et on ne saurait pas lequel arrête la sortie."""
    ceilings(db)
    one = connector(db)
    assert [one.shared.reserve({"account:compte-a:TRADE": 0}, AT) for _ in range(12)] == [0.0] * 12
    assert one.granted(9, Q.TRADE, for_exit=True) == ACCOUNT - 12
    assert busiest_minute(db, "account:compte-a:TRADE") == ACCOUNT
    assert busiest_minute(db, "terminal:term-a:TRADE") == ACCOUNT - 12  # le terminal, lui, a encore de la place


def test_the_minute_slides_and_the_wait_is_the_age_of_the_oldest_that_counts(db: PgTestDatabase) -> None:
    ceilings(db)
    one = connector(db)
    keys = [*one.scope.shared_ceilings(policy(), Q.TRADE)]
    keys += ["account:compte-a:TRADE:connector", "account:compte-a:TRADE:ordinary"]
    for seconds_ago in (61.0, 40.0, 20.0):
        already_taken(db, one, keys, seconds_ago=seconds_ago)
    assert one.asks(Q.TRADE) == 0.0  # celle d'il y a 61 s ne compte plus
    assert 0 < one.asks(Q.TRADE) <= 20  # la place suivante se libère quand celle d'il y a 40 s sort de la minute
    assert one.granted(7, Q.TRADE, for_exit=True) == 6
    assert busiest_minute(db, "account:compte-a:TRADE:ordinary") == 3


# --- un plafond manque ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("category", [Q.TRADE, Q.INFO])
def test_without_the_ordinary_ceiling_an_exit_still_leaves_and_nothing_else_does(
    db: PgTestDatabase, category: Q
) -> None:
    ceilings(db, without=":ordinary")
    one = connector(db)
    with pytest.raises(SharedBudgetUnavailableError):
        one.asks(category)
    assert written(db) == 0
    assert one.asks(category, for_exit=True) == 0.0


@pytest.mark.parametrize("category", [Q.TRADE, Q.INFO])
def test_without_the_ceiling_of_the_connector_nothing_leaves(db: PgTestDatabase, category: Q) -> None:
    ceilings(db, without=":connector")
    one = connector(db)
    for for_exit in (False, True):
        with pytest.raises(SharedBudgetUnavailableError):
            one.asks(category, for_exit=for_exit)
    assert written(db) == 0


# --- plusieurs processus ----------------------------------------------------------------------------------------------


def _engine(url: Any) -> Engine:
    return create_engine(url, hide_parameters=True, connect_args={"options": f"-c role={ROLE}"})


def _rush(url: Any, name: str, ready: Any, results: Any) -> None:
    """Autre processus : un compte, ses entrées et ses sorties en même temps, plus qu'il n'en peut passer."""
    mine = Connector(_engine(url), name)
    ready.wait(PATIENCE)
    mine.lease.heartbeat()  # les autres ont pu mettre plus de 30 s à démarrer
    with ThreadPoolExecutor(2) as pool:
        entries = pool.submit(mine.granted, 8, Q.TRADE)
        exits = pool.submit(mine.granted, 12, Q.TRADE, for_exit=True)
        results.put((name, entries.result(), exits.result()))


@pytest.mark.parametrize("before", [0, 40], ids=["seuls", "systeme-presque-plein"])
def test_three_accounts_in_three_processes_never_pass_any_ceiling(db: PgTestDatabase, before: int) -> None:
    """Trois comptes prennent 27 places au plus : le plafond commun ne se remplit qu'avec 40 demandes d'ailleurs."""
    ceilings(db)
    elsewhere = connector(db, "ailleurs")
    assert [elsewhere.shared.reserve({"system:TRADE": 0}, AT) for _ in range(before)] == [0.0] * before
    context = multiprocessing.get_context("spawn")
    ready, results = context.Barrier(len(NAMES)), context.Queue()
    running = [context.Process(target=_rush, args=(db.url(), name, ready, results), daemon=True) for name in NAMES]
    for process in running:
        process.start()
    found = {name: (entries, exits) for name, entries, exits in (results.get(timeout=PATIENCE) for _ in running)}
    for process in running:
        process.join(PATIENCE)
    assert [process.exitcode for process in running] == [0, 0, 0]
    assert sum(map(sum, found.values())) == min(27, SYSTEM - before)  # chaque place libre a été prise, aucune de plus
    assert busiest_minute(db, "system:TRADE") == min(before + 27, SYSTEM)
    for name in NAMES:
        entries, exits = found[name]
        account = f"account:compte-{name}:TRADE"
        assert entries <= 3 and entries + exits <= 9
        assert before or (entries + exits == 9 and exits >= 6)
        assert busiest_minute(db, f"{account}:ordinary") == entries
        assert busiest_minute(db, f"{account}:connector") == entries + exits
        assert busiest_minute(db, account) == entries + exits


def _first_half(url: Any, clean: bool, done: Any) -> None:
    """Autre processus : prend la part ordinaire et deux sorties, puis s'arrête bien, ou attend qu'on le tue."""
    mine = Connector(_engine(url), "a")
    assert mine.granted(3, Q.TRADE) == 3 and mine.granted(2, Q.TRADE, for_exit=True) == 2
    if clean:
        mine.lease.release()
    done.set()
    if not clean:
        time.sleep(PATIENCE)


@pytest.mark.parametrize("clean", [True, False], ids=["arret-normal", "processus-tue"])
def test_a_restart_in_the_middle_gives_no_place_back(db: PgTestDatabase, clean: bool) -> None:
    ceilings(db)
    context = multiprocessing.get_context("spawn")
    done = context.Event()
    first = context.Process(target=_first_half, args=(db.url(), clean, done), daemon=True)
    first.start()
    try:
        assert done.wait(PATIENCE), "le premier programme n'a pas fait sa moitié"
        if not clean:
            first.kill()
        first.join(PATIENCE)
        assert first.exitcode is not None, "le premier programme vit encore"
    finally:
        first.kill()  # sans effet s'il est déjà mort
    if not clean:
        with pytest.raises(LeaseError):  # son bail est encore frais : le suivant attend 30 s de silence
            connector(db)
        with db.engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE tia.connector_leases SET heartbeat_at = clock_timestamp() - interval '31 seconds' "
                    "WHERE terminal_ref = 'term-a'"
                )
            )
    second = connector(db)
    assert second.asks(Q.TRADE) > 0
    assert second.granted(7, Q.TRADE, for_exit=True) == 4
    assert busiest_minute(db, "account:compte-a:TRADE:connector") == 9
