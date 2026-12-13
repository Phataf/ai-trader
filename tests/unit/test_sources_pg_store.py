"""Quarantaine PostgreSQL, partie vérifiable sans base : scénarios partagés contre le magasin en mémoire, traduction
des erreurs sans fuite, requêtes, conflits entre collecteurs et lecture fermée en cas d'erreur."""

from __future__ import annotations

import traceback
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from structlog.testing import capture_logs

from tests import quarantine_scenarios as q
from traderia.core.contracts.sources import SourceItem
from traderia.core.ports import FixedClock, SourceReadUnavailableError
from traderia.sources import pg_reader, pg_store
from traderia.sources.adapter import FetchRequest, RawItem
from traderia.sources.budget import SourceBudget
from traderia.sources.fake import FakeSourceAdapter, fake_descriptor
from traderia.sources.manager import CollectAttempt, SourceManager
from traderia.sources.pg_reader import ITEM_COLUMNS, PgQuarantineReader
from traderia.sources.pg_store import PgQuarantineStore, typed_error
from traderia.sources.read import QuarantineReader
from traderia.sources.rights import RightsPolicy
from traderia.sources.store import (
    QuarantineConflictError,
    QuarantineRefusedError,
    QuarantineStore,
    QuarantineUnavailableError,
)
from traderia.storage.db import roles as r

pytestmark = pytest.mark.unit

LEAK = "LEAK-MARKER-3b9e"
T0 = q.FETCHED


@pytest.mark.parametrize("name", sorted(q.SCENARIOS))
def test_the_in_memory_store_follows_the_shared_scenarios(name: str) -> None:
    q.play(QuarantineStore(), q.SCENARIOS[name]())


def test_the_in_memory_reader_checks_every_use() -> None:
    store = QuarantineStore()
    items = q.items_by_denied_use("wire")
    store.put_batch(list(items.values()), T0)
    clock = FixedClock(T0 + timedelta(hours=1))
    q.check_every_use(lambda policy: QuarantineReader(store, policy, clock=clock), items, "wire", T0)


# --- erreurs de la base -----------------------------------------------------------------------------------------------


def database_error(state: str | None, primary: str = LEAK, kind: type = IntegrityError) -> SQLAlchemyError:
    orig = type("FakeDriverError", (Exception,), {})(f"{primary}\nDETAIL: Key (external_ref)=({LEAK})")
    orig.sqlstate = state
    orig.diag = SimpleNamespace(message_primary=primary, message_detail=LEAK)
    error: SQLAlchemyError = kind(f"INSERT {LEAK}", {"body": LEAK}, orig)
    return error


class BrokenEngine:
    def __init__(self, error: SQLAlchemyError) -> None:
        self._error = error

    def begin(self) -> Any:
        raise self._error

    connect = begin


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("23505", QuarantineConflictError),
        ("40P01", QuarantineConflictError),
        ("23514", QuarantineRefusedError),
        ("23503", QuarantineRefusedError),
        ("22P05", QuarantineRefusedError),
        ("55P03", QuarantineUnavailableError),
        ("57014", QuarantineUnavailableError),
        ("42501", QuarantineUnavailableError),
        (None, QuarantineUnavailableError),
        (LEAK, QuarantineUnavailableError),
    ],
)
def test_a_database_error_becomes_a_typed_error_that_says_nothing_of_the_content(
    state: str | None, expected: type[Exception]
) -> None:
    store = PgQuarantineStore(BrokenEngine(database_error(state)))  # type: ignore[arg-type]
    with capture_logs() as logs, pytest.raises((QuarantineRefusedError, QuarantineUnavailableError)) as caught:
        store.put_batch([q.make(LEAK, external_ref=LEAK)], T0)
    error = caught.value
    assert type(error) is expected
    assert error.__cause__ is None and error.__context__ is None  # l'erreur d'origine n'est plus atteignable
    assert LEAK not in "".join(traceback.format_exception(error))
    assert len(logs) == 1 and LEAK not in repr(logs)


def test_only_a_known_rule_name_is_kept_from_a_database_message() -> None:
    known = typed_error(database_error("23514", "quarantaine : règle body refusée"))
    assert "règle body" in str(known)
    forged = typed_error(database_error("23514", f"quarantaine : règle body refusée {LEAK}"))
    assert "règle" not in str(forged) and LEAK not in str(forged)


@pytest.mark.parametrize("read", [lambda s: s.latest_for("wire", LEAK), lambda s: s.contains("wire", LEAK)])
def test_a_failed_reread_is_unavailable_never_absent(read: Callable[[PgQuarantineStore], object]) -> None:
    store = PgQuarantineStore(BrokenEngine(database_error("08006", kind=OperationalError)))  # type: ignore[arg-type]
    with capture_logs() as logs, pytest.raises(QuarantineUnavailableError) as caught:
        read(store)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert LEAK not in str(caught.value) and LEAK not in repr(logs)


def test_the_writer_only_reads_columns_it_may_read() -> None:
    for statement in (pg_store._LATEST, pg_store._CONTAINS):
        assert not [c for c in r.SOURCE_CONTENT_COLUMNS if c in str(statement)]
    parameters = set(pg_store._INSERT.compile().params)
    assert parameters == set(pg_store.row_of(q.make("b")))
    assert parameters | {"chain_id", "recorded_at"} == {*r.SOURCES_WRITER_COLUMNS, *r.SOURCE_CONTENT_COLUMNS}


def test_the_reader_reads_every_contract_field() -> None:
    assert {*ITEM_COLUMNS, "rights", "quarantined", "untrusted"} == set(SourceItem.model_fields)
    assert set(pg_reader._VISIBLE.compile().params) == {"t", "kind", "source_id"}
    assert set(pg_reader._UNMARKED.compile().params) == {"t"}


# --- lecture fermée ---------------------------------------------------------------------------------------------------


class ScriptedEngine:
    """Rend la barrière puis une ligne illisible : le contrat la refuse en citant sa valeur."""

    def __init__(self, row: Any, unmarked: int = 0) -> None:
        self._row = row
        self._unmarked = unmarked

    def connect(self) -> ScriptedEngine:
        return self

    def begin(self) -> ScriptedEngine:
        return self

    def execution_options(self, **_: Any) -> ScriptedEngine:
        return self

    def __enter__(self) -> ScriptedEngine:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, statement: Any, parameters: Any = None) -> Any:
        fence = (None, T0 + timedelta(hours=1))
        return SimpleNamespace(one=lambda: fence, all=lambda: [self._row], scalar_one=lambda: self._unmarked)


def test_a_read_failure_returns_nothing_and_quotes_nothing() -> None:
    policy = RightsPolicy({"wire": fake_descriptor("wire", ["NEWS"])})
    good = q.make("b")
    row = {name: getattr(good, name) for name in ITEM_COLUMNS} | {"rights": good.rights.model_dump_json()}
    healthy = PgQuarantineReader(ScriptedEngine(SimpleNamespace(**row)), policy)  # type: ignore[arg-type]
    assert healthy.visible_items(T0, uses=frozenset({"DISPLAY"})).withheld == (good.item_id,)  # autre source
    corrupted = SimpleNamespace(**(row | {"body": LEAK}))  # empreinte fausse : refusé par le contrat
    broken: Sequence[Any] = (
        ScriptedEngine(corrupted),
        ScriptedEngine(SimpleNamespace(**row), unmarked=1),  # un contenu sans marque : rien n'est prouvé
        BrokenEngine(database_error("08006", kind=OperationalError)),
    )
    for engine in broken:
        with capture_logs() as logs, pytest.raises(SourceReadUnavailableError) as caught:
            PgQuarantineReader(engine, policy).visible_items(T0, uses=frozenset({"DISPLAY"}))
        assert caught.value.__cause__ is None and caught.value.__context__ is None
        assert LEAK not in str(caught.value) and LEAK not in repr(logs)


def test_a_naive_instant_or_no_use_is_refused_before_any_connection() -> None:
    reader = PgQuarantineReader(None, RightsPolicy({}))  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="usage"):
        reader.visible_items(T0, uses=frozenset())
    with pytest.raises(ValueError, match="fuseau"):
        reader.visible_items(datetime(2026, 12, 8), uses=frozenset({"DISPLAY"}))  # noqa: DTZ001 - cas refusé


# --- deux collecteurs sur la même référence ---------------------------------------------------------------------------


class RacedStore(QuarantineStore):
    """Un autre collecteur écrit entre la relecture et l'écriture, ``times`` fois."""

    def __init__(self, times: int) -> None:
        super().__init__()
        self._times = times

    def put_batch(self, items: Sequence[SourceItem], recorded_at: datetime) -> None:
        if self._times:
            self._times -= 1
            head = self.latest_for("wire", "n1")
            rival = (
                q.make("rival", source_id="wire", external_ref="n1")
                if head is None
                else q.following(head, f"rival {head.revision + 1}")
            )
            super().put_batch([rival], recorded_at)
        super().put_batch(items, recorded_at)


def collect(store: Any, raws: Sequence[RawItem]) -> tuple[Any, list[FetchRequest], list[CollectAttempt]]:
    calls: list[FetchRequest] = []
    attempts: list[CollectAttempt] = []

    def script(request: FetchRequest) -> Sequence[RawItem]:
        calls.append(request)
        return raws

    primary = FakeSourceAdapter(fake_descriptor("wire", ["NEWS"], fallbacks=[("NEWS", "backup")]), script)
    backup = FakeSourceAdapter(fake_descriptor("backup", ["NEWS"]), script)
    manager = SourceManager(
        adapters=[primary, backup],
        clock=FixedClock(T0),
        budget=SourceBudget(),
        store=store,
        on_attempt=attempts.append,
    )
    return manager.collect("wire", "NEWS"), calls, attempts


def test_the_loser_of_a_race_rereads_the_chain_without_calling_the_source_again() -> None:
    store = RacedStore(times=1)
    outcome, calls, _ = collect(store, [RawItem(body="mine", external_ref="n1")])
    assert outcome.ok and len(calls) == 1
    (stored,) = outcome.stored
    assert stored.revision == 2  # succède au contenu du gagnant, ne l'écrase pas
    assert [i.body for i in store.visible(T0)] == ["mine"]


def test_the_loser_finds_its_own_content_already_stored() -> None:
    outcome, calls, _ = collect(RacedStore(times=1), [RawItem(body="rival", title="t", external_ref="n1")])
    assert outcome.ok and outcome.stored == () and outcome.duplicates == 1 and len(calls) == 1


def test_two_collectors_of_the_same_unreferenced_content_store_it_once() -> None:
    class RacedWithoutReference(QuarantineStore):
        raced = False

        def put_batch(self, items: Sequence[SourceItem], recorded_at: datetime) -> None:
            if not self.raced:
                self.raced = True
                super().put_batch([q.make("same", title=None, source_id="wire", external_ref=None)], recorded_at)
            super().put_batch(items, recorded_at)

    store = RacedWithoutReference()
    outcome, calls, _ = collect(store, [RawItem(body="same"), RawItem(body="new", external_ref="n1")])
    assert outcome.ok and len(calls) == 1
    assert outcome.duplicates == 1 and [i.body for i in outcome.stored] == ["new"]
    assert sorted(i.body for i in store.visible(T0)) == ["new", "same"]


def test_the_database_store_locks_the_source_before_it_looks_for_the_content() -> None:
    """Ordre des requêtes : verrou, relecture, insertion ; un contenu connu annule la transaction entière."""
    seen: list[str] = []

    class Recorder:
        rolled_back = False

        def connect(self) -> Recorder:
            return self

        def execution_options(self, *, isolation_level: str) -> Recorder:
            assert isolation_level == "READ COMMITTED"
            return self

        def begin(self) -> Recorder:
            return self

        def __enter__(self) -> Recorder:
            return self

        def __exit__(self, kind: object, *_: object) -> None:
            self.rolled_back = self.rolled_back or kind is not None

        def execute(self, statement: Any, parameters: Any) -> Any:
            names = {id(pg_store._LOCK): "lock", id(pg_store._CONTAINS): "look", id(pg_store._INSERT): "insert"}
            seen.append(names[id(statement)])
            known = parameters.get("sha") == SourceItem.digest("t", "known")
            return SimpleNamespace(scalar_one=lambda: known)

    engine = Recorder()
    PgQuarantineStore(engine).put_batch([q.make("new", external_ref=None), q.make("b")], T0)  # type: ignore[arg-type]
    assert seen == ["lock", "look", "insert", "insert"] and not engine.rolled_back
    seen.clear()
    orphaned = q.following(q.make("v1"), "known", external_ref=None)
    PgQuarantineStore(engine).put_batch([orphaned], T0)  # type: ignore[arg-type]
    assert seen == ["lock", "insert"]  # pas un doublon : c'est la base qui juge la succession
    with pytest.raises(QuarantineConflictError) as caught:
        PgQuarantineStore(engine).put_batch([q.make("b"), q.make("known", external_ref=None)], T0)  # type: ignore[arg-type]
    assert engine.rolled_back and caught.value.__cause__ is None


def test_a_second_conflict_stops_without_fallback_and_stores_nothing() -> None:
    store = RacedStore(times=2)
    outcome, calls, _ = collect(store, [RawItem(body="mine", external_ref="n1"), RawItem(body="x", external_ref="n2")])
    assert not outcome.ok and len(calls) == 1
    assert [a.reason for a in outcome.attempts] == ["QUARANTINE_CONFLICT"]
    assert store.latest_for("wire", "n2") is None


def test_an_unavailable_quarantine_is_not_a_source_failure() -> None:
    attempts: list[CollectAttempt] = []

    class Down(QuarantineStore):
        def put_batch(self, items: Sequence[SourceItem], recorded_at: datetime) -> None:
            raise QuarantineUnavailableError("indisponible")

    adapter = FakeSourceAdapter(fake_descriptor("wire", ["NEWS"]), [[RawItem(body="b")]])
    manager = SourceManager(
        adapters=[adapter], clock=FixedClock(T0), budget=SourceBudget(), store=Down(), on_attempt=attempts.append
    )
    with pytest.raises(QuarantineUnavailableError):
        manager.collect("wire", "NEWS")
    assert [a.reason for a in attempts] == ["QUARANTINE_UNAVAILABLE"]


# --- caractère NUL ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "fields",
    [
        {"title": "a\x00b"},
        {"body": "a\x00b"},
        {"external_ref": "a\x00b"},
        {"external_ref": "a\x00b?" + "r" * 400},
        {"url": "https://e.invalid/\x00"},
        {"symbols": ("EUR\x00USD",)},
        {"language": "e\x00n"},
    ],
    ids=lambda f: next(iter(f)),
)
def test_a_nul_character_refuses_the_whole_response(fields: dict[str, Any]) -> None:
    store = QuarantineStore()
    outcome, _, _ = collect(store, [RawItem(body="good", external_ref="n2"), RawItem(**({"body": "b"} | fields))])
    assert not outcome.ok
    assert {a.reason for a in outcome.attempts} == {"SourceMalformedError"}
    assert store.latest_for("wire", "n2") is None and store.latest_for("backup", "n2") is None
