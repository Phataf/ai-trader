"""Interface de lecture du laboratoire (``LabReadPort``, ADR 0037) : référence de conformité ``InMemoryLabReader``.

Toute implémentation (lecture PostgreSQL du chantier 2) doit se comporter ainsi : une révision n'est visible qu'une
fois enregistrée (``recorded_at``) et sa transaction validée (``visible_from``), aucune connaissance rétroactive,
filtres par nature d'affirmation et par étiquette, états de régime utilisables à l'instant, du plus récent au plus
ancien, lecture refusée dans la marge de visibilité (``VISIBILITY_MARGIN``) qui précède l'heure de la base.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from traderia.core.contracts.lab import KnowledgeEntry, RegimeState
from traderia.core.ports import (
    VISIBILITY_MARGIN,
    FixedClock,
    InMemoryLabReader,
    LabReadPort,
    LiveReadTooRecentError,
)

pytestmark = pytest.mark.contract

T0 = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
H = timedelta(hours=1)
LATER = T0 + 24 * H  # heure de la base des lectures ci-dessous : toutes bien avant la marge


def reader_at(now: datetime = LATER) -> InMemoryLabReader:
    return InMemoryLabReader(clock=FixedClock(now))


def knowledge(**over: Any) -> KnowledgeEntry:
    base: dict[str, Any] = dict(
        knowledge_id=uuid4(),
        revision=1,
        statement="Hypothèse de test sur données simulées.",
        status="HYPOTHESIS",
        claim="TECHNICAL",
        hypothesis_origin="FAILURE",
        confidence=0.5,
        scope="données simulées",
        tags=("momentum",),
        created_at=T0,
        updated_at=T0,
        updated_by="LAB_AGENT",
    )
    base.update(over)
    return KnowledgeEntry.model_validate(base)


def regime(**over: Any) -> RegimeState:
    base: dict[str, Any] = dict(
        state_id=uuid4(),
        scope="SYMBOL",
        symbol="XAUUSD",
        timeframe="H1",
        as_of=T0,
        available_at=T0 + timedelta(seconds=30),
        valid_until=T0 + 4 * H,
        model_trained_until=T0 - timedelta(days=30),
        observations=500,
        status="ESTIMATED",
        regime="high-vol-trend",
        confidence=0.7,
        dimensions={"volatility_pct": 0.9},
        probabilities={"high-vol-trend": 0.7, "low-vol": 0.3},
        model_id="vol-trend-hmm",
        model_version="0.1.0",
        validation="EXPERIMENTAL",
        input_origins=("SIMULATED",),
        data_origin="SIMULATED",
    )
    base.update(over)
    return RegimeState.model_validate(base)


def test_in_memory_reader_satisfies_the_port() -> None:
    reader: LabReadPort = reader_at()
    assert reader.knowledge_as_of(T0) == {}


def test_revision_is_invisible_before_it_is_recorded() -> None:
    reader = reader_at()
    first = knowledge()
    second = first.model_copy(update={"revision": 2, "updated_at": T0 + H, "status": "DECAYED"})
    reader.add_knowledge(first, recorded_at=T0)
    reader.add_knowledge(second, recorded_at=T0 + 3 * H)  # enregistrée tard : invisible avant
    assert reader.knowledge_as_of(T0 - H) == {}
    assert reader.knowledge_as_of(T0 + 2 * H)[first.knowledge_id].revision == 1
    assert reader.knowledge_as_of(T0 + 4 * H)[first.knowledge_id].revision == 2


def test_revision_cannot_be_recorded_before_its_update() -> None:
    with pytest.raises(ValueError, match="enregistrée"):
        reader_at().add_knowledge(knowledge(), recorded_at=T0 - H)


def test_knowledge_is_filtered_by_claim_and_tags() -> None:
    reader = reader_at()
    technical = knowledge()
    synthetic = knowledge(claim="SYNTHETIC", tags=("costs",))
    for entry in (technical, synthetic):
        reader.add_knowledge(entry, recorded_at=T0)
    assert set(reader.knowledge_as_of(T0, claims=frozenset({"SYNTHETIC"}))) == {synthetic.knowledge_id}
    assert set(reader.knowledge_as_of(T0, tags=frozenset({"momentum"}))) == {technical.knowledge_id}
    assert reader.knowledge_as_of(T0, claims=frozenset({"MARKET"})) == {}


def test_regime_states_are_usable_at_the_instant_and_most_recent_first() -> None:
    reader = reader_at()
    old = regime()
    new = regime(as_of=T0 + H, available_at=T0 + H + timedelta(seconds=30), valid_until=T0 + 5 * H)
    future = regime(as_of=T0 + 3 * H, available_at=T0 + 3 * H, valid_until=T0 + 6 * H)
    other_symbol = regime(symbol="EURUSD")
    for state in (old, new, future, other_symbol):
        reader.add_regime(state, recorded_at=state.available_at)
    found = reader.regime_states(T0 + 2 * H, scope="SYMBOL", timeframe="H1", symbol="XAUUSD")
    assert [s.state_id for s in found] == [new.state_id, old.state_id]
    assert reader.regime_states(T0 + 2 * H, scope="SYMBOL", timeframe="M15", symbol="XAUUSD") == ()
    assert reader.regime_states(T0 + 10 * H, scope="SYMBOL", timeframe="H1", symbol="XAUUSD") == ()


def test_published_regime_recorded_after_the_instant_is_invisible() -> None:
    reader = reader_at()
    late = regime()  # publié à T0 + 30 s, mais enregistré trois heures plus tard
    reader.add_regime(late, recorded_at=T0 + 3 * H)
    assert late.usable_at(T0 + H)
    assert reader.regime_states(T0 + H, scope="SYMBOL", timeframe="H1", symbol="XAUUSD") == ()
    assert reader.regime_states(T0 + 3 * H, scope="SYMBOL", timeframe="H1", symbol="XAUUSD") == (late,)


def test_recomputed_regime_is_never_served_before_its_recording() -> None:
    reader = reader_at()
    recomputed = regime(available_at=T0 + 10 * H, valid_until=T0 + 12 * H)  # recalculé après coup pour as_of = T0
    reader.add_regime(recomputed, recorded_at=T0 + 10 * H)
    assert recomputed.usable_at(T0 + H)  # admis par le contrat, pour les reconstructions internes au laboratoire
    assert reader.regime_states(T0 + H, scope="SYMBOL", timeframe="H1", symbol="XAUUSD") == ()
    assert reader.regime_states(T0 + 11 * H, scope="SYMBOL", timeframe="H1", symbol="XAUUSD") == (recomputed,)


def test_regime_cannot_be_recorded_before_its_publication() -> None:
    state = regime()
    with pytest.raises(ValueError, match="publication"):
        reader_at().add_regime(state, recorded_at=T0)


def test_row_recorded_but_not_yet_visible_is_invisible() -> None:
    reader = reader_at()
    entry = knowledge()
    state = regime()
    # enregistrées à t, mais leur transaction n'est validée qu'une heure plus tard (transaction longue)
    reader.add_knowledge(entry, recorded_at=T0, visible_from=T0 + H)
    reader.add_regime(state, recorded_at=state.available_at, visible_from=T0 + H)
    assert reader.knowledge_as_of(T0 + timedelta(minutes=30)) == {}
    assert reader.regime_states(T0 + timedelta(minutes=30), scope="SYMBOL", timeframe="H1", symbol="XAUUSD") == ()
    assert set(reader.knowledge_as_of(T0 + H)) == {entry.knowledge_id}
    assert reader.regime_states(T0 + H, scope="SYMBOL", timeframe="H1", symbol="XAUUSD") == (state,)


def test_a_row_is_never_visible_before_it_is_recorded() -> None:
    with pytest.raises(ValueError, match="visible"):
        reader_at().add_knowledge(knowledge(), recorded_at=T0, visible_from=T0 - H)


def test_live_read_inside_the_visibility_margin_is_refused() -> None:
    reader = reader_at(T0)
    reader.add_knowledge(knowledge(created_at=T0 - H, updated_at=T0 - H), recorded_at=T0 - H)
    assert reader.knowledge_as_of(T0 - VISIBILITY_MARGIN) != {}  # à la limite : admis
    for instant in (T0 - VISIBILITY_MARGIN + timedelta(microseconds=1), T0, T0 + H):
        with pytest.raises(LiveReadTooRecentError):
            reader.knowledge_as_of(instant)
        with pytest.raises(LiveReadTooRecentError):
            reader.regime_states(instant, scope="SYMBOL", timeframe="H1", symbol="XAUUSD")
