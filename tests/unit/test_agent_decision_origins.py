"""Origines du dossier et de l'option différentes : chacune suffit à refuser une intention de démo (ADR 0034).

La provenance retenue est la plus faible des deux, et ``SIMULATED``, plus faible que l'historique externe, reste admise.
Seule ``XM_DEMO`` en face montre donc qu'une des deux origines a été lue : sans elle, le refus n'aurait pas lieu.
Barres et échantillons fictifs, en mémoire, jamais présentés comme une mesure."""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.unit.test_agent_decision import DOSSIER, OPTION, run, view
from traderia.agent.decision.options import Dossier
from traderia.agent.decision.selection import Reason
from traderia.core.contracts.enums import DataOrigin

pytestmark = pytest.mark.unit


def with_origins(dossier_origin: DataOrigin, option_origin: DataOrigin) -> Dossier:
    facts = tuple(f.model_copy(update={"data_origin": dossier_origin}) for f in DOSSIER.snapshot.facts)
    snapshot = DOSSIER.snapshot.model_copy(update={"facts": facts, "input_origins": (dossier_origin,)})
    return Dossier(snapshot, (replace(OPTION, evidence_origin=option_origin),))


@pytest.mark.parametrize(
    ("dossier_origin", "option_origin"),
    [(DataOrigin.XM_DEMO, DataOrigin.EXTERNAL_HISTORICAL), (DataOrigin.EXTERNAL_HISTORICAL, DataOrigin.XM_DEMO)],
    ids=["external-evidence", "external-dossier"],
)
def test_either_origin_alone_refuses_the_option(dossier_origin: DataOrigin, option_origin: DataOrigin) -> None:
    result = run(view(), with_origins(dossier_origin, option_origin))
    assert result.chosen is None and result.reasons == (Reason.ORIGIN_NOT_ALLOWED,)


def test_the_same_option_is_chosen_when_both_origins_carry_the_xm_label() -> None:
    result = run(view(), with_origins(DataOrigin.XM_DEMO, DataOrigin.XM_DEMO))
    assert result.chosen is not None and result.reasons == ()
