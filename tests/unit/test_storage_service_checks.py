"""Les deux contrôles de la base au démarrage du service XM : sa version, puis les limites de durée relues là où le
serveur les applique (ADR 0058, § 7, étape 4). Sur un vrai serveur : ``tests/integration/test_pg_xm_start.py``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from datetime import timedelta
from functools import partial
from typing import Any, NoReturn, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from traderia.storage.db.migrate import head_revision
from traderia.storage.db.simulation import (
    LONGEST_IDLE,
    LONGEST_WAITS,
    SERVICE_LIMITS,
    SimulationDatabaseRefusedError,
    require_code_version,
    require_service_limits,
    reread_limits,
)

pytestmark = pytest.mark.unit

NO_ENGINE = cast(Engine, object())  # jamais interrogé : la lecture est donnée
IDLE = "idle_in_transaction_session_timeout"
ROLE = "tia_control"
LONGEST = reread_limits(ROLE)
require_limits = partial(require_service_limits, longest=LONGEST)


def refused(check: Callable[..., None], read: Callable[[Engine], Any]) -> tuple[str, ...]:
    with pytest.raises(SimulationDatabaseRefusedError) as error:
        check(NO_ENGINE, read=read)
    return error.value.refusals


def shown(**over: timedelta) -> Callable[[Engine], Mapping[str, timedelta]]:
    return lambda _engine: {**LONGEST, **over}


def test_the_longest_waits_are_those_given_to_the_connections() -> None:
    """Les deux se donnent à la connexion en texte ; relues, elles se comparent en durée. Une seule changée, et le
    service refuserait toujours, ou accepterait trop."""
    given = {
        name: timedelta(seconds=int(seconds)) for name, seconds in re.findall(r"-c (\w+)=(\d+)s\b", SERVICE_LIMITS)
    }
    assert given == LONGEST_WAITS and len(given) == SERVICE_LIMITS.count("-c ")


@pytest.mark.parametrize("role", LONGEST_IDLE)
def test_each_role_rereads_its_own_idle_limit(role: str) -> None:
    assert reread_limits(role) == {**LONGEST_WAITS, IDLE: LONGEST_IDLE[role]}


def test_the_writer_of_the_orders_keeps_the_shorter_limit() -> None:
    assert {role: limit.total_seconds() for role, limit in LONGEST_IDLE.items()} == {"tia_exec": 5, "tia_control": 60}


def test_the_exact_limits_and_shorter_ones_are_accepted() -> None:
    require_limits(NO_ENGINE, read=shown())
    require_limits(NO_ENGINE, read=shown(lock_timeout=timedelta(milliseconds=1)))
    require_limits(NO_ENGINE, read=shown(**{IDLE: timedelta(milliseconds=1)}))


@pytest.mark.parametrize("name", LONGEST)
@pytest.mark.parametrize("found", ["absente", "trop-longue"])
def test_a_missing_or_longer_limit_refuses_and_is_named(name: str, found: str) -> None:
    """Zéro veut dire, pour PostgreSQL : attendre sans fin. Une ligne occupée, ou une transaction oubliée,
    retiendrait toutes les fermetures."""
    value = timedelta(0) if found == "absente" else LONGEST[name] + timedelta(milliseconds=1)
    [reason] = refused(require_limits, shown(**{name: value}))
    assert name in reason


@pytest.mark.parametrize("name", LONGEST)
def test_a_limit_that_the_server_does_not_show_refuses(name: str) -> None:
    others = {other: limit for other, limit in LONGEST.items() if other != name}
    [reason] = refused(require_limits, lambda _engine: others)
    assert name in reason


def test_the_waits_alone_can_be_asked_for() -> None:
    """L'écran d'un refus lit la base même quand la limite des transactions inactives y manque."""
    without = {**LONGEST_WAITS, IDLE: timedelta(0)}
    require_service_limits(NO_ENGINE, longest=LONGEST_WAITS, read=lambda _engine: without)
    [reason] = refused(require_limits, lambda _engine: without)
    assert IDLE in reason


def test_only_the_version_of_the_code_is_accepted() -> None:
    require_code_version(NO_ENGINE, read=lambda _engine: head_revision())


@pytest.mark.parametrize("found", [None, "0001"], ids=["aucune", "ancienne"])
def test_another_version_refuses_without_saying_it(found: str | None) -> None:
    [reason] = refused(require_code_version, lambda _engine: found)
    assert "révision" in reason and "0001" not in reason


@pytest.mark.parametrize("check", [require_limits, require_code_version])
def test_a_base_that_does_not_answer_refuses(check: Callable[..., None]) -> None:
    def silent(_engine: Engine) -> NoReturn:
        raise OperationalError("SELECT 1", {}, Exception("texte qui ne se dit pas"))

    [reason] = refused(check, silent)
    assert reason == "lecture impossible (OperationalError)"
