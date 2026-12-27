"""Registre PostgreSQL du laboratoire (schéma ``lab``, migration 0002).

Chaque écriture stocke le contrat en JSON canonique (``payload``) et en tire ses colonnes de recherche : la base vérifie
l'empreinte et la concordance. Les règles sont appliquées deux fois : ici, avec des messages lisibles (module
``exposure``), puis par la base, qui reste le garde-fou. Le service se connecte comme ``tia_lab`` ; les décisions du
propriétaire passent par ``tia_ops`` avec leur enveloppe signée ``StrategyStatusDecision``, vérifiée avant l'écriture
et à chaque lecture (module ``status``, ADR 0036 point 6). Isolation ``read committed`` (verrous consultatifs).
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import BaseModel
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from traderia.core.contracts import SignedEnvelope
from traderia.core.contracts.documents import status_change_refusals
from traderia.core.contracts.lab import (
    DataQualityReport,
    DatasetDescriptor,
    ExperimentResult,
    ExperimentSpec,
    KnowledgeEntry,
    RegimeState,
    StrategySpec,
    StrategyStatusChange,
    weakest_origin,
)
from traderia.core.ids import uuid7
from traderia.observability.logging import get_logger

from .admission import ADMITTED_STATUSES, Evidence, RecordedResult, StatusEntry, decision_refusals, entry_block
from .canonical import spec_digest, unsigned_canonical_json, unsigned_canonical_value
from .conclusions import conclusion_refusals, knowledge_refusals, regime_refusals
from .errors import LabRegistryError
from .exposure import (
    DataExposure,
    DatasetLineage,
    EquivalenceIndex,
    InstrumentEquivalence,
    InstrumentRef,
    check_exposure,
    check_session_exposures,
    lineage_closure,
    review_equivalence,
)
from .futility import check_futility_rule
from .gate2_record import region_text
from .records import ReplayCheck, ResearchRun
from .sealed_segment import check_sealed_length
from .server_day import engine_version_refusals
from .status import (
    JournalRow,
    OwnerDecisionRefusedError,
    VerifiedStatus,
    open_owner_decision,
    verify_status_journal,
)

CHECK_VIOLATION: Final = "23514"
_log = get_logger(__name__)


class RegistryRefusedError(LabRegistryError):
    """Refus de la base (déclencheur ou contrainte du schéma ``lab``)."""


class FamilyClosedError(LabRegistryError):
    """Expérience ajoutée à une famille déjà regardée en confirmation : Holm et Benjamini-Hochberg seraient dégonflés
    après coup. Elle doit ouvrir une nouvelle famille."""


# table -> colonnes tirées du contenu : colonne -> clé du contenu
_COLUMNS: Final[Mapping[str, Mapping[str, str]]] = {
    "datasets": {
        k: k
        for k in (
            "dataset_id",
            "version",
            "kind",
            "price_source",
            "symbols",
            "timeframe",
            "period_start",
            "period_end",
            "acquired_at",
            "content_sha256",
            "data_origin",
        )
    },
    "dataset_quality": {
        k: k
        for k in (
            "report_id",
            "dataset_id",
            "dataset_version",
            "content_sha256",
            "verdict",
            "checked_at",
            "data_origin",
        )
    },
    "dataset_lineage": {k: k for k in ("dataset_id", "version", "parent_id", "parent_version", "transformation")},
    "instrument_equivalences": {
        k: k
        for k in (
            "price_source",
            "symbol",
            "revision",
            "underlying",
            "declared_by",
            "declared_at",
            "evidence_kind",
            "evidence_ref",
            "evidence_sha256",
            "justification",
            "name_match_override_reason",
        )
    },
    "experiments": {
        k: k
        for k in (
            "experiment_id",
            "registered_at",
            "registered_by",
            "kind",
            "purpose",
            "claim",
            "family",
            "strategy_id",
            "strategy_version",
            "data_origins",
        )
    },
    "research_runs": {
        k: k
        for k in (
            "run_id",
            "experiment_id",
            "claim",
            "started_at",
            "started_by",
            "code_ref",
            "code_dirty",
            "environment_sha256",
        )
    },
    "data_exposures": {
        **{
            k: k
            for k in (
                "exposure_id",
                "exposed_at",
                "role",
                "scope",
                "claim",
                "experiment_id",
                "run_id",
                "batch_id",
                "datasets",
                "data_origins",
                "evidence",
            )
        },
        "start_at": "start",
        "end_at": "end",
    },
    "results": {
        k: k
        for k in (
            "result_id",
            "experiment_id",
            "claim",
            "completed_at",
            "status",
            "decision",
            "n_observations",
            "supersedes_result_id",
            "data_origins",
        )
    },
    "replay_checks": {k: k for k in ("check_id", "result_id", "checked_at", "matched")},
    "strategies": {
        k: k
        for k in ("strategy_id", "version", "family", "approach", "horizon", "created_at", "created_by", "code_ref")
    },
    "strategy_status_changes": {
        k: k
        for k in (
            "change_id",
            "strategy_id",
            "version",
            "from_status",
            "to_status",
            "decided_at",
            "decided_by",
            "certificate_ref",
        )
    },
    "knowledge_revisions": {
        k: k
        for k in (
            "knowledge_id",
            "revision",
            "status",
            "claim",
            "updated_at",
            "updated_by",
            "evidence_data_until",
            "tags",
            "data_origins",
        )
    },
    "regime_states": {
        k: k
        for k in (
            "state_id",
            "scope",
            "symbol",
            "asset_class",
            "universe",
            "timeframe",
            "horizon",
            "status",
            "as_of",
            "available_at",
            "valid_until",
            "model_trained_until",
            "validation",
            "experiment_id",
            "data_origin",
        )
    },
}


def payload_of(item: BaseModel) -> tuple[str, str, dict[str, Any]]:
    """JSON canonique, son empreinte et sa forme décodée."""
    raw = unsigned_canonical_json(item)
    document = unsigned_canonical_value(item)
    if not isinstance(document, dict):
        raise TypeError("un contrat se sérialise en objet JSON")
    return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest(), document


def insert_row(connection: Connection, table: str, item: BaseModel, extra: Mapping[str, Any] | None = None) -> None:
    """Insère ``item`` dans ``lab.<table>`` : contenu, empreinte, colonnes tirées du contenu, plus ``extra``."""
    payload, digest, document = payload_of(item)
    values: dict[str, Any] = {column: document.get(key) for column, key in _COLUMNS[table].items()}
    values |= {"payload": payload, "payload_sha256": digest}
    values.update(extra or {})
    columns = ", ".join(values)
    marks = ", ".join(f":{name}" for name in values)
    connection.execute(text(f"INSERT INTO lab.{table} ({columns}) VALUES ({marks})"), values)  # noqa: S608 - noms figés


def _weakest(origins: Sequence[Any]) -> str | None:
    return weakest_origin(origins).value if origins else None


class PgLabRegistry:
    """Registre permanent du laboratoire sur PostgreSQL."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def _write(self, action: Callable[[Connection], None]) -> None:
        try:
            with self._engine.begin() as connection:
                action(connection)
        except DBAPIError as error:
            state = getattr(error.orig, "sqlstate", None)
            if state == CHECK_VIOLATION:
                raise RegistryRefusedError(str(error.orig).splitlines()[0]) from error
            raise

    def _rows(self, sql: str, params: Mapping[str, Any] | None = None) -> list[Any]:
        with self._engine.connect() as connection:
            return list(connection.execute(text(sql), dict(params or {})))

    # --- catalogue ---------------------------------------------------------------------------------------------------

    def add_dataset(self, descriptor: DatasetDescriptor) -> None:
        self._write(lambda c: insert_row(c, "datasets", descriptor))

    def add_quality_report(self, report: DataQualityReport) -> None:
        self._write(lambda c: insert_row(c, "dataset_quality", report))

    def add_lineage(self, link: DatasetLineage) -> None:
        lineage_closure([link.child_key], [*self.lineage(), link])  # refuse un cycle avant la base
        self._write(lambda c: insert_row(c, "dataset_lineage", link))

    def lineage(self) -> list[DatasetLineage]:
        rows = self._rows("SELECT payload FROM lab.dataset_lineage")
        return [DatasetLineage.model_validate_json(row.payload) for row in rows]

    def closure(self, keys: Iterable[str]) -> tuple[tuple[str, ...], tuple[InstrumentRef, ...]]:
        """Jeux cités et tous leurs ancêtres, avec leurs paires ``source:symbole``, d'après le catalogue."""
        datasets = lineage_closure(keys, self.lineage())
        rows = self._rows(
            "SELECT DISTINCT price_source, unnest(symbols) AS symbol FROM lab.datasets "
            "WHERE dataset_id || '@' || version = ANY(:keys) ORDER BY 1, 2",
            {"keys": list(datasets)},
        )
        return datasets, tuple(InstrumentRef(price_source=row.price_source, symbol=row.symbol) for row in rows)

    # --- équivalences -------------------------------------------------------------------------------------------------

    def equivalences(self) -> EquivalenceIndex:
        rows = self._rows("SELECT payload FROM lab.instrument_equivalences ORDER BY price_source, symbol, revision")
        return EquivalenceIndex(InstrumentEquivalence.model_validate_json(row.payload) for row in rows)

    def declare_equivalence(self, equivalence: InstrumentEquivalence) -> None:
        review_equivalence(equivalence, self.equivalences().equivalences)
        self._write(lambda c: insert_row(c, "instrument_equivalences", equivalence))

    # --- expériences, exécutions, expositions, résultats ------------------------------------------------------------

    def register_experiment(self, spec: ExperimentSpec) -> ExperimentSpec:
        """Préenregistre ``spec`` et ses jeux cités ; renvoie la spécification avec son ``spec_sha256``."""
        digest = spec_digest(spec)
        if spec.spec_sha256 not in (None, digest):
            raise LabRegistryError("spec_sha256 ne correspond pas à la spécification")
        spec = spec.model_copy(update={"spec_sha256": digest})
        check_futility_rule(spec)  # grammaire en vigueur à l'enregistrement ; aucun refus rétroactif
        check_sealed_length(spec)  # majorant du calendrier ; le compte exact précède l'exposition

        def action(connection: Connection) -> None:
            if self._family_closed(connection, spec.family):
                raise FamilyClosedError(
                    f"famille {spec.family} fermée : un regard confirmatoire y a eu lieu ; une nouvelle expérience "
                    "ouvre une nouvelle famille"
                )
            insert_row(connection, "experiments", spec, {"data_origin": _weakest(spec.data_origins)})
            for ref in spec.datasets:
                connection.execute(
                    text(
                        "INSERT INTO lab.experiment_datasets (experiment_id, dataset_id, version, content_sha256) "
                        "VALUES (:e, :d, :v, :h)"
                    ),
                    {"e": spec.experiment_id, "d": ref.dataset_id, "v": ref.version, "h": ref.content_sha256},
                )

        self._write(action)
        return spec

    @staticmethod
    def _family_closed(connection: Connection, family: str) -> bool:
        row = connection.execute(
            text(
                "SELECT 1 FROM lab.data_exposures AS x JOIN lab.experiments AS e USING (experiment_id) "
                "WHERE e.family = :f AND x.role = 'CONFIRMATION' LIMIT 1"
            ),
            {"f": family},
        ).first()
        return row is not None

    def family_closed(self, family: str) -> bool:
        """Vrai dès qu'une exposition ``CONFIRMATION`` existe pour une expérience de la famille (plan 2.4,
        complément 3) : son appartenance est figée."""
        with self._engine.connect() as connection:
            return self._family_closed(connection, family)

    def family_experiments(self, family: str) -> list[ExperimentSpec]:
        """Toutes les expériences enregistrées de la famille, abandonnées comprises, dans l'ordre d'enregistrement."""
        rows = self._rows(
            "SELECT payload FROM lab.experiments WHERE family = :f ORDER BY recorded_at, experiment_id", {"f": family}
        )
        return [ExperimentSpec.model_validate_json(row.payload) for row in rows]

    def start_run(self, run: ResearchRun) -> None:
        self._write(lambda c: insert_row(c, "research_runs", run))

    def open_runs(self, experiment_id: UUID | None = None) -> list[ResearchRun]:
        """Exécutions sans résultat : des interruptions à clore par un résultat ``ABORTED``."""
        rows = self._rows(
            "SELECT r.payload FROM lab.research_runs r WHERE NOT EXISTS "
            "(SELECT 1 FROM lab.results x WHERE x.run_id = r.run_id) "
            "AND (CAST(:e AS uuid) IS NULL OR r.experiment_id = CAST(:e AS uuid)) ORDER BY r.started_at",
            {"e": experiment_id},
        )
        return [ResearchRun.model_validate_json(row.payload) for row in rows]

    def exposures(self) -> list[DataExposure]:
        rows = self._rows("SELECT payload FROM lab.data_exposures ORDER BY recorded_at, exposure_id")
        return [DataExposure.model_validate_json(row.payload) for row in rows]

    def record_exposure(self, exposure: DataExposure) -> None:
        """Consigne une exposition **avant** la lecture des données ; refusée si elle viole une règle (module
        ``exposure``, puis déclencheur de la base sous verrou consultatif)."""
        check_exposure(exposure, self.exposures(), self.equivalences())
        values = {
            "instruments": [item.key for item in exposure.instruments],
            "data_origin": exposure.data_origin.value,
        }
        self._write(lambda c: insert_row(c, "data_exposures", exposure, values))

    def record_session_exposures(self, exposures: Sequence[DataExposure]) -> None:
        """Consigne ensemble les expositions d'une séance du segment scellé, **avant** toute lecture : tout ou rien,
        dans une seule transaction, sous le verrou consultatif ``lab.data_exposures`` que prend aussi le déclencheur
        de la base ; les expositions antérieures sont relues sous ce verrou. Deux séances concurrentes sous un même
        lot sont donc sérialisées, et la seconde est refusée (lot déjà employé). Garde applicative : la base, elle,
        ne refuse pas un lot réutilisé par une écriture directe."""
        index = self.equivalences()

        def write(connection: Connection) -> None:
            connection.execute(text("SELECT pg_advisory_xact_lock(hashtext('lab.data_exposures'))"))
            rows = connection.execute(text("SELECT payload FROM lab.data_exposures ORDER BY recorded_at, exposure_id"))
            prior = [DataExposure.model_validate_json(row.payload) for row in rows]
            check_session_exposures(exposures, prior, index)
            for exposure in exposures:
                values = {
                    "instruments": [item.key for item in exposure.instruments],
                    "data_origin": exposure.data_origin.value,
                }
                insert_row(connection, "data_exposures", exposure, values)

        self._write(write)

    def record_result(self, result: ExperimentResult, run_id: UUID | None) -> None:
        """Consigne un résultat ; une conclusion refusée (``conclusion_refusals``) ou un backtest écrit par une autre
        version du moteur que celle de sa date d'enregistrement (``engine_version_refusals``, spécification lue telle
        qu'enregistrée) ne s'écrit pas. Une conclusion refusée l'est avant toute lecture de la base ; une expérience
        inconnue est refusée par la base (clé étrangère)."""
        if refusals := conclusion_refusals(result):
            raise LabRegistryError(" ; ".join(refusals))
        spec = self.experiment_specs([result.experiment_id]).get(result.experiment_id)
        if spec is not None and (refusals := engine_version_refusals(spec, result)):
            raise LabRegistryError(" ; ".join(refusals))
        extra = {"run_id": run_id, "data_origin": _weakest(result.data_origins)}
        self._write(lambda c: insert_row(c, "results", result, extra))

    def results(self, experiment_id: UUID) -> list[ExperimentResult]:
        rows = self._rows(
            "SELECT payload FROM lab.results WHERE experiment_id = :e ORDER BY completed_at", {"e": experiment_id}
        )
        return [ExperimentResult.model_validate_json(row.payload) for row in rows]

    def record_replay(self, check: ReplayCheck) -> None:
        self._write(lambda c: insert_row(c, "replay_checks", check))

    # --- bibliothèque et statuts ------------------------------------------------------------------------------------

    def add_strategy(self, spec: StrategySpec) -> None:
        self._write(lambda c: insert_row(c, "strategies", spec))

    def register_strategy(self, spec: StrategySpec, birth: StrategyStatusChange) -> None:
        """Enregistre une version et sa naissance ``DRAFT`` dans **une** transaction (bibliothèque, jalon 2.5) : jamais
        une version sans statut. La clé primaire refuse une version déjà enregistrée, même en concurrence."""
        if (birth.strategy_id, birth.version) != (spec.strategy_id, spec.version) or birth.from_status is not None:
            raise LabRegistryError("la naissance porte sur cette version, sans statut précédent")
        if birth.decided_by != "LAB_AGENT":
            raise LabRegistryError("le laboratoire enregistre ses versions sous LAB_AGENT")

        def action(connection: Connection) -> None:
            insert_row(connection, "strategies", spec)
            insert_row(connection, "strategy_status_changes", birth, {"previous_change_id": None})

        self._write(action)

    def strategy_versions(self, strategy_id: str) -> list[StrategySpec]:
        rows = self._rows(
            "SELECT payload FROM lab.strategies WHERE strategy_id = :s ORDER BY created_at", {"s": strategy_id}
        )
        return [StrategySpec.model_validate_json(row.payload) for row in rows]

    def signal_strategies(self, signals: Iterable[str]) -> list[StrategySpec]:
        """Versions de toute stratégie qui emploie un de ces signaux, quelle que soit la version du composant."""
        wanted = sorted(signals)
        if not wanted:
            return []
        rows = self._rows(
            "SELECT s.payload FROM lab.strategies AS s WHERE EXISTS (SELECT 1 FROM "
            "jsonb_array_elements(CAST(s.payload AS jsonb) -> 'components') AS c (item) "
            "WHERE c.item ->> 'role' = 'SIGNAL' "
            "AND c.item ->> 'component_id' = ANY(:signals)) ORDER BY s.recorded_at, s.strategy_id, s.version",
            {"signals": wanted},
        )
        return [StrategySpec.model_validate_json(row.payload) for row in rows]

    def family_strategies(self, family: str) -> list[StrategySpec]:
        """Toutes les versions de la famille d'essais, retirées comprises, dans l'ordre d'enregistrement."""
        rows = self._rows(
            "SELECT payload FROM lab.strategies WHERE family = :f ORDER BY recorded_at, strategy_id, version",
            {"f": family},
        )
        return [StrategySpec.model_validate_json(row.payload) for row in rows]

    def experiment_specs(self, experiment_ids: Iterable[UUID]) -> dict[UUID, ExperimentSpec]:
        """Spécifications enregistrées des expériences demandées (les inconnues sont absentes du résultat)."""
        ids = list(dict.fromkeys(experiment_ids))
        if not ids:
            return {}
        rows = self._rows("SELECT payload FROM lab.experiments WHERE experiment_id = ANY(:ids)", {"ids": ids})
        specs = (ExperimentSpec.model_validate_json(row.payload) for row in rows)
        return {spec.experiment_id: spec for spec in specs}

    def status_head(self, strategy_id: str, version: str) -> UUID | None:
        rows = self._rows(
            "SELECT change_id FROM lab.strategy_status_changes WHERE strategy_id = :s AND version = :v "
            "ORDER BY seq DESC LIMIT 1",
            {"s": strategy_id, "v": version},
        )
        return rows[0].change_id if rows else None

    def _status(
        self, change: StrategyStatusChange, previous_change_id: UUID | None, owner: Mapping[str, Any] | None
    ) -> None:
        def action(connection: Connection) -> None:
            extra = {"previous_change_id": previous_change_id, **(owner or {})}
            insert_row(connection, "strategy_status_changes", change, extra)
            for experiment_id in change.evidence_experiment_ids:
                connection.execute(
                    text("INSERT INTO lab.strategy_status_evidence (change_id, experiment_id) VALUES (:c, :e)"),
                    {"c": change.change_id, "e": experiment_id},
                )

        self._write(action)

    def propose_status(self, change: StrategyStatusChange, previous_change_id: UUID | None) -> None:
        """Proposition du laboratoire : au plus ``LAB_CANDIDATE`` (ou retrait d'une stratégie restée au laboratoire).
        Un statut enregistré ne vaut jamais qualification."""
        if change.decided_by != "LAB_AGENT":
            raise LabRegistryError("le laboratoire ne propose que des changements LAB_AGENT")
        self._status(change, previous_change_id, None)

    def spec_sha256(self, strategy_id: str, version: str) -> str | None:
        """Empreinte de la spécification enregistrée (``strategy_spec_sha256`` d'une décision, ADR 0036)."""
        rows = self._rows(
            "SELECT payload_sha256 FROM lab.strategies WHERE strategy_id = :s AND version = :v",
            {"s": strategy_id, "v": version},
        )
        return str(rows[0].payload_sha256) if rows else None

    def record_owner_status(
        self, envelope: SignedEnvelope, public_keys: Mapping[str, Ed25519PublicKey], recorded_at: datetime
    ) -> str:
        """Enregistre une décision du propriétaire (connexion ``tia_ops``). La signature est vérifiée **avant** toute
        écriture, avec les seules clés ``owner-*`` de la configuration ; puis ``status_change_refusals`` contre la
        spécification enregistrée, la tête du journal et ``recorded_at`` (horloge du service). L'enveloppe est
        stockée telle quelle.

        Deux empreintes, deux rôles :
        - colonne ``owner_envelope_sha256`` : SHA-256 du **texte stocké** de l'enveloppe (intégrité du stockage,
          imposée par une contrainte de la base, recalculée par ``verified_status``) ;
        - valeur rendue à l'appelant : ``Verified.envelope_sha256``, SHA-256 de **ce qui est signé** (en-tête et
          charge canonique), identifiant de la décision signée, indépendant de la sérialisation stockée."""
        decision, signed_sha256 = open_owner_decision(envelope, public_keys)
        change = decision.as_status_change(change_id=uuid7(), decided_at=recorded_at)
        head = self.status_head(decision.strategy_id, decision.version)
        spec = self.spec_sha256(decision.strategy_id, decision.version)
        if spec is None:
            raise OwnerDecisionRefusedError(["version de stratégie absente du registre"])
        refusals = status_change_refusals(
            change, decision, spec_sha256=spec, head_change_id=head, recorded_at=recorded_at
        )
        if refusals := refusals or self._evidence_refusals(change, public_keys, recorded_at):
            raise OwnerDecisionRefusedError(refusals)
        text_ = envelope.model_dump_json()
        owner = {
            "owner_decision_id": decision.decision_id,
            "owner_envelope": text_,
            "owner_envelope_sha256": hashlib.sha256(text_.encode("utf-8")).hexdigest(),
        }
        self._status(change, head, owner)
        return signed_sha256

    def verified_status(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> VerifiedStatus:
        """Seule lecture d'un statut pour un consommateur : chaque ligne ``OWNER`` est revérifiée (empreinte,
        signature, concordance) ; une ligne qui échoue ne compte pas et l'anomalie, critique, est rendue et
        journalisée. Les preuves d'une version admise sont rejugées à chaque lecture : ``entry_block`` dit pourquoi ses
        entrées sont bloquées. Des preuves illisibles lèvent une erreur : le statut est alors indisponible."""
        result, entries = self._journal(strategy_id, version, public_keys)
        for anomaly in result.anomalies:
            _log.critical(
                "lab_status_unverified",
                strategy_id=strategy_id,
                version=version,
                change_id=str(anomaly.change_id),
                seq=anomaly.seq,
                reason=anomaly.reason,
            )
        if result.anomalies or result.status not in ADMITTED_STATUSES:
            return result
        blocked = entry_block(entries, self._evidence(strategy_id, version, entries))
        if blocked:
            _log.critical(
                "lab_admission_evidence_withdrawn", strategy_id=strategy_id, version=version, reasons=list(blocked)
            )
        return replace(result, entry_block=blocked)

    def _journal(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> tuple[VerifiedStatus, tuple[StatusEntry, ...]]:
        """Journal vérifié d'une version ; ses lignes ne sont rendues que s'il est intègre."""
        rows = self._rows(
            "SELECT change_id, seq, previous_change_id, payload, owner_decision_id, owner_envelope,"
            " owner_envelope_sha256, recorded_at FROM lab.strategy_status_changes"
            " WHERE strategy_id = :s AND version = :v ORDER BY seq",
            {"s": strategy_id, "v": version},
        )
        journal = [
            JournalRow(
                change_id=row.change_id,
                seq=row.seq,
                previous_change_id=row.previous_change_id,
                payload=row.payload,
                owner_decision_id=row.owner_decision_id,
                owner_envelope=row.owner_envelope,
                owner_envelope_sha256=row.owner_envelope_sha256,
            )
            for row in rows
        ]
        result = verify_status_journal(
            strategy_id, version, journal, self.spec_sha256(strategy_id, version), public_keys
        )
        if result.anomalies:
            return result, ()
        return result, tuple(
            StatusEntry(StrategyStatusChange.model_validate_json(row.payload), row.recorded_at) for row in rows
        )

    def _evidence(self, strategy_id: str, version: str, entries: Iterable[StatusEntry]) -> Evidence:
        """Tout ce que le registre sait des expériences que ces lignes citent. Les résultats se lisent avant les
        expositions, consignées avant eux : aucun résultat rendu ici n'a une exposition plus récente que la lecture."""
        strategy = [item for item in self.strategy_versions(strategy_id) if item.version == version]
        if not strategy:
            raise LabRegistryError("version de stratégie absente du registre")
        ids = list(dict.fromkeys(i for entry in entries for i in entry.change.evidence_experiment_ids))
        results = self._rows(
            "SELECT payload, run_id, recorded_at FROM lab.results WHERE experiment_id = ANY(:ids)"
            " ORDER BY recorded_at, result_id",
            {"ids": ids},
        )
        exposed: defaultdict[UUID, list[tuple[str, str]]] = defaultdict(list)
        for row in self._rows(
            "SELECT run_id, payload FROM lab.data_exposures WHERE run_id = ANY(:runs)",
            {"runs": [row.run_id for row in results if row.run_id is not None]},
        ):
            exposure = DataExposure.model_validate_json(row.payload)
            exposed[row.run_id].append((region_text(exposure.start), region_text(exposure.end)))
        return Evidence(
            strategy=strategy[0],
            experiments=self.experiment_specs(ids),
            results=tuple(
                RecordedResult(
                    ExperimentResult.model_validate_json(row.payload),
                    row.recorded_at,
                    tuple(exposed.get(row.run_id, ())),
                )
                for row in results
            ),
        )

    def _evidence_refusals(
        self, change: StrategyStatusChange, public_keys: Mapping[str, Ed25519PublicKey], recorded_at: datetime
    ) -> tuple[str, ...]:
        """Preuves d'une admission ou d'une qualification, jugées avant toute écriture (ADR 0036, amendement 1)."""
        if change.to_status not in ADMITTED_STATUSES:
            return ()
        status, journal = self._journal(change.strategy_id, change.version, public_keys)
        if status.anomalies:
            return ("intégrité du journal des statuts dégradée",)
        evidence = self._evidence(change.strategy_id, change.version, (*journal, StatusEntry(change, recorded_at)))
        return tuple(decision_refusals(change, journal, evidence, recorded_at=recorded_at))

    # --- mémoire et régimes -----------------------------------------------------------------------------------------

    def _cited_results(self, connection: Connection, experiment_ids: Iterable[UUID]) -> list[ExperimentResult]:
        rows = connection.execute(
            text("SELECT payload FROM lab.results WHERE experiment_id = ANY(:ids)"), {"ids": list(experiment_ids)}
        )
        return [ExperimentResult.model_validate_json(row.payload) for row in rows]

    def add_knowledge(self, entry: KnowledgeEntry) -> None:
        """Ajoute une révision. Une connaissance ``MARKET`` confirmée exige, pour chaque expérience citée, un résultat
        non invalidé ``SUPPORTED`` de prudence justifiée (``knowledge_refusals``), lu dans la même transaction après
        les règles de la base ; un refus annule tout."""

        def action(connection: Connection) -> None:
            extra = {"data_origin": _weakest(entry.data_origins)}
            insert_row(connection, "knowledge_revisions", entry, extra)
            for experiment_id in entry.evidence_experiment_ids:
                connection.execute(
                    text(
                        "INSERT INTO lab.knowledge_evidence (knowledge_id, revision, experiment_id) VALUES (:k, :r, :e)"
                    ),
                    {"k": entry.knowledge_id, "r": entry.revision, "e": experiment_id},
                )
            refusals = knowledge_refusals(entry, self._cited_results(connection, entry.evidence_experiment_ids))
            if refusals:
                raise LabRegistryError(" ; ".join(refusals))

        self._write(action)

    def add_regime_state(self, state: RegimeState) -> None:
        """Ajoute un état. Un modèle validé exige un résultat non invalidé ``SUPPORTED`` de prudence justifiée de son
        expérience (``regime_refusals``) ; un refus annule tout."""

        def action(connection: Connection) -> None:
            insert_row(connection, "regime_states", state)
            cited = () if state.experiment_id is None else (state.experiment_id,)
            refusals = regime_refusals(state, self._cited_results(connection, cited))
            if refusals:
                raise LabRegistryError(" ; ".join(refusals))

        self._write(action)
