"""Copie de l'arrêt d'urgence : dans quel ordre elle parle à la base, et ce qu'elle n'écrit pas.

La base est un double : il dit l'ordre des demandes, jamais que PostgreSQL les accepte. Cela, les essais
d'intégration le prouvent (``test_pg_kill_switch_copy.py`` et ``test_pg_kill_switch_copy_frozen.py``)."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from tests.kill_switch_copy_support import A, B, StopMachine
from traderia.control.kill_switch_copy_pg import KillSwitchCopy
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.storage.db.records import payload_of

pytestmark = pytest.mark.unit

CLOSE = KillSwitchLevel.CLOSE_ALL_AND_LOCK


class Answer:
    def __init__(self, row: Any) -> None:
        self._row = row

    def scalar_one(self) -> Any:
        return self._row

    def one_or_none(self) -> Any:
        return self._row

    first = one_or_none


class Base:
    """``said`` : pour chaque demande, le numéro de la transaction ouverte (0 : aucune), puis l'instruction."""

    def __init__(self) -> None:
        self.said: list[tuple[int, str]] = []
        self.commands: dict[object, Any] = {}
        self.states: list[str] = []
        self.may_write = True
        self.lock_held_elsewhere = False
        self._open, self._begun = 0, 0

    @contextmanager
    def begin(self) -> Iterator[Base]:
        self._begun += 1
        self._open = self._begun
        try:
            yield self
        finally:
            self._open = 0

    def connect(self) -> Base:
        return self

    def execution_options(self, *, isolation_level: str) -> Base:
        assert isolation_level == "AUTOCOMMIT"
        return self

    def __enter__(self) -> Base:
        return self

    def __exit__(self, *_error: object) -> None:
        return None

    def execute(self, statement: Any, given: Mapping[str, Any] | None = None) -> Answer:
        sql, values = str(statement), dict(given or {})
        self.said.append((self._open, sql))
        if "has_table_privilege" in sql:
            return Answer(self.may_write)
        if "pg_advisory_xact_lock" in sql and self.lock_held_elsewhere:
            raise OperationalError(sql, {}, Exception("attente dépassée"))
        if "INSERT INTO tia.kill_switch_commands" in sql:
            row = SimpleNamespace(payload=values["payload"], payload_sha256=values["sha"])
            self.commands.setdefault(values["id"], row)
        if "FROM tia.kill_switch_commands" in sql:
            return Answer(self.commands.get(values["id"]))
        if "INSERT INTO tia.kill_switch_states" in sql:
            self.states.append(str(values["level"]))
            return Answer(1)
        return Answer(None)

    def times(self, words: str) -> list[int]:
        return [index for index, (_, sql) in enumerate(self.said) if words in sql]


COPIES, LOCKS = "INSERT INTO tia.kill_switch_commands", "pg_advisory_xact_lock"


@pytest.fixture
def base() -> Base:
    return Base()


@pytest.fixture
def machine(tmp_path: Path) -> StopMachine:
    return StopMachine(tmp_path)


def copy_of(base: Base, machine: StopMachine) -> KillSwitchCopy:
    return KillSwitchCopy(cast(Engine, base), machine.switch, (A, B))


def test_the_command_is_written_alone_before_any_lock(base: Base, machine: StopMachine) -> None:
    machine.stop(CLOSE)
    assert copy_of(base, machine).copy() == ()
    [copied], [locked] = base.times(COPIES), base.times(LOCKS)
    assert copied < locked and base.said[copied][0] == 0
    assert base.states == ["CLOSE_ALL_AND_LOCK"]


def test_every_transaction_first_limits_its_own_silence(base: Base, machine: StopMachine) -> None:
    machine.stop(CLOSE)
    copy = copy_of(base, machine)
    assert copy.copy() == () and copy.confirmed(A) is not None
    firsts = {number: sql for number, sql in reversed(base.said) if number}
    assert len(firsts) == 3  # lire les commandes, écrire l'état, confirmer
    assert set(firsts.values()) == {"SET LOCAL idle_in_transaction_session_timeout = 5000"}


def test_a_lock_held_elsewhere_leaves_the_command_confirmed(base: Base, machine: StopMachine) -> None:
    stop, copy = machine.stop(CLOSE), copy_of(base, machine)
    base.lock_held_elsewhere = True
    assert len(copy.copy()) == 1 and base.states == []
    assert copy.confirmed(A) == stop


def test_a_command_already_copied_is_only_read(base: Base, machine: StopMachine) -> None:
    machine.stop(CLOSE)
    copy = copy_of(base, machine)
    assert copy.copy() == copy.copy() == ()
    assert len(base.times(COPIES)) == 1


def test_a_role_that_cannot_write_the_state_writes_nothing(base: Base, machine: StopMachine) -> None:
    machine.stop(CLOSE)
    base.may_write = False
    assert len(copy_of(base, machine).copy()) == 1
    assert (base.commands, base.states, base.times(LOCKS)) == ({}, [], [])


@pytest.mark.parametrize("spoiled", [KillSwitchLevel.PAUSE_ENTRIES, CLOSE])
def test_a_stop_with_another_content_never_holds_the_others(
    base: Base, machine: StopMachine, spoiled: KillSwitchLevel
) -> None:
    first, second = machine.stop(spoiled), machine.stop(CLOSE)
    payload, sha = payload_of(first.model_copy(update={"reason": "autre contenu"}))
    base.commands[first.command_id] = SimpleNamespace(payload=payload, payload_sha256=sha)
    copy = copy_of(base, machine)
    for _ in range(2):  # l'anomalie se redit à chaque passage
        [failure] = copy.copy()
        assert "contenu" in failure
    assert copy.confirmed(A) == second
    assert base.commands[first.command_id].payload == payload  # jamais corrigé
    assert (len(base.times(COPIES)), base.times(LOCKS), base.states) == (1, [], [])


def test_the_stop_that_closes_everything_is_copied_first(base: Base, machine: StopMachine) -> None:
    pause, closing = machine.stop(KillSwitchLevel.PAUSE_ENTRIES), machine.stop(CLOSE)
    assert copy_of(base, machine).copy() == ()
    assert list(base.commands) == [closing.command_id, pause.command_id]


def test_an_unreadable_journal_copies_no_command_and_no_level(base: Base, machine: StopMachine) -> None:
    machine.spoil_journal()
    machine.restart()
    assert len(copy_of(base, machine).copy()) == 2
    assert (base.commands, base.states) == ({}, [])
