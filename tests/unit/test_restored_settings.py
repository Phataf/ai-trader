"""Réglages attachés à une base : lus dans la copie, posés sous le nouveau nom, avant les données.

Aucune base ici : le serveur et les outils sont des doubles. La preuve sur PostgreSQL est dans
``tests/integration/test_pg_restored_settings.py``.
"""

from __future__ import annotations

import hashlib
import json
from contextlib import nullcontext
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from traderia.storage.db.backup import BackupError, restore

pytestmark = pytest.mark.unit

NEW = "traderia_neuve"
HEADER = "--\n-- Name: traderia; Type: DATABASE PROPERTIES; Schema: -; Owner: postgres\n--\n\n"
BEFORE = "SET client_encoding = 'UTF8';\n\nCREATE DATABASE traderia;\n\n\\connect traderia\n\n"
AFTER = """

--
-- Name: tia; Type: SCHEMA; Schema: -; Owner: tia_owner
--

CREATE SCHEMA tia;

--
-- Name: f(); Type: FUNCTION; Schema: tia; Owner: tia_owner
--

CREATE FUNCTION tia.f() RETURNS void LANGUAGE plpgsql AS $$ BEGIN
ALTER ROLE tia_ui IN DATABASE traderia SET statement_timeout TO '1s';
END $$;
"""


class Bench:
    """Le serveur et les outils : ce qu'ils ont reçu, dans l'ordre."""

    def __init__(self, folder: Path, properties: str | None) -> None:
        self.done: list[str] = []
        self.script = BEFORE + (HEADER + properties if properties is not None else "") + AFTER
        self.refused: str | None = None
        self.manifest = folder / "copie.manifest.json"
        dump = folder / "copie.dump"
        dump.write_bytes(b"copie")
        body = {
            "format": "traderia.pg-backup.v1",
            "dump": dump.name,
            "sha256": hashlib.sha256(b"copie").hexdigest(),
        }
        self.manifest.write_text(json.dumps(body), encoding="utf-8")

    # --- moteur d'administration ---

    def connect(self) -> Any:
        return nullcontext(self)

    def execute(self, statement: object, _parameters: object = None) -> Bench:
        return self.exec_driver_sql(str(statement))

    def exec_driver_sql(self, statement: str, **_options: object) -> Bench:
        if self.refused is not None and self.refused in statement:
            raise OperationalError(statement, None, Exception("refus fictif"))
        if not statement.startswith("SELECT"):
            self.done.append(statement)
        return self

    def first(self) -> None:
        return None

    # --- outils ---

    def dump(self, database: str, target: Path) -> None:
        raise AssertionError("aucune sauvegarde ici")

    def restore(self, database: str, source: Path) -> None:
        assert source.name == "copie.dump"
        self.done.append(f"données dans {database}")

    def describe(self, source: Path) -> str:
        assert source.name == "copie.dump"
        return self.script

    def run(self) -> list[str]:
        restore(self, self.manifest, admin=cast(Engine, self), into=NEW)
        return self.done


def test_the_settings_are_set_under_the_new_name_before_the_data(tmp_path: Path) -> None:
    bench = Bench(
        tmp_path,
        "ALTER DATABASE traderia SET idle_in_transaction_session_timeout TO '60s';\n"
        "ALTER ROLE tia_ui IN DATABASE traderia SET default_transaction_read_only TO 'on';\n"
        "ALTER ROLE \"Un-rôle\" IN DATABASE traderia SET application_name TO 'it''s 100 % kept; yes';\n"
        "ALTER ROLE tia_lab IN DATABASE \"traderia\" SET search_path TO 'tia', 'public';\n",
    )
    assert bench.run() == [
        f'CREATE DATABASE "{NEW}"',
        f"ALTER DATABASE \"{NEW}\" SET idle_in_transaction_session_timeout TO '60s'",
        f"ALTER ROLE tia_ui IN DATABASE \"{NEW}\" SET default_transaction_read_only TO 'on'",
        f"ALTER ROLE \"Un-rôle\" IN DATABASE \"{NEW}\" SET application_name TO 'it''s 100 % kept; yes'",
        f"ALTER ROLE tia_lab IN DATABASE \"{NEW}\" SET search_path TO 'tia', 'public'",
        f"données dans {NEW}",
    ]


def test_a_copy_without_any_setting_is_restored_as_before(tmp_path: Path) -> None:
    """Le texte d'une fonction qui ressemble à un réglage n'en est pas un."""
    assert Bench(tmp_path, None).run() == [f'CREATE DATABASE "{NEW}"', f"données dans {NEW}"]


@pytest.mark.parametrize(
    "line",
    [
        "ALTER DATABASE traderia CONNECTION LIMIT = 7;",
        "ALTER ROLE tia_ui IN DATABASE traderia SET statement_timeout TO 10;",
        "ALTER ROLE tia_ui IN DATABASE traderia SET statement_timeout TO '10s'; DROP DATABASE autre;",
        "ALTER ROLE tia_ui IN DATABASE traderia SET application_name TO 'coupé",
    ],
    ids=["limit", "number", "second-statement", "cut"],
)
def test_a_line_the_program_does_not_know_refuses_before_any_database_exists(tmp_path: Path, line: str) -> None:
    bench = Bench(tmp_path, f"ALTER ROLE tia_ui IN DATABASE traderia SET statement_timeout TO '10s';\n{line}\n")
    with pytest.raises(BackupError, match="non compris"):
        bench.run()
    assert bench.done == []


def test_a_setting_the_server_refuses_leaves_an_empty_database(tmp_path: Path) -> None:
    """Par exemple un rôle qui manque sur un serveur neuf : aucune donnée n'arrive sans sa protection."""
    bench = Bench(tmp_path, "ALTER ROLE tia_ui IN DATABASE traderia SET statement_timeout TO '10s';\n")
    bench.refused = "ALTER ROLE"
    with pytest.raises(BackupError, match="reste vide"):
        bench.run()
    assert bench.done == [f'CREATE DATABASE "{NEW}"']
