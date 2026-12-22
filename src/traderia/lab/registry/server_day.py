"""Jour du serveur : quand commence une journée ``D1`` agrégée (``docs/lab/debut-de-journee-conception.md``).

Le défaut, ``utc-midnight``, est la journée de 0 h à 24 h UTC : le comportement du moteur ``1.0.0``, sans aucune trace
nouvelle dans ses résultats. Tout autre jour est **préenregistré** (suffixe ``server-day`` de ``cost_assumptions``, donc
compris dans ``spec_sha256``) et **écrit** dans chaque résultat, interrompu compris. Il vient d'une déclaration ou d'une
mesure, jamais d'un résultat, d'un domaine de paramètres ni d'une variante.

Solution provisoire : la prochaine version d'``ExperimentSpec``, contrat figé, devra porter un champ dédié.

Aucune valeur de ce module n'est celle de XM (H-CLK-03, non mesurée).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from typing import Annotated, Final, Literal

from pydantic import Field, JsonValue, model_validator

from traderia.core.contracts.base import ContractModel, ShortText, Slug, UtcDatetime, Version
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec

from .canonical import unsigned_sha256
from .errors import LabRegistryError

DEFAULT_ID: Final = "utc-midnight"
DEFAULT_ENGINE_VERSION: Final = "1.0.0"
"""Journée de 0 h à 24 h UTC, objectif exécuté au contact ; un résultat interrompu n'y écrit pas sa version."""
SERVER_DAY_ENGINE_VERSION: Final = "1.1.0"
"""Version écrite dans tout résultat d'un autre jour que le défaut, et seulement là, avant ``1.3.0``."""
TICK_RULES_ENGINE_VERSION: Final = "1.3.0"
"""Ordres limite et objectifs exécutés un pas de cotation au-delà de leur prix, quel que soit le jour du serveur."""
TARGET_RULE_ADOPTED_AT: Final = datetime(2026, 12, 15, tzinfo=UTC)
"""Adoption de la version ``1.3.0`` (coordination, 2026-12-14 ; date maintenue le 2026-12-20, antérieure à l'arrivée
sur ``main``) : jamais avancée ni retirée une fois sur ``main``."""
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_DAY: Final = timedelta(days=1)
_TICK: Final = timedelta(microseconds=1)
_LENGTHS: Final = (timedelta(hours=23), _DAY, timedelta(hours=25))
_LABEL: Final = r"[a-z0-9][a-z0-9_.\-]{1,63}@\d+\.\d+\.\d+:[0-9a-f]{64}"
_MENTION: Final = re.compile(r"server[\s_\-]*day", re.IGNORECASE)
_REGISTERED: Final = re.compile(rf"(?P<base>lab-instruments(?: \S+=\S+)+) server-day (?P<label>{_LABEL})")


class ServerDayError(LabRegistryError):
    """Jour du serveur incohérent, ou illisible dans une spécification ou un résultat."""


class DayStart(ContractModel):
    """À partir de ``since``, la journée commence à ``utc_minute`` (heures entières : ``M15`` et ``H1`` n'en dépendent
    pas)."""

    since: UtcDatetime
    utc_minute: Annotated[int, Field(ge=0, lt=1440, multiple_of=60)]


class ServerDay(ContractModel):
    server_day_id: Slug
    version: Version
    price_source: Slug | None = None  # le jour d'un serveur ne vaut que pour sa source de prix ; absent : défaut
    starts: Annotated[tuple[DayStart, ...], Field(min_length=1)]  # un élément par changement d'heure
    basis: Literal["DECLARED_ASSUMPTION", "XM_MEASURED"]
    reference: ShortText

    @model_validator(mode="after")
    def _coherence(self) -> ServerDay:
        if self.server_day_id == DEFAULT_ID:
            midnight = (DayStart(since=_EPOCH, utc_minute=0),)
            if (self.version, self.price_source, self.starts, self.basis) != (
                "1.0.0",
                None,
                midnight,
                "DECLARED_ASSUMPTION",
            ):
                raise ValueError(f"{DEFAULT_ID} est réservé à la journée par défaut")
            return self
        if self.price_source is None:
            raise ValueError("un jour du serveur nomme sa source de prix")
        if self.basis == "XM_MEASURED" and not self.price_source.startswith("xm-"):
            raise ValueError("une mesure XM porte sur une source de prix xm-…")
        for before, after in pairwise(self.starts):
            if after.since <= before.since:
                raise ValueError("débuts de journée dans l'ordre, sans doublon")
            if after.utc_minute == before.utc_minute:
                raise ValueError("un changement d'heure qui ne change rien")
        for item in self.starts[1:]:
            self._check_change(item)
        return self

    def _check_change(self, item: DayStart) -> None:
        """La journée qui contient le changement dure de 23 à 25 heures."""
        try:
            opened = self.start_of(item.since - _TICK)
        except ServerDayError as error:
            raise ValueError("changement d'heure avant la première journée connue : durée de 23 à 25 heures") from error
        following = _floor(item.since, item.utc_minute)
        if following < item.since:
            following += _DAY
        if following - opened not in _LENGTHS:
            raise ValueError(f"journée de {following - opened} au changement d'heure : 23 à 25 heures exigées")

    def sha256(self) -> str:
        return unsigned_sha256(self)

    @property
    def is_default(self) -> bool:
        return self.server_day_id == DEFAULT_ID

    @property
    def label(self) -> str:
        """Nom sans ambiguïté, écrit au préenregistrement et dans chaque résultat."""
        return DEFAULT_ID if self.is_default else f"{self.server_day_id}@{self.version}:{self.sha256()}"

    def start_of(self, moment: datetime) -> datetime:
        """Début de la journée qui contient ``moment``, en UTC, quel que soit le fuseau que l'instant porte."""
        moment = _utc(moment)
        for item in reversed(self.starts):
            if moment < item.since:
                continue
            start = _floor(moment, item.utc_minute)
            if start >= item.since:
                return start
            moment = item.since - _TICK  # la journée a commencé avant le changement d'heure
        raise ServerDayError(f"jour du serveur {self.server_day_id} inconnu avant {self.starts[0].since.isoformat()}")

    def known_at(self, start: datetime) -> datetime:
        """Instant où la barre de la journée ouverte à ``start`` est connue : le plus tard de sa fin réelle et de
        l'ouverture plus 24 heures. Une journée de 25 heures n'est donc jamais lue avant sa fin. Calculé en UTC : une
        durée ajoutée à un instant d'un autre fuseau se compterait en heure locale."""
        start = _utc(start)
        for length in _LENGTHS:
            if self.start_of(start + length) == start + length:
                return start + max(length, _DAY)
        raise ServerDayError(f"fin de la journée ouverte à {start.isoformat()} introuvable")

    def minutes_between(self, start: datetime, end: datetime) -> tuple[int, ...]:
        """Minutes UTC où commencent les journées entre ``start`` et ``end``, dans l'ordre."""
        start, end = _utc(start), _utc(end)
        ends = [*(item.since for item in self.starts[1:]), None]
        return tuple(
            item.utc_minute
            for item, until in zip(self.starts, ends, strict=True)
            if item.since < end and (until is None or until > start)
        )


def _utc(moment: datetime) -> datetime:
    """``moment`` converti en UTC. Le contrat ``Bar`` refuse tout décalage non nul, mais pas un fuseau autre qu'UTC dont
    le décalage est nul à cet instant : la journée se compte donc toujours sur l'instant converti. Un instant sans
    fuseau est refusé, jamais interprété."""
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ServerDayError("instant sans fuseau horaire : UTC explicite exigé")
    return moment.astimezone(UTC)


def _floor(moment: datetime, utc_minute: int) -> datetime:
    offset = timedelta(minutes=utc_minute)
    return (_utc(moment) - offset).replace(hour=0, minute=0, second=0, microsecond=0) + offset


UTC_MIDNIGHT: Final = ServerDay(
    server_day_id=DEFAULT_ID,
    version="1.0.0",
    starts=(DayStart(since=_EPOCH, utc_minute=0),),
    basis="DECLARED_ASSUMPTION",
    reference="journée de 0 h à 24 h UTC (H-BT-06)",
)


def registered_server_day(cost_assumptions: str) -> str:
    """Jour préenregistré (``ServerDay.label``) d'après ``cost_assumptions`` ; ``utc-midnight`` si rien ne le mentionne.
    Lecture stricte : un suffixe mal formé, répété, mal placé ou qui nomme le défaut est refusé, jamais ignoré."""
    if _MENTION.search(cost_assumptions) is None:
        return DEFAULT_ID
    match = _REGISTERED.fullmatch(cost_assumptions)
    if match is None or _MENTION.search(match["base"]) or match["label"].startswith(f"{DEFAULT_ID}@"):
        raise ServerDayError("suffixe server-day mal formé ou répété dans cost_assumptions")
    return match["label"]


def result_server_day(result: ExperimentResult) -> str:
    """Jour écrit dans un résultat (``ServerDay.label``). Un résultat sans jour est au défaut, sauf s'il porte la
    version du moteur réservée aux autres jours ; toute incohérence est refusée. ``1.3.0`` vaut pour tous les jours :
    là, seul ``server_day`` en nomme un autre que le défaut."""
    version = result.metrics.get("engine_version")
    reserved = version == SERVER_DAY_ENGINE_VERSION
    if "server_day" not in result.metrics and not reserved:
        return DEFAULT_ID
    written = result.metrics.get("server_day")
    if (reserved or version == TICK_RULES_ENGINE_VERSION) and isinstance(written, Mapping):
        label = f"{written.get('server_day_id')}@{written.get('version')}:{written.get('sha256')}"
        if re.fullmatch(_LABEL, label) and not label.startswith(f"{DEFAULT_ID}@"):
            return label
    raise ServerDayError(f"résultat {result.result_id} : jour du serveur incohérent")


def server_day_metrics(day: ServerDay, rollover_disagreements: list[str]) -> dict[str, JsonValue]:
    """Ce qu'un résultat écrit de son jour ; rien pour le défaut, dont les anciens résultats doivent se rejouer."""
    if day.is_default:
        return {}
    return {
        "engine_version": SERVER_DAY_ENGINE_VERSION,
        "server_day": {
            "server_day_id": day.server_day_id,
            "version": day.version,
            "sha256": day.sha256(),
            "basis": day.basis,
            "rollover_disagreements": list[JsonValue](rollover_disagreements),
        },
    }


def required_engine_version(registered_at: datetime, *, default_day: bool) -> str:
    """Seule version du moteur admise pour une expérience enregistrée à ``registered_at`` ; ni l'appelant ni l'horloge
    de l'exécution ne la choisissent."""
    if registered_at >= TARGET_RULE_ADOPTED_AT:
        return TICK_RULES_ENGINE_VERSION
    return DEFAULT_ENGINE_VERSION if default_day else SERVER_DAY_ENGINE_VERSION


def engine_version_refusals(spec: ExperimentSpec, result: ExperimentResult) -> list[str]:
    """Raisons de refuser un résultat de backtest qui porte une autre version que celle que sa date d'enregistrement
    impose. Une clé absente est refusée, sauf pour ``1.0.0``, qui ne l'écrivait pas dans un résultat interrompu. Un
    essai abandonné ou une invalidation ne sortent d'aucun moteur. Une copie du code antérieure à cette règle ne
    l'applique pas : la base n'a pas de garde.
    """
    if result.experiment_id != spec.experiment_id:
        return [f"résultat {result.result_id} : autre expérience que {spec.experiment_id}"]
    if spec.kind != "STRATEGY_BACKTEST" or result.status in ("ABANDONED", "INVALIDATED"):
        return []
    default_day = registered_server_day(spec.cost_assumptions) == DEFAULT_ID
    required = required_engine_version(spec.registered_at, default_day=default_day)
    if "engine_version" not in result.metrics:
        if required == DEFAULT_ENGINE_VERSION:
            return []
        shown = "absente"
    elif (written := result.metrics["engine_version"]) == required:
        return []
    else:
        shown = repr(written)
    return [
        f"résultat {result.result_id} : version du moteur {shown}, alors que l'enregistrement du "
        f"{spec.registered_at.isoformat()} impose {required}"
    ]
