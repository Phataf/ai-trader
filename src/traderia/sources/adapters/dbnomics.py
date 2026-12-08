"""DBnomics : séries des producteurs officiels (Eurostat, BCE, FMI, OCDE, instituts nationaux), sans clé.

La documentation de l'interface (``/v22/apidocs``) n'a pas pu être lue le 2026-12-08 (page vide). Le format ci-dessous
est donc une **hypothèse nommée**, à vérifier au premier essai réel autorisé :
- ``GET https://api.db.nomics.world/v22/series/{fournisseur}/{jeu}/{série}?observations=1`` ;
- réponse : ``series.docs[0]`` avec ``period[]``, ``period_start_day[]``, ``value[]`` et ``indexed_at`` ;
- valeur manquante : ``"NA"``.

DBnomics ne publie pas de millésimes : en direct, la disponibilité est la collecte ; en historique, l'instant
d'indexation est une affirmation de la source (``PROVIDER_CLAIM``), jamais confirmatoire. Les droits sont ceux de
chaque producteur : un descripteur par producteur, pas un droit global pour DBnomics.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

import httpx

from traderia.core.contracts.sources import Acquisition, SourceDescriptor
from traderia.sources.adapter import FetchRequest, RawItem, SourceMalformedError

from .dates import parse_iso_date, parse_utc_timestamp
from .http import canonical_json, get_json

BASE_URL: Final = "https://api.db.nomics.world/v22/series"
HYPOTHESIS_RESPONSE_SHAPE: Final = "series.docs[0].{period,period_start_day,value,indexed_at}"
HYPOTHESIS_MISSING_MARKER: Final = "NA"
_SERIES_CODE: Final = re.compile(r"^[A-Za-z0-9_\-]{1,40}/[A-Za-z0-9_\-.]{1,80}/[A-Za-z0-9_\-.]{1,200}$")


class DbnomicsAdapter:
    def __init__(
        self,
        descriptor: SourceDescriptor,
        client: httpx.Client,
        series_codes: Sequence[str],
        *,
        acquisition: Acquisition = "LIVE",
    ) -> None:
        if acquisition == "SIMULATED":
            raise ValueError("un adaptateur réel n'est jamais simulé")
        bad = [code for code in series_codes if not _SERIES_CODE.match(code)]
        if not series_codes or bad:
            raise ValueError("codes de série « fournisseur/jeu/série » attendus")
        self._descriptor = descriptor
        self._client = client
        self._series = tuple(series_codes)
        self._acquisition: Acquisition = acquisition

    @property
    def descriptor(self) -> SourceDescriptor:
        return self._descriptor

    @property
    def acquisition(self) -> Acquisition:
        return self._acquisition

    def fetch(self, request: FetchRequest) -> Sequence[RawItem]:
        items: list[RawItem] = []
        for code in self._series:
            payload = get_json(self._client, f"{BASE_URL}/{code}", params={"observations": "1"}, what="dbnomics")
            items.extend(self._parse(code, payload))
        return items

    def _parse(self, code: str, payload: object) -> list[RawItem]:
        series = payload.get("series") if isinstance(payload, dict) else None
        docs = series.get("docs") if isinstance(series, dict) else None
        if not isinstance(docs, list) or len(docs) != 1 or not isinstance(docs[0], dict):
            raise SourceMalformedError("dbnomics : une série attendue (hypothèse de format à vérifier)")
        doc = docs[0]
        periods, starts, values = doc.get("period"), doc.get("period_start_day"), doc.get("value")
        if not (isinstance(periods, list) and isinstance(starts, list) and isinstance(values, list)):
            raise SourceMalformedError("dbnomics : period, period_start_day et value attendus")
        if not len(periods) == len(starts) == len(values):
            raise SourceMalformedError("dbnomics : longueurs incohérentes")
        indexed_at = parse_utc_timestamp(doc.get("indexed_at"), "dbnomics.indexed_at")
        historical = self._acquisition == "HISTORICAL_DOWNLOAD"
        items: list[RawItem] = []
        for period, start, value in zip(periods, starts, values, strict=True):
            if not isinstance(period, str) or not (isinstance(value, (int, float, str)) or value is None):
                raise SourceMalformedError("dbnomics : observation non conforme")
            day = parse_iso_date(start, "dbnomics.period_start_day")
            text = HYPOTHESIS_MISSING_MARKER if value is None else str(value)
            body = {"series_code": code, "period": period, "period_start_day": day.isoformat(), "value": text}
            items.append(
                RawItem(
                    body=canonical_json(body),
                    title=f"{code} {period}",
                    external_ref=f"{code}:{period}",
                    published_at=indexed_at,
                    claimed_available_at=indexed_at if historical else None,
                    basis="PROVIDER_CLAIM" if historical else None,
                )
            )
        return items
