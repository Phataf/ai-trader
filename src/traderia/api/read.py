"""Lecture de la base pour l'API, sous le rôle ``tia_ui`` et dans des transactions ``READ ONLY`` (jalon 4.2).

La lecture seule est prouvée deux fois : le rôle ``tia_ui`` n'a que ``SELECT``, colonne par colonne, sur les dix objets
lus ici (``roles.UI_COLUMN_GRANTS`` et ``roles.UI_VIEW_COLUMNS``), et chaque transaction est ouverte ``READ ONLY`` avec
un délai maximal par requête. Une écriture tentée par ce code serait refusée par PostgreSQL même si le rôle avait un
droit de trop. L'isolation ``REPEATABLE READ`` donne un seul instantané à toute la lecture : un ajout entre le
compte d'une chaîne et la lecture de ses lignes ne la fait pas paraître rompue.

Les colonnes lues sont nommées une à une : jamais ``login`` ni ``server`` (``tia.deals`` en contient ; ce module ne
lit pas cette table), jamais le texte libre ``detail`` des services, jamais le contenu d'un message de file. Les
photographies de compte se lisent par la vue ``tia.account_snapshot_latest``, réduite en base aux champs affichables, et
le registre des documents par ``tia.document_registry_redacted``, qui retient tout corps inattendu.

Erreurs : une table ou une vue absente devient ``NotDeployedError`` ; un droit refusé, une base injoignable ou toute
autre erreur de base devient ``ReadUnavailableError``. Le texte de l'erreur PostgreSQL n'est jamais propagé : il
peut citer des valeurs. Seuls la classe et le code SQLSTATE sont gardés, pour le journal.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Final, Literal, Protocol

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

STATEMENT_TIMEOUT_MS: Final = 3_000
CHAIN_TABLES: Final = ("audit_events", "document_registry", "loss_budget_journal", "checkpoint_log")
ChainTable = Literal["audit_events", "document_registry", "loss_budget_journal", "checkpoint_log"]
# Relation lue pour chaque journal : le registre des documents passe par sa vue expurgée.
CHAIN_RELATIONS: Final[Mapping[ChainTable, str]] = {
    "audit_events": "audit_events",
    "document_registry": "document_registry_redacted",
    "loss_budget_journal": "loss_budget_journal",
    "checkpoint_log": "checkpoint_log",
}
# Au-delà, un flux n'est pas recalculé à chaque requête : il est déclaré « trop long », jamais « vérifié ».
CHAIN_VERIFY_MAX_RECORDS: Final = 20_000

# Requêtes des journaux chaînés : ``table`` vient de ``CHAIN_RELATIONS`` (liste fermée), jamais d'une entrée.
_HEADS: Final = (
    "SELECT stream, count(*) AS n, max(recorded_at) AS head FROM tia.{table} GROUP BY stream ORDER BY stream"
)
_RECORDS: Final = "SELECT seq, prev_hash, hash, body_json, recorded_at FROM tia.{table} WHERE stream = :s ORDER BY seq"
_UNDEFINED: Final = frozenset({"42P01", "42703", "3F000", "42883"})  # table, colonne, schéma, fonction absents


class ReadError(Exception):
    """Erreur de lecture, sans le texte de l'erreur d'origine."""

    def __init__(self, kind: str, sqlstate: str | None = None) -> None:
        super().__init__(kind)
        self.kind = kind
        self.sqlstate = sqlstate


class NotDeployedError(ReadError):
    """L'objet lu n'existe pas (migration non appliquée, vue non déployée)."""


class ReadUnavailableError(ReadError):
    """La lecture a échoué : base injoignable, droit refusé, délai dépassé, autre erreur."""


@dataclass(frozen=True, slots=True)
class EnvironmentRow:
    kind: str
    declared_at: datetime


@dataclass(frozen=True, slots=True)
class ServiceRow:
    service: str
    status: str
    heartbeat_at: datetime
    version: int


@dataclass(frozen=True, slots=True)
class ChainRow:
    seq: int
    prev_hash: str
    hash: str
    body_json: str | None  # None : corps retenu par la vue du registre
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class ChainStream:
    table: ChainTable
    stream: str
    count: int
    rows: tuple[ChainRow, ...] | None  # None : flux trop long, non chargé
    head_recorded_at: datetime | None


@dataclass(frozen=True, slots=True)
class KillSwitchRow:
    level: str
    since: datetime
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class QueueRow:
    queue: str
    status: str
    messages: int
    oldest_created_at: datetime | None
    oldest_available_at: datetime | None
    earliest_lease_until: datetime | None
    max_attempts_seen: int | None


@dataclass(frozen=True, slots=True)
class SnapshotRow:
    """Ligne de ``tia.account_snapshot_latest`` ; ``None`` : champ absent ou inattendu dans la photographie."""

    account_ref: str
    captured_at: datetime
    data_origin: str
    balance: Decimal | None
    equity: Decimal | None
    margin: Decimal | None
    free_margin: Decimal | None
    currency: str | None
    margin_mode: str | None
    terminal_connected: bool | None
    trade_allowed: bool | None
    open_positions: int | None
    server_time: datetime | None


@dataclass(frozen=True, slots=True)
class ClockRow:
    account_ref: str
    measured_at: datetime
    offset_seconds: int


class ReadRepository(Protocol):
    """Lectures brutes de la base. Chaque méthode lève ``NotDeployedError`` ou ``ReadUnavailableError``."""

    def environment(self) -> EnvironmentRow | None: ...

    def services(self) -> Sequence[ServiceRow]: ...

    def chains(self) -> Sequence[ChainStream]: ...

    def kill_switch(self) -> KillSwitchRow | None: ...

    def queue_summary(self) -> Sequence[QueueRow]: ...

    def latest_snapshots(self) -> Sequence[SnapshotRow]: ...

    def latest_clocks(self) -> Sequence[ClockRow]: ...


def _translate(exc: SQLAlchemyError) -> ReadError:
    sqlstate = None
    if isinstance(exc, DBAPIError) and exc.orig is not None:
        sqlstate = getattr(exc.orig, "sqlstate", None)
    if sqlstate in _UNDEFINED:
        return NotDeployedError("not_deployed", sqlstate)
    return ReadUnavailableError(type(exc).__name__, sqlstate)


class PgReadRepository:
    """Lecture PostgreSQL. ``engine`` doit se connecter sous ``tia_ui`` (vérifié par ``traderia api serve``)."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @contextmanager
    def _read_only(self) -> Iterator[Connection]:
        try:
            with self._engine.connect() as connection, connection.begin():
                connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                connection.execute(text(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}"))
                yield connection
        except SQLAlchemyError as exc:
            raise _translate(exc) from None

    def _run[T](self, work: Callable[[Connection], T]) -> T:
        with self._read_only() as connection:
            return work(connection)

    def environment(self) -> EnvironmentRow | None:
        def work(c: Connection) -> EnvironmentRow | None:
            row = c.execute(text("SELECT kind, declared_at FROM tia.environment")).one_or_none()
            return None if row is None else EnvironmentRow(kind=str(row.kind), declared_at=row.declared_at)

        return self._run(work)

    def services(self) -> Sequence[ServiceRow]:
        def work(c: Connection) -> list[ServiceRow]:
            rows = c.execute(text("SELECT service, status, heartbeat_at, version FROM tia.service_states"))
            return [
                ServiceRow(
                    service=str(r.service), status=str(r.status), heartbeat_at=r.heartbeat_at, version=int(r.version)
                )
                for r in rows
            ]

        return self._run(work)

    def chains(self) -> Sequence[ChainStream]:
        def work(c: Connection) -> list[ChainStream]:
            out: list[ChainStream] = []
            for table in CHAIN_TABLES:
                relation = CHAIN_RELATIONS[table]
                heads = c.execute(text(_HEADS.format(table=relation))).all()
                for head in heads:
                    count = int(head.n)
                    rows: tuple[ChainRow, ...] | None = None
                    if count <= CHAIN_VERIFY_MAX_RECORDS:
                        rows = tuple(
                            ChainRow(int(r.seq), str(r.prev_hash), str(r.hash), r.body_json, r.recorded_at)
                            for r in c.execute(
                                text(_RECORDS.format(table=relation)),
                                {"s": head.stream},
                            )
                        )
                    out.append(ChainStream(table, str(head.stream), count, rows, head.head))
            return out

        return self._run(work)

    def kill_switch(self) -> KillSwitchRow | None:
        def work(c: Connection) -> KillSwitchRow | None:
            row = c.execute(
                text("SELECT level, since, recorded_at FROM tia.kill_switch_states ORDER BY state_seq DESC LIMIT 1")
            ).one_or_none()
            return None if row is None else KillSwitchRow(str(row.level), row.since, row.recorded_at)

        return self._run(work)

    def queue_summary(self) -> Sequence[QueueRow]:
        def work(c: Connection) -> list[QueueRow]:
            rows = c.execute(
                text(
                    "SELECT queue, status, messages, oldest_created_at, oldest_available_at, earliest_lease_until, "
                    "max_attempts_seen FROM tia.queue_summary"
                )
            )
            return [
                QueueRow(
                    str(r.queue),
                    str(r.status),
                    int(r.messages),
                    r.oldest_created_at,
                    r.oldest_available_at,
                    r.earliest_lease_until,
                    None if r.max_attempts_seen is None else int(r.max_attempts_seen),
                )
                for r in rows
            ]

        return self._run(work)

    def latest_snapshots(self) -> Sequence[SnapshotRow]:
        def work(c: Connection) -> list[SnapshotRow]:
            rows = c.execute(
                text(
                    "SELECT account_ref, captured_at, data_origin, balance, equity, margin, free_margin, currency, "
                    "margin_mode, terminal_connected, trade_allowed, open_positions, server_time "
                    "FROM tia.account_snapshot_latest ORDER BY account_ref"
                )
            )
            return [SnapshotRow(**row) for row in rows.mappings()]

        return self._run(work)

    def latest_clocks(self) -> Sequence[ClockRow]:
        def work(c: Connection) -> list[ClockRow]:
            rows = c.execute(
                text(
                    "SELECT DISTINCT ON (account_ref) account_ref, measured_at_utc, offset_seconds "
                    "FROM tia.server_clock ORDER BY account_ref, measured_at_utc DESC"
                )
            )
            return [ClockRow(str(r.account_ref), r.measured_at_utc, int(r.offset_seconds)) for r in rows]

        return self._run(work)


__all__ = [
    "CHAIN_RELATIONS",
    "CHAIN_TABLES",
    "CHAIN_VERIFY_MAX_RECORDS",
    "STATEMENT_TIMEOUT_MS",
    "ChainRow",
    "ChainStream",
    "ClockRow",
    "EnvironmentRow",
    "KillSwitchRow",
    "NotDeployedError",
    "PgReadRepository",
    "QueueRow",
    "ReadError",
    "ReadRepository",
    "ReadUnavailableError",
    "ServiceRow",
    "SnapshotRow",
]
