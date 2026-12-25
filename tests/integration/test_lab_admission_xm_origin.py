"""La base juge des preuves ``XM_DEMO`` (migration 0021, ADR 0036, amendement 1), sur des bases jetables.

``test_lab_admission_evidence.py`` éprouve toutes les règles avec un historique externe. Ici, le même parcours porte
l'étiquette ``XM_DEMO`` du jeu de données au blocage des entrées, et la source seule décide. Chaque cas est présenté au
registre Python et à la base, qui rendent le même verdict.

Aucune barre : jeu de données, mesures et trades sont inventés, jamais présentés comme une mesure chez XM.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text

from tests.contract.test_lab_contracts import dataset
from tests.integration.test_lab_admission_evidence import DECLARED, MIGRATION, Base, S, journal_rows
from tests.integration.test_lab_registry_rules import equivalence, ref_of
from tests.pg_support import PgTestDatabase
from tests.unit.test_lab_admission import GATE2, JUSTIFIED
from tests.unit.test_lab_gate2_record import REGION
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import ExperimentResult
from traderia.lab.registry.gate2_record import gate2_refusals

pytestmark = pytest.mark.integration

XM = DataOrigin.XM_DEMO
FEED = "xm-demo-a"  # préfixe que le contrat impose à cette provenance


class XmBase(Base):
    """Le registre de ``Base``, puis une exploration, une confirmation et une candidature sur le seul jeu ``XM_DEMO``.

    La première candidature, sur l'historique externe, est retirée : aucune preuve externe ne soutient l'admission."""

    def __init__(self, db: PgTestDatabase) -> None:
        super().__init__(db)
        self.data = dataset(
            dataset_id="xm-fictitious-bars", data_origin=XM, price_source=FEED, account_ref=FEED, licence=None
        )
        self.registry.add_dataset(self.data)
        self.registry.declare_equivalence(equivalence(FEED, "XAUUSD", "metal:XAU/USD"))
        self.registry.declare_equivalence(equivalence(FEED, "EURUSD", "fx:EUR/USD"))
        self.explored = self.on_xm()
        self.execution = self.result(self.explored, GATE2)
        self.confirmed = self.on_xm("CONFIRMATORY")
        self.conclusion = self.result(self.confirmed, JUSTIFIED, decision="SUPPORTED")
        self.propose(S.DRAFT)
        self.propose(S.LAB_CANDIDATE, self.confirmed)

    def on_xm(self, purpose: str = "EXPLORATORY") -> UUID:
        return self.experiment(purpose, datasets=(ref_of(self.data),), data_origins=(XM,))

    def build(self, experiment: UUID, metrics: Mapping[str, Any], **over: Any) -> ExperimentResult:
        """Résultat de même provenance que son expérience, sauf demande contraire."""
        return super().build(experiment, metrics, **{"data_origins": self.specs[experiment].data_origins, **over})

    def result(
        self,
        experiment: UUID,
        metrics: Mapping[str, Any],
        *,
        exposed: tuple[tuple[str, str], ...] = tuple(REGION),
        **over: Any,
    ) -> ExperimentResult:
        """Exécution, exposition des jeux de l'expérience sous leur provenance, puis résultat."""
        spec = self.specs[experiment]
        run = self.lab.run(spec, at=datetime.now(UTC))
        datasets, instruments = self.registry.closure([f"{ref.dataset_id}@{ref.version}" for ref in spec.datasets])
        for start, end in exposed:
            self.registry.record_exposure(
                self.lab.exposure(
                    spec,
                    run,
                    role="EXPLORATION",
                    start=start,
                    end=end,
                    data_origins=spec.data_origins,
                    datasets=datasets,
                    instruments=instruments,
                )
            )
        item = self.build(experiment, metrics, **over)
        self.registry.record_result(item, run.run_id)
        return item

    def meets_gate2(self, item: ExperimentResult) -> bool:
        with self.ops.connect() as connection:
            found = connection.execute(text("SELECT lab.run_meets_gate2(:r)"), {"r": item.result_id}).scalar_one()
        return bool(found)

    def stored_origins(self) -> set[tuple[str, str]]:
        """Provenances écrites en base pour les deux expériences qui soutiennent l'admission."""
        with self.db.engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT 'expérience', data_origin FROM lab.experiments WHERE experiment_id = ANY(:ids)"
                    " UNION SELECT 'exposition', data_origin FROM lab.data_exposures WHERE experiment_id = ANY(:ids)"
                    " UNION SELECT 'résultat', data_origin FROM lab.results WHERE experiment_id = ANY(:ids)"
                ),
                {"ids": [self.explored, self.confirmed]},
            ).all()
        return {(kind, origin) for kind, origin in rows}


@pytest.fixture
def base(pg_db: PgTestDatabase) -> Iterator[XmBase]:
    with pg_db.child() as child:
        yield XmBase(child)


# --- la porte 2, sur la seule source --------------------------------------------------------------------------------

SOURCES: dict[str, tuple[tuple[DataOrigin, ...], dict[str, Any], bool]] = {
    "XM seul": ((XM,), {}, True),
    "XM et historique externe": ((XM, DataOrigin.EXTERNAL_HISTORICAL), {}, True),
    "XM mêlé au simulé": ((XM, DataOrigin.SIMULATED), {}, False),
    "XM à coûts déclarés": ((XM,), {"costs_basis": DECLARED}, False),
}


@pytest.mark.parametrize("name", list(SOURCES))
def test_the_source_alone_decides_the_gate_on_both_sides(base: XmBase, name: str) -> None:
    """Mêmes mesures dans les quatre cas ; les règles de citation, qui refusent aussi, ne sont pas appelées ici."""
    origins, more, met = SOURCES[name]
    item = base.result(base.on_xm(), {**GATE2, **more}, data_origins=origins)
    assert (gate2_refusals(item, REGION) == []) is met
    assert base.meets_gate2(item) is met


# --- le parcours complet --------------------------------------------------------------------------------------------


def test_xm_proofs_admit_then_block_when_one_falls(base: XmBase) -> None:
    kinds = ("expérience", "exposition", "résultat")
    assert base.stored_origins() == {(kind, XM.value) for kind in kinds}
    base.admit()  # accepté par Python et par la base, sans blocage
    control = base.db.as_role("tia_control")
    assert {row.entry_block for row in journal_rows(control, base.strategy)} == {""}

    fallen = base.execution
    base.invalidate(fallen)
    reason = f"expérience {fallen.experiment_id} : résultat {fallen.result_id} invalidé depuis l'admission"
    assert base.shown_block() == reason
    assert journal_rows(control, base.strategy)[-1].entry_block == reason  # ce que lit le service de contrôle
    assert base.stored_origins() == {(kind, XM.value) for kind in kinds}  # l'invalidation garde la provenance
    refused = base.both(S.OFFENSIVE_QUALIFIED, base.explored, base.confirmed)
    assert refused is not None and reason in refused
    assert base.both(S.SUSPENDED) is None  # suspendre reste possible


@pytest.mark.parametrize(
    ("name", "shown"), [("XM mêlé au simulé", "données simulées"), ("XM à coûts déclarés", "coûts déclarés")]
)
def test_the_xm_label_excuses_nothing_in_a_cited_experiment(base: XmBase, name: str, shown: str) -> None:
    origins, more, _ = SOURCES[name]
    extra = base.on_xm()
    base.result(extra, {**GATE2, **more}, data_origins=origins)
    refused = base.both(S.DEMO_ADMITTED, base.explored, base.confirmed, extra)
    assert refused is not None and shown in refused and str(extra) in refused
    base.admit()  # sans elle, les mêmes preuves restent recevables


# --- l'essai voit une base qui oublierait cette source --------------------------------------------------------------


def test_a_database_that_forgets_this_source_would_be_caught(base: XmBase) -> None:
    """Défaut posé dans la base jetable : ``XM_DEMO`` retiré de la liste des sources admises. Python accepte encore,
    la base refuse : l'écart que les autres essais de ce fichier verraient."""
    source = f"'{XM.value}', "
    assert MIGRATION.GATE2_RUN.count(source) == 1
    forgetful = MIGRATION.GATE2_RUN.replace(source, "").replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")
    assert base.meets_gate2(base.execution)
    with base.db.engine.begin() as connection:
        connection.execute(text(forgetful))
    assert not base.meets_gate2(base.execution)
    assert base.through_python(S.DEMO_ADMITTED, base.explored, base.confirmed) is None
    refused = base.directly(S.DEMO_ADMITTED, base.explored, base.confirmed)
    assert refused is not None and "porte 2 non satisfaite" in refused
