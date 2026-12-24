"""Garde contre la réutilisation d'un lot d'exposition (texte du propriétaire du 2026-12-18 à 07:10).

Un lot (``batch_id``) est « déjà employé » dès qu'une exposition qui le porte existe au registre ; toute exposition
ultérieure sous ce lot est refusée. Les expositions d'une séance du segment scellé s'enregistrent ensemble, en un seul
appel atomique (``record_session_exposures``), avant toute lecture ; une exposition isolée n'ouvre jamais de lot.
Règle partagée par le registre en mémoire et ``PgLabRegistry`` (``check_session_exposures``). La garde en base
(déclencheur) viendra avec les migrations, après D11 : une écriture SQL directe n'est pas arrêtée ici.

Données ``EXTERNAL_HISTORICAL`` déclarées par le test, jamais une étiquette XM.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from tests.lab_backtest_support import SIM_SYMBOL, repository_root
from tests.unit.test_lab_exposures import equivalence, ref
from tests.unit.test_lab_validation_v2_sealed_session import EXTERNAL_FEED, MeanLike, SealedLab, TrendLike
from traderia.core.contracts import DataOrigin
from traderia.lab.backtest import BacktestError, runner
from traderia.lab.registry import (
    DataExposure,
    EquivalenceIndex,
    ExposureRefusedError,
    check_exposure,
    check_session_exposures,
)

T = datetime(2026, 6, 1, tzinfo=UTC)
INDEX = EquivalenceIndex([equivalence("ext-broker-b", "XAUUSD.m", "metal:XAU/USD")])


def exposure(**changes: Any) -> DataExposure:
    base: dict[str, Any] = {
        "exposure_id": uuid4(),
        "exposed_at": T + timedelta(days=200),
        "role": "CONFIRMATION",
        "claim": "MARKET",
        "experiment_id": uuid4(),
        "run_id": uuid4(),
        "datasets": ("ext-gold-m1@1.0.0",),
        "instruments": (ref("ext-broker-b", "XAUUSD.m"),),
        "start": T + timedelta(days=100),
        "end": T + timedelta(days=130),
        "data_origins": ("EXTERNAL_HISTORICAL",),
    }
    return DataExposure.model_validate({**base, **changes})


def session(batch: Any = None, size: int = 2) -> list[DataExposure]:
    batch = batch or uuid4()
    return [exposure(batch_id=batch) for _ in range(size)]


# --- règle partagée -------------------------------------------------------------------------------------------------


def test_a_single_exposure_never_opens_a_batch() -> None:
    with pytest.raises(ExposureRefusedError, match="séance"):
        check_exposure(exposure(batch_id=uuid4()), [], INDEX)
    check_exposure(exposure(), [], INDEX)  # sans lot : la règle actuelle, inchangée


def test_a_fresh_session_shares_its_segment() -> None:
    check_session_exposures(session(), [], INDEX)


def test_a_batch_already_used_is_refused_whatever_comes_next() -> None:
    first = session()
    batch = first[0].batch_id
    with pytest.raises(ExposureRefusedError, match="déjà employé"):
        check_session_exposures(session(batch), first, INDEX)
    with pytest.raises(ExposureRefusedError, match="déjà employé"):
        check_session_exposures([exposure(batch_id=batch, start=T, end=T + timedelta(days=1))], first, INDEX)


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda: [], "sans exposition"),
        (lambda: [exposure(batch_id=uuid4()), exposure(batch_id=uuid4())], "un seul lot"),
        (lambda: [exposure(), exposure()], "un seul lot"),
        (lambda: [*session(size=1), exposure(role="EXPLORATION")], "un seul lot"),
    ],
)
def test_a_session_is_one_batch_of_confirmations(make: Any, message: str) -> None:
    with pytest.raises(ExposureRefusedError, match=message):
        check_session_exposures(make(), [], INDEX)


def test_an_exposure_listed_twice_is_refused() -> None:
    (member,) = session(size=1)
    with pytest.raises(ExposureRefusedError, match="en double"):
        check_session_exposures([member, member], [], INDEX)


def test_a_session_still_conflicts_with_earlier_confirmations() -> None:
    earlier = session()
    with pytest.raises(ExposureRefusedError, match="SAME_DATA"):
        check_session_exposures(session(), earlier, INDEX)


def test_an_undeclared_instrument_refuses_the_whole_session() -> None:
    members = [*session(size=1)]
    batch = members[0].batch_id
    members.append(exposure(batch_id=batch, instruments=(ref("ext-other", "XAUUSD"),)))
    with pytest.raises(ExposureRefusedError, match="équivalence non déclarée"):
        check_session_exposures(members, [], INDEX)


# --- séance du segment scellé ----------------------------------------------------------------------------------------


@pytest.fixture
def lab(tmp_path: Path) -> SealedLab:
    return SealedLab(tmp_path)


def test_a_session_records_all_its_exposures_at_once_before_any_reading(lab: SealedLab) -> None:
    session_ = lab.session([lab.finalist(TrendLike.name), lab.finalist(MeanLike.name)])
    calls = lab.recorder.calls
    assert calls.count("record_session_exposures") == 1
    assert "record_exposure" not in calls
    opened = calls.index("record_session_exposures")
    assert [c for c in calls[:opened] if c != "closure"] == ["start_run", "start_run"]
    assert calls[opened + 1 :] == ["record_result", "record_result"]
    assert {e.batch_id for e in lab.recorder.exposures} == {session_.batch_id}


def test_a_refused_session_reads_nothing_and_closes_its_runs(lab: SealedLab) -> None:
    lab.session([lab.finalist(TrendLike.name)])
    before = len(lab.recorder.results)
    with pytest.raises(ExposureRefusedError, match="déjà exposées"):
        lab.session([lab.finalist(TrendLike.name), lab.finalist(MeanLike.name)])
    closed = [result for result, _ in lab.recorder.results[before:]]
    assert [r.status for r in closed] == ["ABORTED", "ABORTED"]
    assert all(r.n_observations == 0 for r in closed)
    assert len(lab.recorder.exposures) == 1  # rien de la seconde séance n'est consigné


def test_a_confirmation_cannot_join_a_used_batch_alone(lab: SealedLab) -> None:
    session_ = lab.session([lab.finalist(TrendLike.name)])
    request = lab.confirmation_request(lab.confirmation(MeanLike.name), session_id=session_.batch_id)
    prepared = runner._prepare_sealed(
        request, recorder=lab.recorder, catalog=lab.catalog, clock=lab.clock, repository=repository_root()
    )
    with pytest.raises(ExposureRefusedError, match="séance"):
        lab.recorder.record_exposure(prepared.exposure)
    assert len(lab.recorder.exposures) == 1


def test_the_session_recorder_is_atomic(lab: SealedLab) -> None:
    batch = uuid4()
    declared = exposure(batch_id=batch, datasets=(), instruments=(ref(EXTERNAL_FEED, SIM_SYMBOL),))
    check_session_exposures([declared], [], lab.recorder.index)  # seule, elle serait consignée
    stranger = exposure(batch_id=batch, datasets=(), instruments=(ref("ext-other", "XAUUSD"),))
    with pytest.raises(ExposureRefusedError):
        lab.recorder.record_session_exposures([declared, stranger])
    assert lab.recorder.exposures == []


def test_an_exploration_never_carries_a_session(lab: SealedLab) -> None:
    exploring = lab.request(spec=lab.spec(data_origins=(DataOrigin.EXTERNAL_HISTORICAL,)))
    with pytest.raises(BacktestError, match="séance"):
        lab.run(dataclasses.replace(exploring, session_id=uuid4()))
