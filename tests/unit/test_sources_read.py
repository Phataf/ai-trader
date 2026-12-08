"""Port de lecture des sources : un droit absent, une source non active ou une lecture trop récente ne servent rien."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from traderia.core.contracts.sources import LicenceRights, SourceDescriptor
from traderia.core.ports import (
    DECISION_USES,
    VISIBILITY_MARGIN,
    FixedClock,
    LiveReadTooRecentError,
    SourceReadPort,
)
from traderia.sources.adapter import RawItem
from traderia.sources.budget import SourceBudget
from traderia.sources.fake import FAKE_RIGHTS, FakeSourceAdapter, fake_descriptor
from traderia.sources.manager import SourceManager
from traderia.sources.read import QuarantineReader
from traderia.sources.rights import RightsPolicy
from traderia.sources.store import QuarantineStore

T0 = datetime(2026, 12, 8, 12, tzinfo=UTC)
LATER = T0 + timedelta(hours=1)
NEWS = (RawItem(title="Fed holds rates", body="The Fed kept rates unchanged.", external_ref="n1"),)


def _collect(store: QuarantineStore, source_id: str = "wire") -> None:
    clock = FixedClock(T0)
    adapter = FakeSourceAdapter(fake_descriptor(source_id, ["NEWS"]), [NEWS])
    SourceManager(adapters=[adapter], clock=clock, budget=SourceBudget(), store=store).collect(source_id, "NEWS")


def _reader(store: QuarantineStore, *descriptors: SourceDescriptor) -> QuarantineReader:
    policy = RightsPolicy({d.source_id: d for d in descriptors})
    return QuarantineReader(store, policy, clock=FixedClock(LATER + VISIBILITY_MARGIN * 2))


def _without(**denied: bool) -> LicenceRights:
    return FAKE_RIGHTS.model_copy(update=denied)


@pytest.fixture
def store() -> QuarantineStore:
    s = QuarantineStore()
    _collect(s)
    return s


def test_the_reader_is_the_core_port() -> None:
    reader: SourceReadPort = _reader(QuarantineStore(), fake_descriptor("wire", ["NEWS"]))
    assert reader.visible_items(T0, uses=DECISION_USES).items == ()


def test_the_port_exposes_reading_only() -> None:
    public = {name for name in vars(SourceReadPort) if not name.startswith("_")}
    assert public == {"visible_items"}
    served = {name for name in dir(QuarantineReader) if not name.startswith("_")}
    assert served == {"visible_items"}


def test_an_active_source_with_every_right_feeds_a_decision(store: QuarantineStore) -> None:
    read = _reader(store, fake_descriptor("wire", ["NEWS"])).visible_items(LATER, uses=DECISION_USES)
    assert len(read.items) == 1 and read.withheld == ()
    assert read.items[0].untrusted and read.items[0].quarantined


@pytest.mark.parametrize("denied", ["algorithmic_use", "trading_decision"])
def test_a_missing_right_today_keeps_the_source_out_of_any_decision(store: QuarantineStore, denied: str) -> None:
    current = fake_descriptor("wire", ["NEWS"], rights=_without(**{denied: False}))
    read = _reader(store, current).visible_items(LATER, uses=DECISION_USES)
    assert read.items == ()
    assert len(read.withheld) == 1  # l'identifiant seulement, jamais le contenu


def test_a_right_missing_at_collection_is_not_restored_by_todays_terms() -> None:
    store = QuarantineStore()
    clock = FixedClock(T0)
    narrow = fake_descriptor("wire", ["NEWS"], rights=_without(trading_decision=False))
    SourceManager(
        adapters=[FakeSourceAdapter(narrow, [NEWS])], clock=clock, budget=SourceBudget(), store=store
    ).collect("wire", "NEWS")
    widened = fake_descriptor("wire", ["NEWS"])  # conditions élargies après la collecte
    read = _reader(store, widened).visible_items(LATER, uses=DECISION_USES)
    assert read.items == () and len(read.withheld) == 1


@pytest.mark.parametrize("status", ["SUSPENDED", "RETIRED", "CANDIDATE"])
def test_a_source_that_is_not_active_never_contributes_to_a_decision(store: QuarantineStore, status: str) -> None:
    current = fake_descriptor("wire", ["NEWS"], status=status)
    reader = _reader(store, current)
    assert reader.visible_items(LATER, uses=DECISION_USES).items == ()
    assert reader.visible_items(LATER, uses=frozenset({"ALGORITHMIC_USE"})).items == ()
    # le propriétaire peut encore voir ce qu'une source suspendue a fourni, si l'affichage est permis
    assert len(reader.visible_items(LATER, uses=frozenset({"DISPLAY"})).items) == 1


def test_an_unknown_source_serves_nothing(store: QuarantineStore) -> None:
    read = _reader(store, fake_descriptor("other", ["NEWS"])).visible_items(LATER, uses=frozenset({"DISPLAY"}))
    assert read.items == () and len(read.withheld) == 1


def test_display_needs_its_own_right(store: QuarantineStore) -> None:
    current = fake_descriptor("wire", ["NEWS"], rights=_without(display=False))
    reader = _reader(store, current)
    assert reader.visible_items(LATER, uses=frozenset({"DISPLAY"})).items == ()
    assert len(reader.visible_items(LATER, uses=DECISION_USES).items) == 1


def test_nothing_is_served_before_it_was_available(store: QuarantineStore) -> None:
    read = _reader(store, fake_descriptor("wire", ["NEWS"])).visible_items(
        T0 - timedelta(seconds=1), uses=DECISION_USES
    )
    assert read.items == () and read.withheld == ()


def test_a_read_inside_the_visibility_margin_is_refused(store: QuarantineStore) -> None:
    policy = RightsPolicy({"wire": fake_descriptor("wire", ["NEWS"])})
    reader = QuarantineReader(store, policy, clock=FixedClock(LATER))
    with pytest.raises(LiveReadTooRecentError):
        reader.visible_items(LATER, uses=DECISION_USES)


def test_a_read_without_use_is_refused(store: QuarantineStore) -> None:
    with pytest.raises(ValueError, match="usage"):
        _reader(store, fake_descriptor("wire", ["NEWS"])).visible_items(LATER, uses=frozenset())
