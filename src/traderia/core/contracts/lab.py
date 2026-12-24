"""AI Research Lab : contrats du laboratoire, figés en v1 au jalon 2.1 (ADR 0035 ; toute modification par ADR).

Huit messages, tous immuables et en ajout seul :

- **catalogue des données** : ``DatasetDescriptor`` (jeu de données versionné, empreinte, licence, provenance) et
  ``DataQualityReport`` (contrôle qualité d'une version précise) ;
- **registre d'expériences** : ``ExperimentSpec`` (préenregistrement avant tout lancement) et ``ExperimentResult``
  (résultat positif, négatif, futile, interrompu ou invalidé, toujours conservé, avec ses empreintes de
  reproductibilité) ;
- **bibliothèque de stratégies** : ``StrategySpec`` (version figée décrite par composants et paramètres bornés) et
  ``StrategyStatusChange`` (journal des statuts : le laboratoire propose au plus ``LAB_CANDIDATE`` ; l'admission en
  démo et la qualification restent des actes du propriétaire) ;
- **mémoire** : ``KnowledgeEntry`` (connaissance versionnée, rattachée à ses preuves) et ``RegimeState`` (état de
  régime publié en lecture pour l'agent, lot 3).

Provenance (ADR 0010) : un résultat hérite de la provenance la plus faible de ses entrées (``weakest_origin``) ;
``SIMULATED`` n'est jamais une preuve. Aucun contrat de ce module ne transporte de prévision de rentabilité : un
résultat historique reste une mesure sur le passé.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from typing import Annotated, ClassVar, Final, Literal
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from .base import AccountRef, ContractModel, LongText, Sha256Hex, ShortText, Slug, Symbol, UtcDatetime, Version
from .enums import XM_ORIGINS, Approach, AssetClass, DataOrigin, StrategyHorizon, ValidationStatus
from .market import Timeframe

# --- provenance ---------------------------------------------------------------------------------------------------

ORIGIN_STRENGTH: Final[dict[DataOrigin, int]] = {
    DataOrigin.SIMULATED: 0,
    DataOrigin.EXTERNAL_HISTORICAL: 1,
    DataOrigin.XM_DEMO: 2,
    DataOrigin.XM_REAL: 3,
}
"""Force probante d'une provenance : un résultat dérivé hérite de la plus faible de ses entrées (ADR 0010)."""


def weakest_origin(origins: Iterable[DataOrigin]) -> DataOrigin:
    """Provenance la plus faible d'un ensemble non vide."""
    items = tuple(origins)
    if not items:
        raise ValueError("au moins une provenance")
    return min(items, key=ORIGIN_STRENGTH.__getitem__)


def _any_simulated(origins: Iterable[DataOrigin]) -> bool:
    """Une seule entrée simulée suffit à disqualifier une preuve (provenance la plus faible, ADR 0010 et 0034)."""
    return any(origin is DataOrigin.SIMULATED for origin in origins)


Actor = Literal["LAB_AGENT", "OWNER", "SYSTEM"]
HypothesisOrigin = Literal[
    "DATA",  # régularité observée dans les données
    "LITERATURE",  # publication ou fiche de lecture
    "FAILURE",  # analyse d'un échec d'expérience
    "POSTMORTEM",  # autopsie de trades
    "MISSED_OPPORTUNITY",  # signaux non pris comparés à leur issue
    "VARIANT",  # variante d'une stratégie existante
    "REPLICATION",  # reproduction d'un résultat (par exemple research/sim_v2)
    "OWNER",  # proposée par le propriétaire
]
FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]
Unit = Annotated[float, Field(ge=0, le=1)]
_PARAMETER_NAME = r"^[a-z][a-z0-9_]{0,47}$"
ParameterName = Annotated[str, Field(pattern=_PARAMETER_NAME)]

# --- catalogue des données ----------------------------------------------------------------------------------------

DatasetKind = Literal["BARS", "TICKS", "SPREADS", "CALENDAR", "SYMBOL_SPECS", "TRADES"]

PRICE_SOURCE_PREFIX: Final = {
    DataOrigin.XM_DEMO: "xm-demo",
    DataOrigin.XM_REAL: "xm-real",
    DataOrigin.EXTERNAL_HISTORICAL: "ext-",
    DataOrigin.SIMULATED: "sim-",
}
"""Préfixe obligatoire de la source de prix selon la provenance : une source externe ou simulée ne peut pas porter
le nom d'un flux XM."""


def _check_price_source(price_source: str, origin: DataOrigin) -> None:
    if not price_source.startswith(PRICE_SOURCE_PREFIX[origin]):
        raise ValueError(f"source de prix {origin.value} : préfixe « {PRICE_SOURCE_PREFIX[origin]} » attendu")


Claim = Literal["MARKET", "TECHNICAL", "SYNTHETIC"]
"""Nature d'une affirmation (ADR 0035 §2.6).

- ``MARKET`` : sur les marchés réels (rentabilité, avantage, comportement d'un instrument, régime) ; aucune donnée
  ``SIMULATED`` ne la soutient ni ne la confirme.
- ``TECHNICAL`` : exactitude d'un calcul ou d'une chaîne, puissance statistique, calibrage d'une méthode, robustesse
  d'un outil ; peut conclure sur données simulées.
- ``SYNTHETIC`` : hypothèse explicitement synthétique, sur données simulées seulement.

Une affirmation ``TECHNICAL`` ou ``SYNTHETIC`` ne sert jamais de preuve à une affirmation ``MARKET``, à un changement
de statut de stratégie ni à un certificat (règle du registre, jalon 2.2)."""


def _check_claim(claim: Claim, origins: Iterable[DataOrigin]) -> None:
    listed = tuple(origins)
    if claim == "SYNTHETIC" and any(origin is not DataOrigin.SIMULATED for origin in listed):
        raise ValueError("une hypothèse synthétique repose sur des données SIMULATED seulement")


class DatasetLicence(ContractModel):
    """Droits d'usage d'un jeu de données externe, vérifiés avant l'import et appuyés sur une preuve."""

    licence: ShortText  # nom de la licence ou constat (« aucune licence déclarée », conditions d'utilisation)
    evidence: ShortText  # référence de la preuve : URL, document, date de lecture des conditions
    checked_at: UtcDatetime
    checked_by: Literal["OWNER", "LAB_AGENT"]
    research_use: bool  # usage pour la recherche et le backtest
    storage: bool  # conservation d'une copie locale
    redistribution: bool = False
    ai_transmission: bool = False  # transmission à un fournisseur de modèles d'IA
    restrictions: ShortText = ""


class GeneratorSpec(ContractModel):
    """Générateur déterministe d'un jeu ``SIMULATED`` : même générateur, même version, même graine, mêmes
    paramètres = mêmes données, octet pour octet."""

    generator: Slug
    generator_version: Version
    seed: Annotated[int, Field(ge=0, lt=2**63)]
    parameters: dict[str, JsonValue]


class DatasetFile(ContractModel):
    path: Annotated[str, Field(min_length=1, max_length=300, pattern=r"^[A-Za-z0-9._#=/\-]+$")]  # relatif, « / »
    sha256: Sha256Hex
    rows: Annotated[int, Field(ge=0)]
    size_bytes: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def _relative(self) -> DatasetFile:
        if self.path.startswith("/") or ".." in self.path.split("/"):
            raise ValueError("chemin relatif à la racine du jeu de données, sans remontée")
        return self


COMPANION_ROOT: Final = "server_times"  # racine unique et fermée des fichiers compagnons (ADR 0053)
_COMPANION_PREFIX: Final = "companion:"  # « : » est refusé dans ``DatasetFile.path`` : aucune collision possible


def dataset_content_digest(files: Iterable[DatasetFile], companions: Iterable[DatasetFile] = ()) -> str:
    """Empreinte d'un jeu de données : SHA-256 des lignes ``chemin<TAB>empreinte<LF>`` triées. Elle ne dépend ni de
    l'ordre d'écriture ni de l'horodatage des fichiers. Les compagnons (ADR 0053) rejoignent la même liste triée, leurs
    lignes portant le préfixe ``companion:`` ; sans compagnon, rien ne s'ajoute et les octets sont ceux d'avant."""
    lines = [f"{item.path}\t{item.sha256}\n" for item in files]
    lines += [f"{_COMPANION_PREFIX}{item.path}\t{item.sha256}\n" for item in companions]
    return hashlib.sha256("".join(sorted(lines)).encode("utf-8")).hexdigest()


class DatasetDescriptor(ContractModel):
    """Version figée d'un jeu de données du laboratoire (instantané) : une nouvelle donnée fait une nouvelle version.

    Version 2 (ADR 0053) : ``companion_files``, facultatif, **écrit même vide** (``[]``) ; ses fichiers entrent dans
    ``content_sha256`` mais jamais dans ``row_count``.

    ``acquired_at`` est l'instant où le laboratoire a disposé de l'instantané : il borne la date de connaissance des
    modèles d'IA évalués dessus (REFERENCE §11.3). La disponibilité ligne à ligne (clôture d'une barre) reste portée
    par chaque ligne du magasin (``available_at``)."""

    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0053 : champ companion_files ; contrat non signé

    dataset_id: Slug
    version: Version
    title: Annotated[str, Field(min_length=1, max_length=200)]
    data_origin: DataOrigin
    kind: DatasetKind
    symbols: tuple[Symbol, ...] = ()
    timeframe: Timeframe | None = None
    period_start: UtcDatetime
    period_end: UtcDatetime  # exclue
    acquired_at: UtcDatetime
    adapter: Slug  # adaptateur d'import ou générateur qui a produit l'instantané
    adapter_version: Version
    source_ref: ShortText  # référence de la source (URL publique, chemin, compte de démo) ; jamais un secret
    account_ref: AccountRef  # partition du magasin : compte XM, ou étiquette de la source externe ou simulée
    price_source: Slug  # flux de prix, stable d'une version et d'un nom de jeu à l'autre (segments scellés)
    time_basis: ShortText  # convention horaire de la source et conversion appliquée vers l'UTC
    licence: DatasetLicence | None = None
    generator: GeneratorSpec | None = None
    files: Annotated[tuple[DatasetFile, ...], Field(min_length=1)]
    source_files: tuple[DatasetFile, ...] = ()  # fichiers bruts reçus (chemin relatif à la source), avant import
    companion_files: tuple[DatasetFile, ...] = ()  # ADR 0053 : sous ``server_times/``, relatifs à la version
    row_count: Annotated[int, Field(ge=0)]
    content_sha256: Sha256Hex
    supersedes_version: Version | None = None
    notes: LongText = ""

    @model_validator(mode="after")
    def _coherence(self) -> DatasetDescriptor:
        if self.period_end <= self.period_start:
            raise ValueError("période vide")
        if self.acquired_at < self.period_end:
            raise ValueError("un instantané ne contient que des données déjà disponibles à son acquisition")
        if (self.kind == "BARS") != (self.timeframe is not None):
            raise ValueError("une unité de temps pour les barres, et pour elles seules")
        if self.kind in ("BARS", "TICKS", "SPREADS", "SYMBOL_SPECS") and not self.symbols:
            raise ValueError("symboles à nommer")
        if len(set(self.symbols)) != len(self.symbols):
            raise ValueError("symbole en double")
        simulated = self.data_origin is DataOrigin.SIMULATED
        if simulated != (self.generator is not None):
            raise ValueError("un générateur décrit un jeu SIMULATED, et lui seul")
        if self.data_origin is DataOrigin.EXTERNAL_HISTORICAL:
            licence = self.licence
            if licence is None or not (licence.research_use and licence.storage):
                raise ValueError("historique externe : droits de recherche et de conservation prouvés avant l'import")
            if licence.checked_by != "OWNER":
                raise ValueError("historique externe : droits vérifiés par le propriétaire")
        return self

    @model_validator(mode="after")
    def _source_coherence(self) -> DatasetDescriptor:
        _check_price_source(self.price_source, self.data_origin)
        return self

    @model_validator(mode="after")
    def _files_coherence(self) -> DatasetDescriptor:
        for listing in (self.files, self.source_files, self.companion_files):
            paths = [item.path for item in listing]
            if len(set(paths)) != len(paths):
                raise ValueError("fichier en double")
        for companion in self.companion_files:
            if not companion.path.startswith(f"{COMPANION_ROOT}/") or companion.path == f"{COMPANION_ROOT}/":
                raise ValueError(f"fichier compagnon sous {COMPANION_ROOT}/ seulement (ADR 0053)")
        if sum(item.rows for item in self.files) != self.row_count:
            raise ValueError("row_count différent de la somme des fichiers")
        if dataset_content_digest(self.files, self.companion_files) != self.content_sha256:
            raise ValueError("content_sha256 ne correspond pas aux fichiers (dataset_content_digest)")
        if self.supersedes_version is not None and _version_key(self.supersedes_version) >= _version_key(self.version):
            raise ValueError("une version remplace une version antérieure")
        return self


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


QualityCheck = Literal[
    "GAP",  # trou hors fermeture attendue du marché
    "DUPLICATE",  # même clé, une ou plusieurs fois
    "NON_MONOTONIC",  # horodatages qui reculent dans un fichier
    "MISALIGNED",  # ouverture de barre non alignée sur l'unité de temps
    "INVALID_ROW",  # ligne refusée par le contrat (prix nul, barre incohérente, ask < bid)
    "OUTLIER",  # variation aberrante (écart robuste)
    "STALE",  # prix figé sur une longue suite
    "OUT_OF_SESSION",  # activité pendant une fermeture attendue (fin de semaine)
    "SPREAD_ANOMALY",  # spread nul, absent ou extrême
    "VOLUME_ANOMALY",  # volume nul ou extrême
    "TIMEZONE",  # convention horaire douteuse (motif d'ouverture ou de fermeture décalé)
    "COVERAGE",  # période annoncée non couverte
]
QualitySeverity = Literal["INFO", "WARNING", "ERROR"]
QualityVerdict = Literal["PASS", "WARN", "FAIL"]


class QualityFinding(ContractModel):
    check: QualityCheck
    severity: QualitySeverity
    symbol: Symbol | None = None
    count: Annotated[int, Field(ge=1)]
    first_at: UtcDatetime | None = None
    last_at: UtcDatetime | None = None
    detail: ShortText

    @model_validator(mode="after")
    def _coherence(self) -> QualityFinding:
        if self.first_at is not None and self.last_at is not None and self.last_at < self.first_at:
            raise ValueError("last_at avant first_at")
        return self


def quality_verdict(findings: Iterable[QualityFinding]) -> QualityVerdict:
    """FAIL dès une erreur, WARN dès un avertissement, PASS sinon (les constats INFO ne dégradent rien)."""
    severities = {finding.severity for finding in findings}
    if "ERROR" in severities:
        return "FAIL"
    return "WARN" if "WARNING" in severities else "PASS"


class DataQualityReport(ContractModel):
    """Contrôle qualité d'une version précise d'un jeu de données (liée par son empreinte)."""

    report_id: UUID
    dataset_id: Slug
    dataset_version: Version
    content_sha256: Sha256Hex
    data_origin: DataOrigin
    checked_at: UtcDatetime
    checker_version: Version
    rows_checked: Annotated[int, Field(ge=0)]
    thresholds: dict[str, JsonValue]  # seuils appliqués, pour rejouer le contrôle à l'identique
    findings: tuple[QualityFinding, ...] = ()
    verdict: QualityVerdict

    @model_validator(mode="after")
    def _coherence(self) -> DataQualityReport:
        if self.verdict != quality_verdict(self.findings):
            raise ValueError("verdict incohérent avec la gravité des constats (quality_verdict)")
        return self


# --- registre d'expériences ---------------------------------------------------------------------------------------

ExperimentKind = Literal[
    "STRATEGY_BACKTEST",
    "STRATEGY_FORWARD",  # suivi prospectif sur données XM arrivées après l'enregistrement, sans réoptimisation
    "EVENT_STUDY",
    "REGIME",
    "SEASONALITY",
    "SOURCE_CONTRIBUTION",
    "MODEL_COMPARISON",
    "DECAY_CHECK",
    "MISSED_OPPORTUNITIES",
    "TRADE_POSTMORTEM",
    "REPLICATION",
    "OTHER",
]
STRATEGY_KINDS: Final = frozenset({"STRATEGY_BACKTEST", "STRATEGY_FORWARD"})
Purpose = Literal[
    "EXPLORATORY",  # trier de nombreuses hypothèses (Benjamini-Hochberg) ; ne conclut jamais à une qualification
    "CONFIRMATORY",  # confirmer sur un test scellé jamais ouvert (Holm) ; reste une mesure du passé
    "PROSPECTIVE",  # qualification prospective sur données XM postérieures à l'enregistrement (Holm)
    "DESCRIPTIVE",  # étude sans test : régularités, profils, autopsies
]
SampleUnit = Literal["TRADES", "OBSERVATIONS", "TRADING_DAYS", "EVENTS"]

MIN_STRESS_SPREAD_MULTIPLIER: Final = Decimal("1.5")
"""Porte 2 (REFERENCE §16) : le gain net reste positif avec des spreads multipliés par 1,5 ; plancher non négociable."""
MIN_STRESS_COST_MARKUP: Final = Decimal("0.25")
"""Écart démo et réel (REFERENCE §16) : coûts majorés de 25 % ; plancher non négociable."""


def _check_unique(values: tuple[str, ...], what: str) -> None:
    if len(set(values)) != len(values):
        raise ValueError(f"{what} en double")


class DatasetRef(ContractModel):
    """Référence exacte à une version du catalogue : l'empreinte fige le contenu utilisé ; la source de prix et les
    instruments (recopiés du descripteur, vérifiés par le registre) identifient les segments scellés."""

    dataset_id: Slug
    version: Version
    content_sha256: Sha256Hex
    data_origin: DataOrigin
    price_source: Slug
    symbols: tuple[Symbol, ...] = ()

    @model_validator(mode="after")
    def _coherence(self) -> DatasetRef:
        _check_price_source(self.price_source, self.data_origin)
        _check_unique(self.symbols, "symbole")
        return self


class ChronologicalSplit(ContractModel):
    """Séparation chronologique préenregistrée : entraînement ``[start, train_end)``, validation
    ``[train_end, validation_end)`` (éventuellement vide), test scellé ``[validation_end, end)``, ouvert une seule
    fois, après le choix final. Un embargo (en jours de trading) sépare les segments.

    ``holdout_id`` nomme le segment scellé ; ``holdout_symbols`` en donne les instruments. Le segment s'identifie par
    son contenu (``ExperimentSpec.sealed_segment``), jamais par son nom (ADR 0035 §2.5)."""

    holdout_id: Slug
    holdout_symbols: Annotated[tuple[Symbol, ...], Field(min_length=1)]
    start: UtcDatetime
    train_end: UtcDatetime
    validation_end: UtcDatetime
    end: UtcDatetime
    embargo_trading_days: Annotated[int, Field(ge=0, le=60)] = 0

    @model_validator(mode="after")
    def _coherence(self) -> ChronologicalSplit:
        if not (self.start < self.train_end <= self.validation_end < self.end):
            raise ValueError("segments chronologiques : start < train_end <= validation_end < end")
        _check_unique(self.holdout_symbols, "instrument du segment scellé")
        return self


class SealedSegment(ContractModel):
    """Segment scellé identifié par son **contenu** (ADR 0035 §2.5) : jeux de données, sources de prix, instruments
    et période ``[start, end)``. Forme canonique (listes triées, sans doublon) : deux déclarations du même contenu sont
    égales, quel que soit leur nom (``holdout_id``, conservé pour la lecture).

    Règle du registre global (jalon 2.2, en ajout seul) : l'ouverture est consignée avant toute lecture des données ;
    un segment ouvert, et tout segment qui le chevauche (``segments_overlap``), ne sert plus à aucune confirmation,
    réplication comprise, seulement à l'exploration déclarée comme telle."""

    holdout_id: Slug
    dataset_ids: Annotated[tuple[Slug, ...], Field(min_length=1)]
    price_sources: Annotated[tuple[Slug, ...], Field(min_length=1)]
    symbols: Annotated[tuple[Symbol, ...], Field(min_length=1)]
    start: UtcDatetime
    end: UtcDatetime  # exclue

    @model_validator(mode="after")
    def _coherence(self) -> SealedSegment:
        if self.end <= self.start:
            raise ValueError("segment scellé vide")
        for values in (self.dataset_ids, self.price_sources, self.symbols):
            if list(values) != sorted(set(values)):
                raise ValueError("segment scellé : listes triées et sans doublon (forme canonique)")
        return self


def segments_overlap(first: SealedSegment, second: SealedSegment) -> bool:
    """Vrai si les deux segments partagent des données : même jeu de données ou même source de prix, au moins un
    instrument commun et une période commune. Les noms ne comptent pas."""
    same_prices = bool(set(first.dataset_ids) & set(second.dataset_ids)) or bool(
        set(first.price_sources) & set(second.price_sources)
    )
    same_instruments = bool(set(first.symbols) & set(second.symbols))
    return same_prices and same_instruments and first.start < second.end and second.start < first.end


class PrimaryTest(ContractModel):
    """Test principal, unique et préenregistré. Exploration : Benjamini-Hochberg ; confirmation et qualification
    prospective : Holm (REFERENCE §16). Seul ce test peut conclure ; les autres indicateurs sont descriptifs."""

    metric: Slug
    statistic: Slug  # par exemple « mean-r-t-test », « paired-diff-t-test », « block-bootstrap-mean »
    alternative: Literal["GREATER", "LESS", "TWO_SIDED"]
    null_value: FiniteFloat = 0.0
    alpha: Annotated[float, Field(gt=0, le=0.2)]
    correction: Literal["HOLM", "BENJAMINI_HOCHBERG"]


class CostStress(ContractModel):
    """Scénarios de coûts majorés, imposés à toute expérience de stratégie ; les planchers ne s'abaissent pas."""

    spread_multiplier: Decimal = MIN_STRESS_SPREAD_MULTIPLIER
    cost_markup: Decimal = MIN_STRESS_COST_MARKUP

    @model_validator(mode="after")
    def _floors(self) -> CostStress:
        if self.spread_multiplier < MIN_STRESS_SPREAD_MULTIPLIER:
            raise ValueError("spreads multipliés par 1,5 au moins")
        if self.cost_markup < MIN_STRESS_COST_MARKUP:
            raise ValueError("coûts majorés de 25 % au moins")
        return self


class RandomWitnessDeclaration(ContractModel):
    """Paramètres du témoin aléatoire fixés avant l'essai (critère R7 de la validation v2 ; ADR 0047). Le laboratoire
    en tire la configuration du ``RandomWitness`` correspondant, comparée à celle du témoin employé."""

    timeframe: Timeframe
    lookback: Annotated[int, Field(ge=1, strict=True)]  # strict : un booléen ou un texte est refusé
    probability: Annotated[Decimal, Field(gt=0, le=1, allow_inf_nan=False)]
    stop_ranges: Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]
    target_ranges: Annotated[Decimal, Field(gt=0, allow_inf_nan=False)] | None  # None : pas d'objectif


class ExperimentSpec(ContractModel):
    """Préenregistrement : tout est fixé avant le premier résultat, graine comprise. ``spec_sha256`` est
    l'empreinte de la forme canonique (``traderia.core.signing.canonical_json``) de la spécification sans ce champ,
    calculée par le registre ; elle lie chaque résultat à la spécification exacte.

    Version 2 (ADR 0047) : ``random_witness``, facultatif, **omis de toute forme sérialisée quand il vaut ``None``** ;
    une spécification sans témoin garde ainsi ses empreintes d'avant (``spec_sha256``, ``payload_sha256``)."""

    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0047 : champ facultatif random_witness ; contrat non signé

    experiment_id: UUID
    registered_at: UtcDatetime
    registered_by: Actor
    title: Annotated[str, Field(min_length=1, max_length=200)]
    kind: ExperimentKind
    hypothesis: Annotated[str, Field(min_length=1, max_length=4000)]
    hypothesis_origin: HypothesisOrigin
    knowledge_ids: tuple[UUID, ...] = ()  # connaissances (hypothèses) mises à l'épreuve
    parent_experiment_id: UUID | None = None  # variante, réplication ou suite d'un échec
    family: Slug  # famille de tests : correction des comparaisons multiples et nombre d'essais du Sharpe dégonflé
    purpose: Purpose
    claim: Claim = "MARKET"  # nature de l'affirmation éprouvée ; MARKET, la plus exigeante, par défaut
    primary_test: PrimaryTest | None = None
    metrics: Annotated[tuple[Slug, ...], Field(min_length=1)]  # tous les indicateurs calculés, principal compris
    strategy_id: Slug | None = None
    strategy_version: Version | None = None
    model_refs: tuple[Annotated[str, Field(min_length=1, max_length=120)], ...] = ()
    data_origins: Annotated[tuple[DataOrigin, ...], Field(min_length=1)]
    datasets: tuple[DatasetRef, ...] = ()
    split: ChronologicalSplit | None = None
    sample_description: Annotated[str, Field(min_length=1, max_length=4000)]
    min_sample: Annotated[int, Field(ge=1)]
    min_sample_unit: SampleUnit
    success_criteria: Annotated[str, Field(min_length=1, max_length=4000)]
    failure_criteria: Annotated[str, Field(min_length=1, max_length=4000)]
    futility_rule: Annotated[str, Field(min_length=1, max_length=500)]
    cost_assumptions: ShortText = ""
    cost_stress: CostStress | None = None
    seed: Annotated[int, Field(ge=0, lt=2**63)]
    compute_budget_seconds: Annotated[int, Field(gt=0)] | None = None
    model_budget_usd: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)] = Decimal(0)
    random_witness: RandomWitnessDeclaration | None = Field(default=None, exclude_if=lambda v: v is None)
    spec_sha256: Sha256Hex | None = None

    @model_validator(mode="after")
    def _witness_coherence(self) -> ExperimentSpec:
        if self.random_witness is not None and self.kind != "STRATEGY_BACKTEST":
            raise ValueError("le témoin aléatoire (R7) ne se déclare que pour un STRATEGY_BACKTEST")
        return self

    @model_validator(mode="after")
    def _test_coherence(self) -> ExperimentSpec:
        if len(set(self.metrics)) != len(self.metrics):
            raise ValueError("indicateur en double")
        test = self.primary_test
        if self.purpose == "DESCRIPTIVE":
            if test is not None:
                raise ValueError("une étude descriptive n'a pas de test principal")
        else:
            if test is None:
                raise ValueError("exploration, confirmation et qualification préenregistrent leur test principal")
            if test.metric not in self.metrics:
                raise ValueError("l'indicateur du test principal figure dans metrics")
            expected = "BENJAMINI_HOCHBERG" if self.purpose == "EXPLORATORY" else "HOLM"
            if test.correction != expected:
                raise ValueError("exploration : Benjamini-Hochberg ; confirmation et qualification : Holm")
        if (self.purpose == "PROSPECTIVE") != (self.kind == "STRATEGY_FORWARD"):
            raise ValueError("la qualification prospective est le suivi STRATEGY_FORWARD, et lui seul")
        return self

    @model_validator(mode="after")
    def _claim_coherence(self) -> ExperimentSpec:
        _check_claim(self.claim, self.data_origins)
        if self.purpose == "CONFIRMATORY":
            if self.claim == "MARKET" and _any_simulated(self.data_origins):
                raise ValueError("une confirmation sur les marchés ne repose jamais sur des données SIMULATED")
            if self.split is None:
                raise ValueError("toute confirmation, réplication comprise, exige un segment scellé jamais ouvert")
        if self.purpose == "PROSPECTIVE" and self.claim != "MARKET":
            raise ValueError("la qualification prospective est une affirmation sur les marchés (MARKET)")
        return self

    def sealed_segment(self) -> SealedSegment | None:
        """Segment scellé de l'expérience, identifié par son contenu : tous ses jeux de données et leurs sources de
        prix (règle prudente), les instruments du segment et sa période ``[validation_end, end)``."""
        if self.split is None:
            return None
        return SealedSegment(
            holdout_id=self.split.holdout_id,
            dataset_ids=tuple(sorted({ref.dataset_id for ref in self.datasets})),
            price_sources=tuple(sorted({ref.price_source for ref in self.datasets})),
            symbols=tuple(sorted(self.split.holdout_symbols)),
            start=self.split.validation_end,
            end=self.split.end,
        )

    @model_validator(mode="after")
    def _data_coherence(self) -> ExperimentSpec:
        if len(set(self.data_origins)) != len(self.data_origins):
            raise ValueError("provenance en double")
        for ref in self.datasets:
            if ref.data_origin not in self.data_origins:
                raise ValueError("chaque jeu de données a sa provenance déclarée dans data_origins")
        if len({(ref.dataset_id, ref.version) for ref in self.datasets}) != len(self.datasets):
            raise ValueError("jeu de données en double")
        if self.kind == "STRATEGY_FORWARD":
            if not set(self.data_origins) <= XM_ORIGINS:
                raise ValueError("le suivi prospectif se mesure sur données XM")
            if self.split is not None:
                raise ValueError("le suivi prospectif n'a pas de séparation : toutes ses données sont futures")
        else:
            if not self.datasets:
                raise ValueError("une expérience rétrospective cite les versions exactes de ses jeux de données")
            if {ref.data_origin for ref in self.datasets} != set(self.data_origins):
                raise ValueError("data_origins = provenances des jeux de données cités")
        if self.split is not None:
            available = {symbol for ref in self.datasets for symbol in ref.symbols}
            if not set(self.split.holdout_symbols) <= available:
                raise ValueError("les instruments du segment scellé figurent dans les jeux de données cités")
        return self

    @model_validator(mode="after")
    def _kind_coherence(self) -> ExperimentSpec:
        if self.kind in STRATEGY_KINDS:
            if self.strategy_id is None or self.strategy_version is None:
                raise ValueError("une expérience de stratégie vise une version précise")
            if not self.cost_assumptions or self.cost_stress is None:
                raise ValueError("une expérience de stratégie déclare ses coûts et ses scénarios majorés")
            if self.min_sample_unit != "TRADES":
                raise ValueError("une expérience de stratégie compte son échantillon en trades")
        elif self.strategy_version is not None and self.strategy_id is None:
            raise ValueError("strategy_version sans strategy_id")
        if self.kind == "STRATEGY_BACKTEST" and self.split is None:
            raise ValueError("un backtest de stratégie préenregistre sa séparation chronologique et son test scellé")
        if self.kind == "MODEL_COMPARISON" and len(self.model_refs) < 2:
            raise ValueError("une comparaison de modèles en nomme au moins deux")
        return self


class Estimate(ContractModel):
    """Estimation ponctuelle de l'indicateur principal et son intervalle de confiance."""

    value: FiniteFloat
    ci_low: FiniteFloat
    ci_high: FiniteFloat
    ci_level: Annotated[float, Field(gt=0, lt=1)]
    sidedness: Literal["ONE_SIDED_LOWER", "ONE_SIDED_UPPER", "TWO_SIDED"] = "TWO_SIDED"

    @model_validator(mode="after")
    def _coherence(self) -> Estimate:
        if not self.ci_low <= self.value <= self.ci_high:
            raise ValueError("ci_low <= value <= ci_high")
        return self


class ReproducibilityRecord(ContractModel):
    """Tout ce qu'il faut pour rejouer un résultat à l'identique (jalon 2.2)."""

    spec_sha256: Sha256Hex
    code_ref: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")]  # commit git complet
    code_dirty: bool  # arbre de travail modifié : résultat non reproductible, jamais concluant
    config_sha256: Sha256Hex
    dataset_sha256s: tuple[Sha256Hex, ...] = ()
    seed: Annotated[int, Field(ge=0, lt=2**63)]
    environment_sha256: Sha256Hex  # verrou des dépendances (uv.lock), version de Python, plateforme
    python_version: Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+")]
    platform: Annotated[str, Field(min_length=1, max_length=120)]


CostScenario = Literal["REALISTIC", "SPREAD_STRESS", "COST_MARKUP", "COMBINED_STRESS"]


class CostScenarioResult(ContractModel):
    """Résultat d'une stratégie sous un scénario de coûts. Le scénario réaliste (coûts estimés, multiplicateurs
    neutres) et les scénarios majorés de robustesse sont tous conservés, jamais remplacés l'un par l'autre."""

    scenario: CostScenario
    spread_multiplier: Annotated[Decimal, Field(ge=1, allow_inf_nan=False)]
    cost_markup: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]
    n_observations: Annotated[int, Field(ge=0)]
    metrics: dict[str, JsonValue]
    estimate: Estimate | None = None

    @model_validator(mode="after")
    def _coherence(self) -> CostScenarioResult:
        neutral = (self.spread_multiplier == 1, self.cost_markup == 0)
        expected = {
            "REALISTIC": (True, True),
            "SPREAD_STRESS": (False, True),
            "COST_MARKUP": (True, False),
            "COMBINED_STRESS": (False, False),
        }[self.scenario]
        if neutral != expected:
            raise ValueError("multiplicateurs incohérents avec le scénario de coûts")
        return self


ResultStatus = Literal[
    "COMPLETED",  # menée à terme
    "FUTILE",  # arrêtée par sa règle de futilité
    "ABORTED",  # interrompue (erreur, budget épuisé, données invalides)
    "ABANDONED",  # retirée avant toute exécution : l'essai reste compté dans sa famille
    "INVALIDATED",  # invalide un résultat antérieur (biais découvert), qui reste au registre
]


class ExperimentResult(ContractModel):
    """Résultat d'une expérience préenregistrée, conservé quel qu'il soit : positif, négatif, futile, interrompu,
    abandonné ou invalidé (un résultat invalidé reste au registre et cite celui qu'il invalide). Un résultat ne prédit
    rien : il mesure le passé, ou une période prospective, sur des données de provenance déclarée ; aucune rentabilité
    réelle ne s'en déduit sans la qualification prospective et les portes du projet."""

    result_id: UUID
    experiment_id: UUID
    completed_at: UtcDatetime
    status: ResultStatus
    decision: Literal["SUPPORTED", "NOT_SUPPORTED", "INCONCLUSIVE"]
    claim: Claim = "MARKET"  # celle de la spécification (vérifié par le registre)
    n_observations: Annotated[int, Field(ge=0)]
    n_unit: SampleUnit
    metrics: dict[str, JsonValue]
    estimate: Estimate | None = None
    cost_scenarios: tuple[CostScenarioResult, ...] = ()
    p_value: Annotated[float, Field(ge=0, le=1)] | None = None
    adjusted_p_value: Annotated[float, Field(ge=0, le=1)] | None = None
    correction: Literal["HOLM", "BENJAMINI_HOCHBERG", "NONE"] = "NONE"
    family_size: Annotated[int, Field(ge=1)] | None = None  # tests de la famille comptés, échecs compris
    opened_holdout: SealedSegment | None = None  # segment scellé ouvert, par son contenu (ouverture consignée avant)
    data_origins: Annotated[tuple[DataOrigin, ...], Field(min_length=1)]
    reproducibility: ReproducibilityRecord | None = None  # absent seulement pour un essai abandonné avant exécution
    supersedes_result_id: UUID | None = None
    analysis: Annotated[str, Field(min_length=1, max_length=4000)]  # lecture du résultat, causes d'un échec
    artifacts: tuple[Annotated[str, Field(max_length=300)], ...] = ()
    notes: LongText = ""

    @property
    def evidence_origin(self) -> DataOrigin:
        return weakest_origin(self.data_origins)

    @model_validator(mode="after")
    def _execution_coherence(self) -> ExperimentResult:
        if (self.status == "ABANDONED") == (self.reproducibility is not None):
            raise ValueError("empreintes de reproductibilité pour tout essai exécuté, aucune pour un abandon")
        if self.status == "ABANDONED" and (self.n_observations or self.opened_holdout or self.cost_scenarios):
            raise ValueError("un essai abandonné n'a rien observé ni ouvert")
        scenarios = [item.scenario for item in self.cost_scenarios]
        if len(set(scenarios)) != len(scenarios):
            raise ValueError("scénario de coûts en double")
        if scenarios and ("REALISTIC" not in scenarios or len(scenarios) < 2):
            raise ValueError("scénario réaliste et au moins un scénario majoré, conservés ensemble")
        return self

    @model_validator(mode="after")
    def _decision_coherence(self) -> ExperimentResult:
        if self.decision == "SUPPORTED":
            if self.status != "COMPLETED" or self.reproducibility is None:
                raise ValueError("seule une expérience menée à terme peut conclure")
            if self.reproducibility.code_dirty:
                raise ValueError("un résultat issu d'un code non versionné ne conclut pas")
            if self.claim == "MARKET" and _any_simulated(self.data_origins):
                raise ValueError("SIMULATED n'est jamais une preuve sur les marchés")
        _check_claim(self.claim, self.data_origins)
        if self.status in ("ABORTED", "ABANDONED", "INVALIDATED") and self.decision != "INCONCLUSIVE":
            raise ValueError("une expérience interrompue, abandonnée ou invalidée ne conclut pas")
        if self.status == "FUTILE" and self.decision == "SUPPORTED":
            raise ValueError("une expérience arrêtée pour futilité ne soutient pas son hypothèse")
        if (self.status == "INVALIDATED") != (self.supersedes_result_id is not None):
            raise ValueError("un résultat invalidé cite le résultat qu'il invalide, et lui seul en cite un")
        if self.supersedes_result_id == self.result_id:
            raise ValueError("un résultat ne s'invalide pas lui-même")
        if self.adjusted_p_value is not None:
            if self.p_value is None or self.correction == "NONE" or self.family_size is None:
                raise ValueError("p ajusté : p brut, correction et taille de la famille déclarés")
            if self.adjusted_p_value < self.p_value:
                raise ValueError("une correction ne diminue jamais p")
        elif self.correction != "NONE":
            raise ValueError("correction déclarée sans p ajusté")
        return self


# --- bibliothèque de stratégies -----------------------------------------------------------------------------------


class ParameterBound(ContractModel):
    """Domaine d'un paramètre réglable : le générateur de variantes (jalon 2.5) n'en sort jamais."""

    name: ParameterName
    kind: Literal["INT", "FLOAT", "CHOICE", "BOOL"]
    low: FiniteFloat | None = None
    high: FiniteFloat | None = None
    step: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    choices: tuple[str | int | float, ...] = ()
    description: ShortText = ""

    @model_validator(mode="after")
    def _coherence(self) -> ParameterBound:
        numeric = self.kind in ("INT", "FLOAT")
        if numeric:
            if self.low is None or self.high is None or not self.low < self.high:
                raise ValueError("paramètre numérique : low < high")
            if self.choices:
                raise ValueError("paramètre numérique sans choix")
            if self.kind == "INT" and not (
                float(self.low).is_integer()
                and float(self.high).is_integer()
                and (self.step is None or float(self.step).is_integer())
            ):
                raise ValueError("paramètre entier : bornes et pas entiers")
        else:
            if self.low is not None or self.high is not None or self.step is not None:
                raise ValueError("bornes et pas pour un paramètre numérique seulement")
            if self.kind == "CHOICE" and (len(self.choices) < 2 or len(set(self.choices)) != len(self.choices)):
                raise ValueError("au moins deux choix distincts")
            if self.kind == "BOOL" and self.choices:
                raise ValueError("un booléen n'a pas de choix")
        return self

    def admits(self, value: JsonValue) -> bool:
        """Vrai si ``value`` appartient au domaine (type, bornes, pas)."""
        if self.kind == "BOOL":
            return isinstance(value, bool)
        if self.kind == "CHOICE":
            return not isinstance(value, bool) and value in self.choices
        allowed: tuple[type, ...] = (int,) if self.kind == "INT" else (int, float)
        if isinstance(value, bool) or not isinstance(value, allowed) or self.low is None or self.high is None:
            return False
        number = float(value)  # type: ignore[arg-type]  # int ou float, vérifié ci-dessus
        if not (math.isfinite(number) and self.low <= number <= self.high):
            return False
        steps = 0.0 if self.step is None else (number - self.low) / self.step
        return math.isclose(steps, round(steps), rel_tol=0, abs_tol=1e-9)


class StrategyComponent(ContractModel):
    """Brique d'une stratégie : signal, filtre, entrée, sortie ou gestion d'une position ouverte. La taille n'est
    jamais un composant : elle relève du Risk Engine et du mandat (ADR 0021)."""

    role: Literal["SIGNAL", "FILTER", "ENTRY", "EXIT", "MANAGEMENT"]
    component_id: Slug
    component_version: Version
    parameter_names: tuple[ParameterName, ...] = ()
    description: ShortText = ""


class StrategySpec(ContractModel):
    """Version figée d'une stratégie de la bibliothèque. Son statut n'est pas porté ici : il vit dans le journal
    ``StrategyStatusChange``. Une stratégie produit des intentions, jamais des ordres ; chaque position a un stop
    serveur qui ne s'élargit jamais (règle absolue 6)."""

    strategy_id: Slug
    version: Version
    family: Slug  # famille d'essais : nombre d'essais du Sharpe dégonflé, corrections multiples
    approach: Approach
    description: Annotated[str, Field(min_length=1, max_length=4000)]
    components: Annotated[tuple[StrategyComponent, ...], Field(min_length=2)]
    parameter_space: tuple[ParameterBound, ...] = ()
    parameters: dict[str, JsonValue] = Field(default_factory=dict)
    universe_rule: Annotated[str, Field(min_length=1, max_length=500)]
    entry_rules: Annotated[str, Field(min_length=1, max_length=4000)]
    exit_rules: Annotated[str, Field(min_length=1, max_length=4000)]
    stop_rule: Annotated[str, Field(min_length=1, max_length=500)]  # placement du stop serveur initial
    horizon: StrategyHorizon
    typical_holding: ShortText  # par exemple « quelques minutes », « intrajournalier », « 5 à 40 jours »
    weekend_holding: bool = False  # une fin de semaine ou de cycle ne ferme jamais une position d'elle-même
    created_at: UtcDatetime
    created_by: Literal["LAB_AGENT", "OWNER", "DEVELOPER"]
    parent_version: Version | None = None
    code_ref: Annotated[str, Field(pattern=r"^[0-9a-f]{40}$")] | None = None  # commit git complet
    evidence_experiment_ids: tuple[UUID, ...] = ()

    @model_validator(mode="after")
    def _coherence(self) -> StrategySpec:
        if self.approach is Approach.ACCEPTANCE_TEST:
            raise ValueError("les ordres de recette ne sont pas une stratégie de la bibliothèque")
        roles = {component.role for component in self.components}
        if not ({"SIGNAL", "ENTRY"} & roles and "EXIT" in roles):
            raise ValueError("une stratégie a au moins un signal ou une entrée, et une sortie")
        if len({c.component_id for c in self.components}) != len(self.components):
            raise ValueError("composant en double")
        space = {bound.name: bound for bound in self.parameter_space}
        if len(space) != len(self.parameter_space):
            raise ValueError("paramètre déclaré deux fois")
        if set(self.parameters) != set(space):
            raise ValueError("chaque paramètre déclaré a une valeur, et seulement eux")
        for name, value in self.parameters.items():
            if not space[name].admits(value):
                raise ValueError(f"paramètre {name} hors de son domaine")
        used = {name for component in self.components for name in component.parameter_names}
        if not used <= set(space):
            raise ValueError("un composant utilise un paramètre non déclaré")
        if self.parent_version is not None and _version_key(self.parent_version) >= _version_key(self.version):
            raise ValueError("la version parente précède la version")
        return self


LAB_SETTABLE_STATUSES: Final = frozenset(
    {ValidationStatus.DRAFT, ValidationStatus.LAB_CANDIDATE, ValidationStatus.RETIRED}
)
"""Statuts que le laboratoire peut donner seul, et seulement à une stratégie qui n'a jamais quitté le laboratoire."""
OWNER_ONLY_STATUSES: Final = frozenset(
    {ValidationStatus.DEMO_ADMITTED, ValidationStatus.OFFENSIVE_QUALIFIED, ValidationStatus.SUSPENDED}
)


class StrategyStatusChange(ContractModel):
    """Changement de statut d'une version de stratégie, en ajout seul. Le laboratoire propose ; l'admission en démo
    (porte 2), la qualification offensive (porte statistique, certificat vérifié par le Risk Engine) et la
    suspension d'une stratégie en service sont des actes du propriétaire."""

    change_id: UUID
    strategy_id: Slug
    version: Version
    from_status: ValidationStatus | None  # None : création de la version
    to_status: ValidationStatus
    decided_at: UtcDatetime
    decided_by: Literal["LAB_AGENT", "OWNER"]
    reason: Annotated[str, Field(min_length=1, max_length=4000)]
    evidence_experiment_ids: tuple[UUID, ...] = ()
    certificate_ref: Sha256Hex | None = None  # empreinte de l'enveloppe du certificat, pour la qualification

    @model_validator(mode="after")
    def _coherence(self) -> StrategyStatusChange:
        source, target = self.from_status, self.to_status
        if source == target:
            raise ValueError("changement sans effet")
        if source is None and target is not ValidationStatus.DRAFT:
            raise ValueError("une version naît au statut DRAFT")
        if source is ValidationStatus.RETIRED:
            raise ValueError("RETIRED est définitif : une reprise fait une nouvelle version")
        if self.decided_by == "LAB_AGENT" and not (
            target in LAB_SETTABLE_STATUSES and source in (None, ValidationStatus.DRAFT, ValidationStatus.LAB_CANDIDATE)
        ):
            raise ValueError("le laboratoire propose au plus LAB_CANDIDATE ; le reste est un acte du propriétaire")
        if target in OWNER_ONLY_STATUSES and self.decided_by != "OWNER":
            raise ValueError("admission, qualification et suspension : propriétaire seulement")
        if target in (ValidationStatus.LAB_CANDIDATE, ValidationStatus.DEMO_ADMITTED) and not (
            self.evidence_experiment_ids
        ):
            raise ValueError("une candidature ou une admission cite ses expériences")
        if target is ValidationStatus.OFFENSIVE_QUALIFIED:
            if source is not ValidationStatus.DEMO_ADMITTED:
                raise ValueError("la qualification offensive suit l'admission en démo")
            if self.certificate_ref is None:
                raise ValueError("la qualification offensive cite son certificat signé")
        elif self.certificate_ref is not None:
            raise ValueError("un certificat ne qualifie que pour OFFENSIVE_QUALIFIED")
        return self


# --- mémoire des connaissances et régimes -------------------------------------------------------------------------


class KnowledgeEntry(ContractModel):
    """Connaissance acquise, versionnée (``revision``, en ajout seul) et rattachée à ses preuves et à leur
    provenance. L'AI Trader la lit, ne l'écrit jamais. Une connaissance réfutée ou usée reste en mémoire : elle
    évite de refaire la même recherche et nourrit les hypothèses suivantes."""

    knowledge_id: UUID
    revision: Annotated[int, Field(ge=1)]
    statement: Annotated[str, Field(min_length=1, max_length=4000)]
    status: Literal["HYPOTHESIS", "SUPPORTED", "REFUTED", "DECAYED"]
    claim: Claim = "MARKET"  # une connaissance MARKET ne cite que des expériences MARKET (règle du registre)
    hypothesis_origin: HypothesisOrigin
    confidence: Unit
    scope: Annotated[str, Field(min_length=1, max_length=500)]  # instruments, horizons, régimes, période
    tags: tuple[Slug, ...] = ()
    evidence_experiment_ids: tuple[UUID, ...] = ()
    evidence_source_items: tuple[UUID, ...] = ()
    data_origins: tuple[DataOrigin, ...] = ()
    supersedes: tuple[UUID, ...] = ()  # connaissances fusionnées ou remplacées
    evidence_data_until: UtcDatetime | None = None  # dernière donnée (available_at) utilisée par les preuves
    created_at: UtcDatetime
    updated_at: UtcDatetime
    updated_by: Actor

    @property
    def evidence_origin(self) -> DataOrigin | None:
        return weakest_origin(self.data_origins) if self.data_origins else None

    def usable_at(self, instant: datetime) -> bool:
        """Vrai si cette révision était connue à ``instant`` et ne repose sur aucune donnée postérieure : aucune
        connaissance rétroactive n'entre dans un backtest ou un rejeu (ADR 0035)."""
        known = self.updated_at <= instant
        return known and (self.evidence_data_until is None or self.evidence_data_until <= instant)

    @model_validator(mode="after")
    def _coherence(self) -> KnowledgeEntry:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at avant created_at")
        if self.revision == 1 and self.updated_at != self.created_at:
            raise ValueError("la première révision est la création")
        if self.status != "HYPOTHESIS":
            if not self.evidence_experiment_ids:
                raise ValueError("une connaissance confirmée, réfutée ou usée cite ses expériences")
            if not self.data_origins:
                raise ValueError("une connaissance établie déclare la provenance de ses preuves")
            if self.evidence_data_until is None:
                raise ValueError("une connaissance établie déclare la date de la dernière donnée de ses preuves")
        if self.evidence_data_until is not None and self.evidence_data_until > self.updated_at:
            raise ValueError("une preuve ne repose pas sur des données postérieures à la révision")
        if self.status == "SUPPORTED" and self.claim == "MARKET" and _any_simulated(self.data_origins):
            raise ValueError("SIMULATED n'est jamais une preuve sur les marchés")
        _check_claim(self.claim, self.data_origins)
        if self.knowledge_id in self.supersedes:
            raise ValueError("une connaissance ne se remplace pas elle-même")
        return self


def knowledge_as_of(entries: Iterable[KnowledgeEntry], instant: datetime) -> dict[UUID, KnowledgeEntry]:
    """Mémoire telle qu'un lecteur placé à ``instant`` pouvait la consulter : pour chaque connaissance, la dernière
    révision utilisable à cet instant (``usable_at``) ; une connaissance sans révision utilisable est absente."""
    latest: dict[UUID, KnowledgeEntry] = {}
    for entry in entries:
        if not entry.usable_at(instant):
            continue
        current = latest.get(entry.knowledge_id)
        if current is None or entry.revision > current.revision:
            latest[entry.knowledge_id] = entry
    return latest


_REGIME_LABEL = re.compile(r"^[a-z0-9][a-z0-9_.\-]+$")
RegimeScope = Literal["SYMBOL", "ASSET_CLASS", "UNIVERSE", "MARKET"]


class RegimeState(ContractModel):
    """État de régime publié par le laboratoire, lu par l'agent (lot 3) et l'interface. Information de contexte,
    jamais une consigne : il n'ouvre ni ne ferme rien.

    Portée (``scope``) : un symbole, une classe d'actifs, un univers nommé ou l'ensemble du marché, sur une unité de
    temps et, au besoin, un horizon de stratégie ; plusieurs états coexistent pour un même instant. Incertitude :
    ``confidence`` (obligatoire pour un état estimé) et ``probabilities`` (somme 1) ; ``INSUFFICIENT_DATA`` est un état
    indéterminé explicite, motivé (``reason``), sans régime, probabilité ni confiance.

    Anticipation (ADR 0035) : ``as_of`` est le plus grand ``available_at`` des données utilisées (une barre n'est
    connue qu'à sa clôture), ``available_at`` l'instant de publication, ``model_trained_until`` la dernière donnée vue
    à l'entraînement du modèle, ``valid_until`` la fin de validité (au-delà, l'état est absent). ``usable_at`` dit si
    un lecteur qui rejoue l'instant t peut s'en servir. ``data_origin`` est la provenance la plus faible des entrées."""

    state_id: UUID
    scope: RegimeScope
    symbol: Symbol | None = None
    asset_class: AssetClass | None = None
    universe: Slug | None = None
    timeframe: Timeframe
    horizon: StrategyHorizon | None = None  # horizon de stratégie visé, si le modèle le distingue
    as_of: UtcDatetime
    available_at: UtcDatetime
    valid_until: UtcDatetime
    model_trained_until: UtcDatetime
    observations: Annotated[int, Field(ge=0)]  # données effectivement utilisées
    status: Literal["ESTIMATED", "INSUFFICIENT_DATA"]
    reason: ShortText = ""  # motif d'un état indéterminé
    regime: Slug | None = None
    confidence: Unit | None = None  # confiance dans le régime publié (probabilité, calibrée si validée)
    dimensions: dict[str, FiniteFloat] = Field(default_factory=dict)  # volatilité, tendance, corrélation, …
    probabilities: dict[str, Unit] = Field(default_factory=dict)  # étiquette -> probabilité, somme = 1
    model_id: Slug
    model_version: Version
    validation: Literal["EXPERIMENTAL", "VALIDATED"]
    experiment_id: UUID | None = None  # expérience REGIME qui fonde le modèle
    input_origins: Annotated[tuple[DataOrigin, ...], Field(min_length=1)]
    data_origin: DataOrigin  # = weakest_origin(input_origins)

    def usable_at(self, instant: datetime) -> bool:
        """Vrai si un lecteur placé à ``instant`` (en direct ou dans un rejeu) peut utiliser cet état : publié à cet
        instant, ou recalculé après coup par un modèle entraîné sur des données antérieures à ``as_of`` ; et encore
        valide. Rien de ce qui n'était pas connaissable à ``instant`` n'entre dans un backtest."""
        if instant >= self.valid_until:
            return False
        published = self.available_at <= instant
        recomputed = self.model_trained_until <= self.as_of <= instant
        return published or recomputed

    @model_validator(mode="after")
    def _scope_coherence(self) -> RegimeState:
        given = {
            "SYMBOL": self.symbol is not None,
            "ASSET_CLASS": self.asset_class is not None,
            "UNIVERSE": self.universe is not None,
        }
        expected = {name: name == self.scope for name in given}
        if given != expected:
            raise ValueError("portée : la seule référence de la portée déclarée (aucune pour MARKET)")
        return self

    @model_validator(mode="after")
    def _status_coherence(self) -> RegimeState:
        if self.status == "INSUFFICIENT_DATA":
            if self.regime is not None or self.probabilities or self.confidence is not None:
                raise ValueError("données insuffisantes : ni régime, ni probabilités, ni confiance")
            if not self.reason:
                raise ValueError("un état indéterminé donne son motif")
        elif self.regime is None or self.confidence is None or self.observations == 0:
            raise ValueError("un régime estimé est nommé, porte sa confiance et repose sur des observations")
        return self

    @model_validator(mode="after")
    def _time_coherence(self) -> RegimeState:
        if self.available_at < self.as_of:
            raise ValueError("un état n'est publié qu'après sa dernière donnée")
        if self.valid_until <= self.as_of:
            raise ValueError("valid_until postérieur à as_of")
        if self.model_trained_until > self.available_at:
            raise ValueError("un modèle n'est pas entraîné sur des données postérieures à la publication")
        return self

    @model_validator(mode="after")
    def _evidence_coherence(self) -> RegimeState:
        if self.data_origin is not weakest_origin(self.input_origins):
            raise ValueError("data_origin = provenance la plus faible des entrées (weakest_origin)")
        if self.probabilities:
            if any(not _REGIME_LABEL.match(label) for label in self.probabilities):
                raise ValueError("étiquette de régime invalide")
            if self.regime not in self.probabilities:
                raise ValueError("le régime publié figure parmi les probabilités")
            if not math.isclose(sum(self.probabilities.values()), 1.0, abs_tol=1e-6):
                raise ValueError("probabilités de somme 1")
        if self.validation == "VALIDATED":
            if self.experiment_id is None:
                raise ValueError("un modèle de régime validé cite son expérience")
            if _any_simulated(self.input_origins):
                raise ValueError("SIMULATED n'est jamais une preuve")
        return self
