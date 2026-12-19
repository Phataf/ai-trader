"""Contrôle des droits de ``tia_ui`` au démarrage de ``traderia api serve``, sur un moteur factice.

Une seule requête, sur le catalogue seulement, compare les droits effectifs de ``tia_ui`` à la liste exacte
(``roles.UI_COLUMN_GRANTS`` et ``roles.UI_VIEW_COLUMNS``), dans les deux sens. Le moindre écart refuse le démarrage ; le
refus nomme les objets et les colonnes, jamais une valeur. Aucune migration, aucun droit accordé. La preuve sur une
vraie base est dans ``tests/integration/test_pg_api_startup_rights.py``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

import pytest
from typer.testing import CliRunner

from traderia.api import startup_rights
from traderia.api.serve import ApiServeRefusedError
from traderia.cli import api as api_cli
from traderia.cli import app as cli
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import roles as r

pytestmark = pytest.mark.unit

runner = CliRunner()


class _Result:
    def __init__(self, value: Any) -> None:
        self._value = value

    def scalar_one(self) -> Any:
        return self._value

    def scalars(self) -> Iterator[Any]:
        return iter(self._value)


class FakeEngine:
    """Rend ``current_user``, puis les écarts du catalogue ; garde chaque requête lue."""

    def __init__(self, user: str, deviations: Sequence[str]) -> None:
        self.user = user
        self.deviations = list(deviations)
        self.statements: list[str] = []
        self.parameters: list[Any] = []

    @contextmanager
    def connect(self) -> Iterator[FakeEngine]:
        yield self

    def execute(self, statement: Any, parameters: Any = None) -> _Result:
        sql = str(statement)
        self.statements.append(sql)
        self.parameters.append(parameters)
        if "current_user" in sql and "pg_class" not in sql:
            return _Result(self.user)
        return _Result(self.deviations)


def test_the_expected_reads_are_exactly_the_role_constants() -> None:
    expected = {
        f"tia.{relation}.{column}"
        for grants in (r.UI_COLUMN_GRANTS, r.UI_VIEW_COLUMNS)
        for relation, columns in grants.items()
        for column in columns
    }
    assert startup_rights.expected_reads() == expected
    for item in expected:
        relation, column = item.rsplit(".", 1)
        assert f"('{relation}', '{column}')" in startup_rights.RIGHTS_SQL


_WRITES = (
    r"\b(GRANT|REVOKE|ALTER|DROP|COPY|VACUUM|LOCK)\b",
    r"\bINSERT\s+INTO\b",
    r"\bDELETE\s+FROM\b",
    r"\bUPDATE\s+\S+\s+SET\b",
    r"\bCREATE\s+(TABLE|VIEW|ROLE|FUNCTION|INDEX|SCHEMA|DATABASE|EXTENSION)\b",
    r"\bDO\s+\$\$",
    r"\bSET\s+(ROLE|SESSION|LOCAL)\b",
    r"\bnextval\b|\bsetval\b|\bpg_terminate_backend\b",
)


def test_the_rights_query_is_one_read_of_the_catalog() -> None:
    sql = startup_rights.RIGHTS_SQL
    assert sql.lstrip().upper().startswith(("WITH", "SELECT"))
    assert ";" not in sql
    for pattern in _WRITES:
        assert re.search(pattern, sql, re.IGNORECASE) is None, pattern
    tables = set(re.findall(r"\bFROM\s+([a-z_.]+)|\bJOIN\s+([a-z_.]+)", sql, re.IGNORECASE))
    read = {name for pair in tables for name in pair if name}
    assert read, "la requête ne lit rien"
    assert {name for name in read if name.startswith(("tia.", "lab.", "public."))} == set()


def test_check_role_accepts_rights_equal_to_the_list() -> None:
    engine = FakeEngine(r.UI_ROLE, [])
    api_cli.check_role(engine, r.UI_ROLE)  # type: ignore[arg-type]
    assert len(engine.statements) == 2
    assert engine.statements[1] == startup_rights.RIGHTS_SQL
    assert engine.parameters[1] == {"role": r.UI_ROLE}


def test_check_role_refuses_and_names_each_deviation() -> None:
    deviations = [
        "lecture manquante tia.account_snapshot_latest.balance",
        "écriture tia.environment.kind:INSERT",
    ]
    with pytest.raises(ApiServeRefusedError) as caught:
        api_cli.check_role(FakeEngine(r.UI_ROLE, deviations), r.UI_ROLE)  # type: ignore[arg-type]
    message = str(caught.value)
    assert message.startswith("droits de tia_ui différents de la liste exacte (2 écarts : ")
    for item in deviations:
        assert item in message
    assert "l'API n'applique aucune migration" in message


def test_a_long_list_of_deviations_is_cut_and_counted() -> None:
    deviations = [f"lecture en trop tia.deals.c{n:02d}" for n in range(12)]
    message = startup_rights.rights_refusal(deviations)
    shown = [item for item in deviations if item in message]
    assert shown == deviations[: startup_rights.SHOWN_DEVIATIONS]
    assert f"et {12 - startup_rights.SHOWN_DEVIATIONS} autres" in message
    assert "12 écarts" in message


def test_another_role_is_refused_before_the_rights_are_read() -> None:
    engine = FakeEngine("tia_exec", [])
    with pytest.raises(ApiServeRefusedError, match="connexion sous 'tia_exec' au lieu de 'tia_ui'"):
        api_cli.check_role(engine, r.UI_ROLE)  # type: ignore[arg-type]
    assert len(engine.statements) == 1


class _Served:
    served = False


def _serve_with(monkeypatch: pytest.MonkeyPatch, engine: FakeEngine) -> tuple[int, str, bool]:
    state = _Served()

    def run_server(_app: Any, _plan: Any) -> None:
        state.served = True

    monkeypatch.setattr(api_cli, "connect", lambda *_args: engine)
    monkeypatch.setattr(api_cli, "check_startup", lambda *_args: EnvironmentKind.OPERATIONAL)
    monkeypatch.setattr(api_cli, "run_server", run_server)
    result = runner.invoke(cli.app, ["api", "serve"])
    return result.exit_code, result.output, state.served


def test_serve_refuses_to_listen_when_the_rights_differ(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = FakeEngine(r.UI_ROLE, ["lecture manquante tia.queue_summary.queue"])
    code, output, served = _serve_with(monkeypatch, engine)
    assert code == 1
    assert "Refus : droits de tia_ui différents de la liste exacte" in output
    assert "lecture manquante tia.queue_summary.queue" in output
    assert not served


def test_serve_listens_when_the_rights_match(monkeypatch: pytest.MonkeyPatch) -> None:
    code, output, served = _serve_with(monkeypatch, FakeEngine(r.UI_ROLE, []))
    assert code == 0, output
    assert served
