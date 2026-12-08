"""FRED et ALFRED (Fed de Saint-Louis) : observations des séries macroéconomiques, avec leurs millésimes.

Documentation officielle lue le 2026-12-08 (``fred/series_observations.html``, ``fred/realtime_period.html``) :
- ``GET https://api.stlouisfed.org/fred/series/observations`` avec ``series_id``, ``api_key`` (32 caractères),
  ``file_type=json``, ``realtime_start`` et ``realtime_end`` (AAAA-MM-JJ, période fermée) ;
- réponse : ``observations[]`` avec ``realtime_start``, ``realtime_end``, ``date``, ``value`` (chaîne).

En direct, la période réelle est le jour interrogé : chaque observation est la valeur connue ce jour-là, et son
``realtime_start`` est son millésime. En historique, la période va de ``since`` au jour interrogé ; la disponibilité
de chaque valeur est son millésime (``OFFICIAL_VINTAGE``), majoré par la fin de la journée à New York.

Chaque couple (période, millésime) est un contenu distinct (``external_ref = série:période:millésime``) : une valeur
révisée est un nouveau millésime, jamais l'écrasement du précédent.

La clé vit dans le coffre-fort (``secret_ref`` du descripteur) ; elle n'apparaît ni dans les erreurs, ni dans les
contenus, ni dans les journaux. Attribution exigée par les conditions : « This product uses the FRED® API but is not
endorsed or certified by the Federal Reserve Bank of St. Louis. »
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

import httpx

from traderia.core.contracts.sources import Acquisition, SourceDescriptor
from traderia.core.ports import SecretStore
from traderia.sources.adapter import FetchRequest, RawItem, SourceMalformedError, SourceRejectedError

from .dates import parse_iso_date, vintage_known_by
from .http import canonical_json, get_json

URL: Final = "https://api.stlouisfed.org/fred/series/observations"
EARLIEST: Final = "1776-07-04"
# Hypothèse non lue dans la documentation : FRED note une valeur manquante par « . ».
# À vérifier au premier essai réel autorisé.
HYPOTHESIS_MISSING_MARKER: Final = "."
ATTRIBUTION: Final = (
    "This product uses the FRED® API but is not endorsed or certified by the Federal Reserve Bank of St. Louis."
)


class FredAdapter:
    def __init__(
        self,
        descriptor: SourceDescriptor,
        client: httpx.Client,
        secrets: SecretStore,
        series_ids: Sequence[str],
        *,
        acquisition: Acquisition = "LIVE",
    ) -> None:
        if descriptor.secret_ref is None:
            raise ValueError("FRED exige une clé : le descripteur nomme son secret_ref")
        if acquisition == "SIMULATED":
            raise ValueError("un adaptateur réel n'est jamais simulé")
        if not series_ids:
            raise ValueError("au moins une série")
        self._descriptor = descriptor
        self._client = client
        self._secrets = secrets
        self._series = tuple(series_ids)
        self._acquisition: Acquisition = acquisition

    @property
    def descriptor(self) -> SourceDescriptor:
        return self._descriptor

    @property
    def acquisition(self) -> Acquisition:
        return self._acquisition

    def fetch(self, request: FetchRequest) -> Sequence[RawItem]:
        day = request.requested_at.date().isoformat()
        if self._acquisition == "LIVE":
            start = day
        else:
            start = request.since.date().isoformat() if request.since is not None else EARLIEST
        items: list[RawItem] = []
        for series_id in self._series:
            ref = self._descriptor.secret_ref
            if ref is None or not self._secrets.exists(ref):
                raise SourceRejectedError("fred : clé absente du coffre-fort")
            key = self._secrets.get(ref).reveal()
            params = {
                "series_id": series_id,
                "api_key": key if isinstance(key, str) else key.decode(),
                "file_type": "json",
                "realtime_start": start,
                "realtime_end": day,
            }
            payload = get_json(self._client, URL, params=params, what="fred")
            items.extend(self._parse(series_id, payload))
        return items

    def _parse(self, series_id: str, payload: object) -> list[RawItem]:
        if not isinstance(payload, dict) or not isinstance(payload.get("observations"), list):
            raise SourceMalformedError("fred : observations absentes")
        items: list[RawItem] = []
        for obs in payload["observations"]:
            if not isinstance(obs, dict):
                raise SourceMalformedError("fred : observation non conforme")
            period = parse_iso_date(obs.get("date"), "fred.date")
            vintage = parse_iso_date(obs.get("realtime_start"), "fred.realtime_start")
            parse_iso_date(obs.get("realtime_end"), "fred.realtime_end")  # contrôlée, non conservée
            value = obs.get("value")
            if not isinstance(value, str):
                raise SourceMalformedError("fred : valeur attendue sous forme de chaîne")
            body = {
                "series_id": series_id,
                "date": period.isoformat(),
                "value": value,
                "realtime_start": vintage.isoformat(),
            }  # sans realtime_end : il dépend du jour interrogé, et changerait l'empreinte d'une collecte à l'autre
            historical = self._acquisition == "HISTORICAL_DOWNLOAD"
            items.append(
                RawItem(
                    body=canonical_json(body),
                    title=f"{series_id} {period.isoformat()}",
                    external_ref=f"{series_id}:{period.isoformat()}:{vintage.isoformat()}",
                    vintage=vintage,
                    claimed_available_at=vintage_known_by(vintage) if historical else None,
                    basis="OFFICIAL_VINTAGE" if historical else None,
                )
            )
        return items
