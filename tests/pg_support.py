"""Base PostgreSQL jetable pour les tests (jalon 1.2).

- Poste du propriétaire : **seulement sur demande explicite**, ``TRADERIA_TEST_PG_LOCAL=1`` : conteneur
  ``traderia-pg16`` (``config/storage/database.yaml``), mot de passe d'administration lu dans le coffre
  (``db.traderia``). Sans cette variable, le coffre n'est jamais ouvert et les tests d'intégration sont ignorés, avec
  leur motif. Avec elle, une base injoignable est un échec, jamais un test ignoré.
- CI : PostgreSQL en authentification locale sans mot de passe (``TRADERIA_TEST_PG_TRUST=1``) ; sous Linux, conteneur
  PostgreSQL 16 épinglé (outils ``pg_dump`` du conteneur, ``TRADERIA_TEST_PG_CONTAINER``) ; sous Windows, grappe
  jetable des binaires préinstallés du runner (``TRADERIA_TEST_PG_BINDIR``). ``TRADERIA_TEST_PG_REQUIRED=1``
  transforme une base absente **et tout test d'intégration ignoré** en échec (``tests/conftest.py``) ; seule, elle
  n'ouvre pas la base locale.
- Une seule session de tests à la fois par serveur, tous worktrees confondus : verrou consultatif tenu par le serveur
  pendant toute la session (``claim_server``), pris avant le premier test. S'il est déjà tenu, la session s'arrête
  aussitôt, sans rien créer. Le serveur le rend dès que la connexion tombe, même après un arrêt brutal.
- Chaque session de tests crée une base ``traderia_test_<aléa>``, y applique les migrations, puis la supprime. Les bases
  jetables sont de type ``SIMULATION`` (ADR 0034 § 3) ; ``child(kind=OPERATIONAL)`` sert aux seuls tests qui éprouvent
  le stockage de lignes XM.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.exc import OperationalError

from traderia.core.provenance import EnvironmentKind
from traderia.storage.chained_log import ChainedStream
from traderia.storage.db import migrate
from traderia.storage.db import roles as r
from traderia.storage.db.backup import DockerTools, LocalTools, PgTools
from traderia.storage.db.settings import (
    DatabaseSecretMissingError,
    DatabaseSettings,
    load_database_settings,
    role_password,
    url_for,
)
from traderia.storage.db.streams import PgChainedStream

REPO = Path(__file__).resolve().parents[1]

Streams = Callable[[str], "Path | ChainedStream"]
"""Fabrique de flux chaînés : un nom donne un fichier (jalon 1.1) ou une table PostgreSQL (jalon 1.2)."""


def service_roles() -> tuple[str, ...]:
    """Tous les rôles de service : ``roles.ALL_SERVICE_ROLES`` dès qu'il existe (rôles créés après la 0001, comme
    ``tia_models`` du chantier 3, hors de ``SERVICE_ROLES`` figé), sinon ``roles.SERVICE_ROLES``. Une seule source pour
    les matrices de droits des tests : un rôle ajouté plus tard y entre sans retouche."""
    return tuple(getattr(r, "ALL_SERVICE_ROLES", r.SERVICE_ROLES))


LOCAL_OPT_IN = "TRADERIA_TEST_PG_LOCAL"
NOT_REQUESTED = f"PostgreSQL de test non demandé : {LOCAL_OPT_IN}=1 pour la base locale, sur créneau accordé"


def _flag(name: str) -> bool:
    return os.environ.get(name) == "1"


def _must_run() -> bool:
    """Base exigée (CI) ou demandée explicitement : son absence est un échec, jamais un test ignoré."""
    return _flag("TRADERIA_TEST_PG_REQUIRED") or _flag(LOCAL_OPT_IN)


def _admin() -> tuple[DatabaseSettings, str | None] | None:
    """Serveur de test et mot de passe ; ``None`` si aucun serveur n'est demandé. Le coffre ne s'ouvre que pour
    ``TRADERIA_TEST_PG_LOCAL=1`` ; ses erreurs remontent telles quelles."""
    if _flag("TRADERIA_TEST_PG_TRUST"):
        settings = DatabaseSettings(
            host=os.environ.get("TRADERIA_TEST_PG_HOST", "127.0.0.1"),
            port=int(os.environ.get("TRADERIA_TEST_PG_PORT", "5432")),
            admin_role=os.environ.get("TRADERIA_TEST_PG_USER", "postgres"),
            sslmode="disable",
        )
        return settings, None
    if not _flag(LOCAL_OPT_IN):
        return None
    from traderia.vault import open_secret_store  # noqa: PLC0415 - poste du propriétaire seulement

    settings = load_database_settings(REPO / "config" / "storage" / "database.yaml")
    return settings, role_password(open_secret_store("auto", REPO / "vault")[1], settings.admin_role)


# --- une seule session de tests par serveur ---------------------------------------------------------------------------

SESSION_LOCK = "traderia:test-session"
_APPLICATION_PREFIX = "traderia-tests "


class ServerBusyError(Exception):
    """Une autre session de tests tient le serveur. Le message nomme son worktree et son processus, rien d'autre."""


class ServerClaim:
    """Verrou consultatif de session, pris sur la base ``postgres`` : commun à tous les worktrees, rendu par le serveur
    avec la connexion. Aucune attente : déjà tenu = ``ServerBusyError``."""

    def __init__(self, server: Engine, key: str = SESSION_LOCK) -> None:
        self._engine = server
        self._connection: Connection | None = server.connect()
        try:
            name = f"{_APPLICATION_PREFIX}{REPO.name} pid={os.getpid()}"[:63]
            self._connection.execute(text("SELECT set_config('application_name', :name, false)"), {"name": name})
            taken = self._connection.execute(
                text("SELECT pg_try_advisory_lock(hashtextextended(:key, 0))"), {"key": key}
            ).scalar_one()
            if not taken:
                raise ServerBusyError(
                    f"une autre session de tests PostgreSQL est en cours ({self._holder(key)}) : arrêt immédiat, rien "
                    "n'a été créé ; attendre son annonce de libération"
                )
        except BaseException:
            self.close()
            raise

    def _holder(self, key: str) -> str:
        assert self._connection is not None
        name = self._connection.execute(
            text(
                "SELECT a.application_name FROM pg_locks AS l JOIN pg_stat_activity AS a USING (pid) "
                "WHERE l.locktype = 'advisory' AND l.granted AND l.objsubid = 1 "
                "AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
                "AND ((l.classid::bigint << 32) | l.objid::bigint) = hashtextextended(:key, 0)"
            ),
            {"key": key},
        ).scalar()
        return str(name).removeprefix(_APPLICATION_PREFIX) if name else "détenteur inconnu"

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None
            self._engine.dispose()


_held: list[ServerClaim] = []  # zéro ou un verrou : celui de cette session


def claim_server() -> None:
    """Prend le verrou du serveur de test, une fois par session. Sans serveur demandé : rien. Secret absent ou serveur
    injoignable : ``pg_db`` tranche, test par test."""
    if _held:
        return
    try:
        admin = _admin()
    except DatabaseSecretMissingError:
        return
    if admin is None:
        return
    settings, password = admin
    server = create_engine(
        url_for(settings, settings.admin_role, password, database="postgres"),
        isolation_level="AUTOCOMMIT",
        hide_parameters=True,
        pool_size=1,
        max_overflow=0,
    )
    try:
        _held.append(ServerClaim(server))
    except OperationalError:
        server.dispose()


def release_server() -> None:
    while _held:
        _held.pop().close()


@dataclass
class PgTestDatabase:
    settings: DatabaseSettings
    password: str | None
    name: str
    engine: Engine
    _roles: dict[str, Engine] = field(default_factory=dict)

    def url(self, role: str | None = None) -> Any:
        return url_for(self.settings, role or self.settings.admin_role, self.password, database=self.name)

    def as_role(self, role: str) -> Engine:
        """Moteur connecté en administrateur puis ``SET ROLE`` : les droits, la sécurité au niveau des lignes et
        ``current_user`` sont ceux du rôle de service, sans mot de passe de service dans les tests."""
        if role not in self._roles:
            engine = create_engine(self.url(), hide_parameters=True, pool_pre_ping=True)

            @event.listens_for(engine, "connect")
            def _set_role(dbapi_connection: Any, _record: Any) -> None:
                with dbapi_connection.cursor() as cursor:
                    cursor.execute(f"SET ROLE {role}")
                dbapi_connection.commit()

            self._roles[role] = engine
        return self._roles[role]

    @contextmanager
    def scratch(self) -> Iterator[Engine]:
        """Seconde base jetable, vide, pour les essais de migration (montée, descente, remontée)."""
        server = create_engine(self.url_for_database("postgres"), isolation_level="AUTOCOMMIT", hide_parameters=True)
        name = "traderia_test_" + uuid.uuid4().hex[:10]
        with server.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        engine = create_engine(self.url_for_database(name), hide_parameters=True)
        try:
            yield engine
        finally:
            engine.dispose()
            with server.connect() as connection:
                connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
            server.dispose()

    @contextmanager
    def child(self, kind: EnvironmentKind = EnvironmentKind.SIMULATION) -> Iterator[PgTestDatabase]:
        """Base jetable **migrée** et isolée des autres tests (sauvegarde, restauration, falsification), de type
        ``SIMULATION`` par défaut."""
        name = "traderia_test_" + uuid.uuid4().hex[:10]
        server = self.server()
        try:
            with server.connect() as connection:
                connection.execute(text(f'CREATE DATABASE "{name}"'))
        finally:
            server.dispose()
        engine = create_engine(self.url_for_database(name), hide_parameters=True, pool_pre_ping=True)
        database = PgTestDatabase(self.settings, self.password, name, engine)
        try:
            migrate.upgrade(engine, environment_kind=kind)
            yield database
        finally:
            database.dispose()
            self.drop_database(name)

    def server(self) -> Engine:
        """Moteur d'administration en mode AUTOCOMMIT sur la base ``postgres`` (création, suppression de bases)."""
        return create_engine(self.url_for_database("postgres"), isolation_level="AUTOCOMMIT", hide_parameters=True)

    def drop_database(self, name: str) -> None:
        server = self.server()
        try:
            with server.connect() as connection:
                connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        finally:
            server.dispose()

    def tools(self) -> PgTools:
        """Outils pg_dump et pg_restore : ceux du conteneur PostgreSQL 16 (poste du propriétaire, CI Linux), sinon ceux
        du système (CI Windows, ``TRADERIA_TEST_PG_BINDIR``)."""
        container = os.environ.get("TRADERIA_TEST_PG_CONTAINER")
        if container:
            return DockerTools(container, self.settings.admin_role)
        if os.environ.get("TRADERIA_TEST_PG_TRUST") == "1":
            bindir = os.environ.get("TRADERIA_TEST_PG_BINDIR")
            return LocalTools(
                self.settings.host,
                self.settings.port,
                self.settings.admin_role,
                self.password,
                Path(bindir) if bindir else None,
            )
        return DockerTools(self.settings.container_name, self.settings.admin_role)

    def url_for_database(self, database: str) -> Any:
        return url_for(self.settings, self.settings.admin_role, self.password, database=database)

    def dispose(self) -> None:
        for engine in self._roles.values():
            engine.dispose()
        self.engine.dispose()


@pytest.fixture(scope="session")
def pg_db() -> Iterator[PgTestDatabase]:
    required = _must_run()
    admin = _admin()
    if admin is None:
        if required:
            pytest.fail(f"PostgreSQL exigé (TRADERIA_TEST_PG_REQUIRED=1) sans serveur désigné. {NOT_REQUESTED}")
        pytest.skip(NOT_REQUESTED)
    settings, password = admin
    claim_server()  # déjà pris en début de session (tests/conftest.py) ; ici, second rempart
    server = create_engine(
        url_for(settings, settings.admin_role, password, database="postgres"),
        isolation_level="AUTOCOMMIT",
        hide_parameters=True,
    )
    name = "traderia_test_" + uuid.uuid4().hex[:10]
    try:
        with server.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
    except OperationalError:
        server.dispose()
        if required:
            raise
        pytest.skip("PostgreSQL de test injoignable")
    engine = create_engine(
        url_for(settings, settings.admin_role, password, database=name), hide_parameters=True, pool_pre_ping=True
    )
    migrate.upgrade(engine, environment_kind=EnvironmentKind.SIMULATION)
    database = PgTestDatabase(settings, password, name, engine)
    try:
        yield database
    finally:
        database.dispose()
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        server.dispose()


_TABLE_BY_KIND = {"audit": "audit_events", "consumption": "loss_budget_journal", "checkpoints": "checkpoint_log"}


@pytest.fixture(params=["file", pytest.param("pg", marks=pytest.mark.integration)])
def streams(request: pytest.FixtureRequest, tmp_path: Path) -> Streams:
    """Fabrique de flux chaînés : fichier (jalon 1.1) ou table PostgreSQL (jalon 1.2). Un même nom rend le même flux
    pendant le test (redémarrage simulé) ; la table dépend du nom (audit, consommation, sinon registre)."""
    made: dict[str, Path | ChainedStream] = {}
    unique = uuid.uuid4().hex[:12]

    if request.param == "file":

        def file_stream(name: str) -> Path | ChainedStream:
            return made.setdefault(name, tmp_path / f"{name}.jsonl")

        return file_stream

    database: PgTestDatabase = request.getfixturevalue("pg_db")
    role = "tia_control"

    def pg_stream(name: str) -> Path | ChainedStream:
        kind = name.split("-", 1)[0]
        table = _TABLE_BY_KIND.get(kind, "document_registry")
        return made.setdefault(name, PgChainedStream(database.as_role(role), table, f"t{unique}.{name}"))

    return pg_stream
