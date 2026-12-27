"""Expositions de données et équivalences d'instruments (jalon 2.2 ; ADR 0035 §2.5 et décisions du propriétaire du
2026-12-07).

Toute lecture de données de marché par le laboratoire est une **exposition**, consignée avant la lecture :
exploration, sélection (entraînement, validation, réglage, choix), confirmation (ouverture d'un segment scellé), suivi
prospectif, ou usage antérieur déclaré avec sa preuve (étude du cadrage).

Deux règles refusent une confirmation :

- **(a) même donnée** (toute affirmation) : une confirmation antérieure partage un jeu de données (ancêtres compris)
  ou une source de prix, un instrument et une période ;
- **(b) même marché** (affirmation ``MARKET``) : une exposition antérieure quelconque de portée ``PRICES`` partage un
  sous-jacent déclaré et une période, quels que soient le courtier, l'unité de temps, la transformation, le nom, la
  version ou l'identifiant du jeu. Des données vues en exploration ou utilisées pour sélectionner ne deviennent jamais
  un échantillon vierge.

Les sous-jacents sont **déclarés, justifiés, versionnés et vérifiables** (``InstrumentEquivalence``), dans un
vocabulaire contrôlé (``fx:EUR/USD``, ``metal:XAU/USD``, ``index:SPX``…). Une ressemblance de noms n'en crée jamais
un : elle déclenche seulement une revue à la déclaration (``review_equivalence``) et des suggestions. Toute révision
compte : une déclaration ne retire jamais une correspondance. Les données ``SIMULATED`` n'exposent pas le marché réel.

La base (déclencheur de la migration 0002) applique les mêmes règles ; des tests de parité le vérifient.

**Lot d'une séance** (``batch_id``, texte du propriétaire du 2026-12-18 à 07:10), **garde applicative** : les
confirmations d'une séance du segment scellé s'exposent ensemble, en un seul appel (``check_session_exposures``) ; un
lot est « déjà employé » dès qu'une exposition le porte, et toute exposition ultérieure sous ce lot est refusée. Une
exposition isolée n'ouvre jamais de lot (``check_exposure``). Cette garde vit dans le code des registres, pas dans la
base : ni le déclencheur de la migration 0002 ni aucune contrainte ne l'appliquent, et une écriture SQL directe n'est
pas arrêtée. Son renfort en base demande une migration, après D11, sur demande distincte.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from traderia.core.contracts.base import ContractModel, Sha256Hex, ShortText, Slug, Symbol, UtcDatetime, Version
from traderia.core.contracts.enums import XM_ORIGINS, DataOrigin
from traderia.core.contracts.lab import Actor, Claim, weakest_origin
from traderia.lab.research_period import PERIOD_REFUSALS, reaches_sealed_days

from .errors import LabRegistryError

ExposureRole = Literal["EXPLORATION", "SELECTION", "CONFIRMATION", "PROSPECTIVE", "DECLARED"]
ExposureScope = Literal["PRICES", "COSTS_ONLY"]
Transformation = Literal["RESAMPLE", "FILTER", "MERGE", "ADJUST", "FEATURES", "OTHER"]
EvidenceKind = Literal["DATASET", "SYMBOL_SPEC", "DOCUMENT"]
DatasetKey = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_.\-]+@\d+\.\d+\.\d+$")]
"""Version exacte d'un jeu du catalogue : ``<dataset_id>@<version>``."""

_UNDERLYING: Final = (
    r"^(?:(?:fx|metal):[A-Z]{3}/[A-Z]{3}"
    r"|(?:index|energy|commodity|crypto|equity|rate):[A-Z0-9][A-Z0-9/.\-]{0,39})$"
)
Underlying = Annotated[str, Field(pattern=_UNDERLYING)]
"""Vocabulaire contrôlé des sous-jacents : ``fx:EUR/USD``, ``metal:XAU/USD``, ``index:SPX``, ``energy:WTI``…"""
METALS: Final = frozenset({"XAU", "XAG", "XPT", "XPD"})
_CURRENCY: Final = re.compile(r"^[A-Z]{3}$")
_NAME_CUT: Final = re.compile(r"[.#_]")


def underlying_from_currencies(base: str, profit: str) -> str:
    """Sous-jacent d'un instrument de change ou de métal, tiré des champs structurés de sa spécification
    (``currency_base``, ``currency_profit``), jamais de son nom."""
    base, profit = base.upper(), profit.upper()
    if not (_CURRENCY.match(base) and _CURRENCY.match(profit)):
        raise ValueError("devise attendue sur trois lettres (currency_base, currency_profit)")
    return f"{'metal' if base in METALS else 'fx'}:{base}/{profit}"


def normalize_symbol_name(symbol: str) -> str:
    """Nom normalisé, pour la revue et les suggestions seulement : majuscules, suffixe après ``.``, ``#`` ou ``_``
    retiré, tirets retirés. Ne crée jamais une correspondance."""
    upper = symbol.upper()
    cut = _NAME_CUT.search(upper)
    if cut is not None and cut.start() > 0:
        upper = upper[: cut.start()]
    return upper.replace("-", "") or symbol.upper()


class InstrumentRef(ContractModel):
    """Un instrument dans un flux de prix."""

    price_source: Slug
    symbol: Symbol

    @property
    def key(self) -> str:
        return f"{self.price_source}:{self.symbol}"


class InstrumentEquivalence(ContractModel):
    """Déclaration versionnée : l'instrument ``symbol`` du flux ``price_source`` a pour sous-jacent ``underlying``.

    Vérifiable : la preuve est un jeu de données (empreinte de contenu), les champs d'une spécification de symbole
    (``currency_base``, ``currency_profit``…) ou un document (empreinte), plus une justification. Une déclaration qui
    contredit un instrument de même nom normalisé exige ``name_match_override_reason``."""

    price_source: Slug
    symbol: Symbol
    revision: Annotated[int, Field(ge=1)]
    underlying: Underlying
    declared_by: Actor
    declared_at: UtcDatetime
    evidence_kind: EvidenceKind
    evidence_ref: ShortText
    evidence_sha256: Sha256Hex | None = None
    evidence_fields: dict[str, JsonValue] = Field(default_factory=dict)
    justification: Annotated[str, Field(min_length=1, max_length=500)]
    name_match_override_reason: Annotated[str, Field(min_length=1, max_length=500)] | None = None

    @property
    def instrument(self) -> InstrumentRef:
        return InstrumentRef(price_source=self.price_source, symbol=self.symbol)

    @model_validator(mode="after")
    def _evidence(self) -> InstrumentEquivalence:
        if not self.evidence_ref:
            raise ValueError("référence de la preuve à nommer")
        if self.evidence_kind in ("DATASET", "DOCUMENT") and self.evidence_sha256 is None:
            raise ValueError("une preuve par jeu de données ou document porte son empreinte")
        if self.evidence_kind == "SYMBOL_SPEC" and not self.evidence_fields:
            raise ValueError("une preuve par spécification cite ses champs (currency_base, currency_profit…)")
        return self


class EquivalenceRefusedError(LabRegistryError):
    """Déclaration d'équivalence refusée (révision hors séquence, contradiction de nom non motivée)."""


def review_equivalence(new: InstrumentEquivalence, existing: Iterable[InstrumentEquivalence]) -> None:
    """Revue d'une déclaration avant son enregistrement : révisions successives par instrument ; une déclaration qui
    donne un autre sous-jacent qu'un instrument de même nom normalisé exige ``name_match_override_reason``."""
    listed = list(existing)
    revisions = [e.revision for e in listed if (e.price_source, e.symbol) == (new.price_source, new.symbol)]
    expected = max(revisions, default=0) + 1
    if new.revision != expected:
        raise EquivalenceRefusedError(f"{new.instrument.key} : révision {expected} attendue, {new.revision} reçue")
    name = normalize_symbol_name(new.symbol)
    contradicted = sorted(
        {e.underlying for e in listed if normalize_symbol_name(e.symbol) == name and e.underlying != new.underlying}
    )
    if contradicted and new.name_match_override_reason is None:
        raise EquivalenceRefusedError(
            f"{new.instrument.key} -> {new.underlying} contredit des instruments de même nom"
            f" ({', '.join(contradicted)}) : name_match_override_reason exigé"
        )


class EquivalenceIndex:
    """Toutes les révisions déclarées, par instrument. Les clés de comparaison sont ``u:<sous-jacent>`` seulement."""

    def __init__(self, equivalences: Iterable[InstrumentEquivalence]) -> None:
        self.equivalences: tuple[InstrumentEquivalence, ...] = tuple(equivalences)
        self._by_instrument: dict[tuple[str, str], set[str]] = {}
        for item in self.equivalences:
            self._by_instrument.setdefault((item.price_source, item.symbol), set()).add(item.underlying)

    def declared(self, instrument: InstrumentRef) -> bool:
        return (instrument.price_source, instrument.symbol) in self._by_instrument

    def keys(self, instrument: InstrumentRef) -> frozenset[str]:
        underlyings = self._by_instrument.get((instrument.price_source, instrument.symbol), set())
        return frozenset(f"u:{u}" for u in underlyings)

    def suggestions(self, instrument: InstrumentRef) -> tuple[str, ...]:
        """Sous-jacents déjà déclarés pour des instruments de même nom normalisé : une aide au déclarant, jamais une
        correspondance."""
        name = normalize_symbol_name(instrument.symbol)
        return tuple(sorted({e.underlying for e in self.equivalences if normalize_symbol_name(e.symbol) == name}))


class DatasetLineage(ContractModel):
    """Filiation d'un jeu dérivé : ``dataset_id@version`` est produit de ``parent_id@parent_version``."""

    dataset_id: Slug
    version: Version
    parent_id: Slug
    parent_version: Version
    transformation: Transformation
    parameters: dict[str, JsonValue] = Field(default_factory=dict)

    @property
    def child_key(self) -> str:
        return f"{self.dataset_id}@{self.version}"

    @property
    def parent_key(self) -> str:
        return f"{self.parent_id}@{self.parent_version}"

    @model_validator(mode="after")
    def _not_self(self) -> DatasetLineage:
        if self.child_key == self.parent_key:
            raise ValueError("un jeu ne dérive pas de lui-même")
        return self


def lineage_closure(datasets: Iterable[str], links: Iterable[DatasetLineage]) -> tuple[str, ...]:
    """Les jeux cités et tous leurs ancêtres, triés. Refuse un cycle de filiation."""
    parents: dict[str, list[str]] = {}
    for link in links:
        parents.setdefault(link.child_key, []).append(link.parent_key)
    done: set[str] = set()
    path: set[str] = set()

    def visit(key: str) -> None:
        if key in path:
            raise ValueError(f"cycle de filiation autour de {key}")
        if key in done:
            return
        path.add(key)
        for parent in parents.get(key, ()):
            visit(parent)
        path.discard(key)
        done.add(key)

    for key in datasets:
        visit(key)
    return tuple(sorted(done))


class DataExposure(ContractModel):
    """Une exposition de données, consignée et validée **avant** la lecture. ``datasets`` contient les jeux lus et
    tous leurs ancêtres ; ``instruments`` toutes leurs paires ``source:symbole``. Une exposition reste acquise même si
    l'exécution s'interrompt."""

    exposure_id: UUID
    exposed_at: UtcDatetime
    role: ExposureRole
    scope: ExposureScope = "PRICES"
    claim: Claim = "MARKET"
    experiment_id: UUID | None = None
    run_id: UUID | None = None
    batch_id: UUID | None = None  # confirmations d'une même famille ouvertes ensemble
    datasets: tuple[DatasetKey, ...] = ()
    instruments: Annotated[tuple[InstrumentRef, ...], Field(min_length=1)]
    start: UtcDatetime
    end: UtcDatetime  # exclue
    data_origins: Annotated[tuple[DataOrigin, ...], Field(min_length=1)]
    evidence: ShortText = ""  # usage antérieur déclaré : référence de la preuve

    @property
    def dataset_ids(self) -> frozenset[str]:
        return frozenset(key.split("@", 1)[0] for key in self.datasets)

    @property
    def price_sources(self) -> frozenset[str]:
        return frozenset(item.price_source for item in self.instruments)

    @property
    def data_origin(self) -> DataOrigin:
        return weakest_origin(self.data_origins)

    @property
    def simulated_only(self) -> bool:
        return all(origin is DataOrigin.SIMULATED for origin in self.data_origins)

    def overlaps(self, other: DataExposure) -> bool:
        return self.start < other.end and other.start < self.end

    @model_validator(mode="after")
    def _shape(self) -> DataExposure:
        if self.end <= self.start:
            raise ValueError("période vide")
        if len({i.key for i in self.instruments}) != len(self.instruments) or len(set(self.datasets)) != len(
            self.datasets
        ):
            raise ValueError("instrument ou jeu de données en double")
        if self.role == "DECLARED":
            if self.experiment_id is not None or self.run_id is not None:
                raise ValueError("une exposition déclarée est antérieure au registre : ni expérience ni exécution")
            if not self.evidence:
                raise ValueError("une exposition déclarée cite sa preuve")
        elif self.experiment_id is None or self.run_id is None:
            raise ValueError("une exposition du registre appartient à une exécution d'expérience")
        if self.batch_id is not None and self.role != "CONFIRMATION":
            raise ValueError("batch_id : confirmations ouvertes ensemble seulement")
        return self

    @model_validator(mode="after")
    def _meaning(self) -> DataExposure:
        if self.scope == "COSTS_ONLY" and self.claim != "TECHNICAL":
            raise ValueError("portée COSTS_ONLY : affirmations TECHNICAL seulement")
        if self.role == "PROSPECTIVE" and not set(self.data_origins) <= XM_ORIGINS:
            raise ValueError("le suivi prospectif expose des données XM seulement")
        if self.claim == "SYNTHETIC" and not self.simulated_only:
            raise ValueError("une hypothèse synthétique repose sur des données SIMULATED seulement")
        return self


@dataclass(frozen=True, slots=True)
class ExposureConflict:
    rule: Literal["SAME_DATA", "SAME_MARKET"]
    other_exposure_id: UUID
    shared: tuple[str, ...]


class ExposureRefusedError(LabRegistryError):
    """Exposition refusée : instrument non déclaré, ou confirmation sur des données déjà exposées."""

    def __init__(
        self, message: str, *, conflicts: Sequence[ExposureConflict] = (), undeclared: Sequence[InstrumentRef] = ()
    ) -> None:
        super().__init__(message)
        self.conflicts = tuple(conflicts)
        self.undeclared = tuple(undeclared)


def undeclared_instruments(exposure: DataExposure, index: EquivalenceIndex) -> tuple[InstrumentRef, ...]:
    """Instruments d'une exposition de données réelles sans équivalence déclarée (aucun pour des données simulées)."""
    if exposure.simulated_only:
        return ()
    return tuple(item for item in exposure.instruments if not index.declared(item))


def _market_keys(exposure: DataExposure, index: EquivalenceIndex) -> frozenset[str]:
    return frozenset().union(*(index.keys(item) for item in exposure.instruments))


def _data_keys(exposure: DataExposure, index: EquivalenceIndex) -> frozenset[str]:
    """Instruments d'une même donnée : symbole exact, ou sous-jacent déclaré."""
    return frozenset(f"s:{i.symbol}" for i in exposure.instruments) | _market_keys(exposure, index)


def _same_data(new: DataExposure, other: DataExposure, index: EquivalenceIndex) -> tuple[str, ...]:
    if other.role != "CONFIRMATION":
        return ()
    shared_source = (new.dataset_ids & other.dataset_ids) | (new.price_sources & other.price_sources)
    if not shared_source:
        return ()
    return tuple(sorted(_data_keys(new, index) & _data_keys(other, index)))


def _same_market(new: DataExposure, other: DataExposure, index: EquivalenceIndex) -> tuple[str, ...]:
    if new.claim != "MARKET" or other.scope != "PRICES" or other.simulated_only:
        return ()
    return tuple(sorted(_market_keys(new, index) & _market_keys(other, index)))


def find_conflicts(new: DataExposure, prior: Iterable[DataExposure], index: EquivalenceIndex) -> list[ExposureConflict]:
    """Conflits d'une confirmation avec les expositions antérieures ; aucun pour les autres rôles."""
    if new.role != "CONFIRMATION":
        return []
    conflicts: list[ExposureConflict] = []
    for other in prior:
        same_batch = new.batch_id is not None and new.batch_id == other.batch_id
        if other.exposure_id == new.exposure_id or same_batch or not new.overlaps(other):
            continue
        if shared := _same_data(new, other, index):
            conflicts.append(ExposureConflict("SAME_DATA", other.exposure_id, shared))
        if shared := _same_market(new, other, index):
            conflicts.append(ExposureConflict("SAME_MARKET", other.exposure_id, shared))
    return conflicts


def check_exposure(new: DataExposure, prior: Iterable[DataExposure], index: EquivalenceIndex) -> None:
    """Refuse une exposition non déclarée, ou une confirmation en conflit ; sinon l'exposition peut être consignée.
    Une exposition isolée n'ouvre jamais de lot : une séance passe par ``check_session_exposures``."""
    if new.batch_id is not None:
        raise ExposureRefusedError(
            f"lot {new.batch_id} : une exposition de séance s'enregistre avec toute sa séance, en un seul appel"
        )
    _check_rules(new, prior, index)


def check_session_exposures(
    news: Sequence[DataExposure], prior: Iterable[DataExposure], index: EquivalenceIndex
) -> None:
    """Expositions d'une séance du segment scellé, consignées ensemble : un seul lot, neuf (aucune exposition
    antérieure ne le porte), des confirmations seulement, chacune sans conflit avec les expositions antérieures."""
    if not news:
        raise ExposureRefusedError("séance sans exposition")
    batches = {item.batch_id for item in news}
    batch = next(iter(batches)) if len(batches) == 1 else None
    if batch is None or any(item.role != "CONFIRMATION" for item in news):
        raise ExposureRefusedError("une séance expose des confirmations sous un seul lot")
    if len({item.exposure_id for item in news}) != len(news):
        raise ExposureRefusedError("exposition en double dans la séance")
    earlier = list(prior)
    if any(item.batch_id == batch for item in earlier):
        raise ExposureRefusedError(f"lot {batch} déjà employé : une séance ne se rouvre pas")
    for item in news:
        _check_rules(item, earlier, index)


def _reads_sealed_days(new: DataExposure) -> bool:
    """Une lecture de prix de marché après la période de recherche. Une période déjà vue se déclare toujours, une étude
    de coûts seulement n'est pas concernée, et une confirmation est jugée par ``find_conflicts``."""
    reading = new.role in ("EXPLORATION", "SELECTION", "PROSPECTIVE") and new.scope == "PRICES"
    return reading and reaches_sealed_days(new.data_origins, new.end)


def _check_rules(new: DataExposure, prior: Iterable[DataExposure], index: EquivalenceIndex) -> None:
    if _reads_sealed_days(new):
        raise ExposureRefusedError(PERIOD_REFUSALS["SEALED_DAYS"])
    if missing := undeclared_instruments(new, index):
        names = ", ".join(item.key for item in missing)
        raise ExposureRefusedError(f"équivalence non déclarée : {names}", undeclared=missing)
    if conflicts := find_conflicts(new, prior, index):
        detail = "; ".join(f"{c.rule} avec {c.other_exposure_id} ({', '.join(c.shared)})" for c in conflicts)
        raise ExposureRefusedError(f"confirmation sur des données déjà exposées : {detail}", conflicts=conflicts)


def instruments_of(datasets: Mapping[str, tuple[str, Sequence[str]]], keys: Iterable[str]) -> tuple[InstrumentRef, ...]:
    """Paires ``source:symbole`` des jeux ``keys`` (closure comprise), d'après ``datasets`` :
    ``dataset_id@version -> (price_source, symboles)``."""
    pairs = {(source, symbol) for key in keys for source, symbols in [datasets[key]] for symbol in symbols}
    return tuple(InstrumentRef(price_source=s, symbol=y) for s, y in sorted(pairs))


__all__ = [
    "METALS",
    "DataExposure",
    "DatasetKey",
    "DatasetLineage",
    "EquivalenceIndex",
    "EquivalenceRefusedError",
    "EvidenceKind",
    "ExposureConflict",
    "ExposureRefusedError",
    "ExposureRole",
    "ExposureScope",
    "InstrumentEquivalence",
    "InstrumentRef",
    "Transformation",
    "Underlying",
    "check_exposure",
    "find_conflicts",
    "instruments_of",
    "lineage_closure",
    "normalize_symbol_name",
    "review_equivalence",
    "undeclared_instruments",
    "underlying_from_currencies",
]
