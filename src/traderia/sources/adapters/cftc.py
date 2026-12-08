"""CFTC — Commitments of Traders, rapport « Legacy », contrats à terme seuls (portail Public Reporting, Socrata).

La page du portail lue le 2026-12-08 ne décrit ni les champs ni le calendrier. Les noms ci-dessous sont une
**hypothèse nommée**, à vérifier au premier essai réel autorisé (jeu ``6dca-aqww``) :
``report_date_as_yyyy_mm_dd``, ``cftc_contract_market_code``, ``market_and_exchange_names``, ``open_interest_all``,
``noncomm_positions_long_all``, ``noncomm_positions_short_all``, ``comm_positions_long_all``,
``comm_positions_short_all``.

Disponibilité : en direct, la collecte. En historique, la publication annoncée (vendredi 15 h 30, heure de New York,
pour les positions du mardi) est une affirmation de calendrier (``PROVIDER_CLAIM``) : un jour férié la décale, et le
passage annoncé à deux publications par semaine reste à vérifier.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

import httpx

from traderia.core.contracts.sources import Acquisition, SourceDescriptor
from traderia.sources.adapter import FetchRequest, RawItem, SourceMalformedError

from .dates import cot_scheduled_release, parse_iso_day_prefix
from .http import canonical_json, get_json

URL: Final = "https://publicreporting.cftc.gov/resource/6dca-aqww.json"
HYPOTHESIS_FIELDS: Final = (
    "report_date_as_yyyy_mm_dd",
    "cftc_contract_market_code",
    "market_and_exchange_names",
    "open_interest_all",
    "noncomm_positions_long_all",
    "noncomm_positions_short_all",
    "comm_positions_long_all",
    "comm_positions_short_all",
)
_MARKET_CODE: Final = re.compile(r"^[0-9A-Z+]{1,12}$")
_INT: Final = re.compile(r"^\d{1,15}$")
MAX_ROWS: Final = 500


class CftcCotAdapter:
    def __init__(
        self,
        descriptor: SourceDescriptor,
        client: httpx.Client,
        market_codes: Sequence[str],
        *,
        acquisition: Acquisition = "LIVE",
    ) -> None:
        if acquisition == "SIMULATED":
            raise ValueError("un adaptateur réel n'est jamais simulé")
        if not market_codes or any(not _MARKET_CODE.match(code) for code in market_codes):
            raise ValueError("codes de marché CFTC attendus")
        self._descriptor = descriptor
        self._client = client
        self._codes = tuple(market_codes)
        self._acquisition: Acquisition = acquisition

    @property
    def descriptor(self) -> SourceDescriptor:
        return self._descriptor

    @property
    def acquisition(self) -> Acquisition:
        return self._acquisition

    def fetch(self, request: FetchRequest) -> Sequence[RawItem]:
        codes = ",".join(f"'{code}'" for code in self._codes)  # codes validés par motif : aucune injection
        where = f"cftc_contract_market_code in({codes})"
        if request.since is not None:
            where += f" AND report_date_as_yyyy_mm_dd >= '{request.since.date().isoformat()}'"
        params = {"$where": where, "$order": "report_date_as_yyyy_mm_dd ASC", "$limit": str(MAX_ROWS)}
        payload = get_json(self._client, URL, params=params, what="cftc")
        if not isinstance(payload, list):
            raise SourceMalformedError("cftc : liste de lignes attendue")
        return [self._parse(row) for row in payload]

    def _parse(self, row: object) -> RawItem:
        if not isinstance(row, dict) or any(name not in row for name in HYPOTHESIS_FIELDS):
            raise SourceMalformedError("cftc : champs attendus absents (hypothèse de format à vérifier)")
        as_of = parse_iso_day_prefix(row["report_date_as_yyyy_mm_dd"], "cftc.report_date")
        code = row["cftc_contract_market_code"]
        name = row["market_and_exchange_names"]
        if not isinstance(code, str) or not _MARKET_CODE.match(code) or not isinstance(name, str) or not name:
            raise SourceMalformedError("cftc : marché non conforme")
        counts = {field: row[field] for field in HYPOTHESIS_FIELDS[3:]}
        if any(not isinstance(v, str) or not _INT.match(v) for v in counts.values()):
            raise SourceMalformedError("cftc : effectifs entiers attendus")
        release = cot_scheduled_release(as_of)
        historical = self._acquisition == "HISTORICAL_DOWNLOAD"
        body = {"as_of": as_of.isoformat(), "market_code": code, "market_name": name[:200], **counts}
        return RawItem(
            body=canonical_json(body),
            title=f"COT {code} {as_of.isoformat()}",
            external_ref=f"cot-legacy-fut:{code}:{as_of.isoformat()}",
            published_at=release,
            claimed_available_at=release if historical else None,
            basis="PROVIDER_CLAIM" if historical else None,
        )
