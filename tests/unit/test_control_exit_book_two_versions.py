"""Deux versions du programme sur une même base : une ligne d'un autre compte que celle-ci ne sait pas lire.

La lecture en base déchiffre chaque ligne avant que le carnet ne voie son compte. Une ligne n'est celle d'un autre que
si sa colonne **et** son corps le disent. Les numéros, eux, se vérifient sur toutes les lignes.

La vraie lecture (``PgExitDutyStore``), avec des lignes tenues en mémoire : ce que PostgreSQL rend se prouve dans
``tests/integration/test_pg_exit_journal.py``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy import Engine

from tests.factories import NOW
from tests.unit.test_control_exit_book_late_lines import DUE, ELSEWHERE, FINISHED, HERE, due, opened
from traderia.control.exit_book import ExitEvent
from traderia.control.exit_store_pg import PgExitDutyStore, encode
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit


def row(event: ExitEvent, *, kind: str | None = None, column: str | None = None, **changed: object) -> SimpleNamespace:
    written, body = encode(event)
    data = {name: value for name, value in (json.loads(body) | changed).items() if value is not None}
    return SimpleNamespace(
        seq=0, event_id=event.event_id, account_ref=column or event.account_ref, kind=kind or written, body=data
    )


class Base:
    """Une base qui rend ces lignes, numérotées dans l'ordre ; ``missing`` : un numéro effacé."""

    def __init__(self, *rows: SimpleNamespace, missing: int | None = None) -> None:
        self._head = len(rows)
        for number, one in enumerate(rows, start=1):
            one.seq = number
        self._rows = [one for one in rows if one.seq != missing]

    @contextmanager
    def connect(self) -> Iterator[Base]:
        yield self

    def begin(self) -> nullcontext[None]:
        return nullcontext()

    def execute(self, statement: object, given: Mapping[str, Any] | None = None) -> SimpleNamespace:
        after = int((given or {}).get("after", 0))
        rows = [one for one in self._rows if one.seq > after]
        return SimpleNamespace(scalar_one=lambda: self._head, all=lambda: rows)


def reread(base: Base, account: str = HERE) -> ExitRecovery:
    return ExitRecovery(PgExitDutyStore(cast(Engine, base)), FixedClock(NOW), accounts=frozenset({account}))


def test_the_bench_itself_reads_its_lines() -> None:
    recovery = reread(Base(row(opened(DUE)), row(opened(FINISHED, account=ELSEWHERE))))
    assert recovery.rebuild()
    assert due(recovery) == {DUE}


@pytest.mark.parametrize(
    "newer",
    [
        pytest.param({"reason": "RAISON_D_UNE_AUTRE_VERSION"}, id="raison-inconnue"),
        pytest.param({"kind": "ExitPaused"}, id="nature-inconnue"),
    ],
)
def test_a_line_of_another_account_this_version_cannot_read_holds_nothing_here(newer: dict[str, Any]) -> None:
    rows = row(opened(DUE)), row(opened(FINISHED, account=ELSEWHERE), **newer)
    recovery = reread(Base(*rows))
    assert recovery.rebuild()
    assert due(recovery) == {DUE}
    assert not reread(Base(*rows), ELSEWHERE).rebuild()  # sur son propre compte, elle reste refusée


@pytest.mark.parametrize(
    "base",
    [
        pytest.param(
            Base(row(opened(DUE)), row(opened(5, account=ELSEWHERE)), row(opened(6, account=ELSEWHERE)), missing=2),
            id="numero-efface",
        ),
        pytest.param(Base(row(opened(DUE)), row(opened(FINISHED), column=ELSEWHERE)), id="colonne-d-un-autre"),
        pytest.param(
            Base(row(opened(DUE)), row(opened(FINISHED, account=ELSEWHERE), account_ref=None)), id="corps-sans-compte"
        ),
        pytest.param(
            Base(row(opened(DUE)), row(opened(FINISHED, account=ELSEWHERE), column=HERE, reason="AUTRE_VERSION")),
            id="illisible-dans-notre-colonne",
        ),
    ],
)
def test_a_line_that_could_be_ours_still_refuses_the_whole_book(base: Base) -> None:
    """La règle d'aujourd'hui, inchangée : dans le doute sur le compte d'une ligne, rien ne se devine."""
    recovery = reread(base)
    assert not recovery.rebuild()
    assert due(recovery) is None
