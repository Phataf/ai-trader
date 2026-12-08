"""SEC EDGAR : faits comptables XBRL d'une société pour un concept (``companyconcept``), sans clé.

Documentation officielle lue le 2026-12-08 :
- ``GET https://data.sec.gov/api/xbrl/companyconcept/CIK##########/{taxonomie}/{concept}.json`` (CIK sur 10 chiffres) ;
- au plus 10 requêtes par seconde ; en-tête ``User-Agent`` déclaré, avec un contact ; aucune exploration automatisée du
  site : on ne télécharge que ce qui sert.

La page ne montre pas les noms des champs JSON. Ceux-ci sont une **hypothèse nommée**, à vérifier au premier essai réel
autorisé : ``cik``, ``taxonomy``, ``tag``, ``entityName``, ``units.{unité}[]`` avec ``end``, ``val``, ``accn``, ``fy``,
``fp``, ``form``, ``filed`` et, pour une durée, ``start``.

Le contact du ``User-Agent`` est une donnée personnelle fournie par le propriétaire au déploiement : il n'est jamais
dans le dépôt, et l'adaptateur refuse de démarrer sans lui. Disponibilité en historique : le jour de dépôt, majoré par
la dernière heure d'acceptation d'EDGAR (22 h, heure de New York), affirmation de la source (``PROVIDER_CLAIM``).
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Final

import httpx

from traderia.core.contracts.sources import Acquisition, SourceDescriptor
from traderia.sources.adapter import FetchRequest, RawItem, SourceMalformedError

from .dates import edgar_known_by, parse_iso_date
from .http import canonical_json, get_json

BASE_URL: Final = "https://data.sec.gov/api/xbrl/companyconcept"
HYPOTHESIS_FIELDS: Final = ("cik", "taxonomy", "tag", "entityName", "units", "end", "val", "accn", "form", "filed")
MAX_REQUESTS_PER_SECOND: Final = 10  # limite officielle ; le gestionnaire impose son propre intervalle minimal
_CIK: Final = re.compile(r"^\d{10}$")
_TAXONOMY: Final = re.compile(r"^(us-gaap|ifrs-full|dei|srt)$")
_CONCEPT: Final = re.compile(r"^[A-Za-z][A-Za-z0-9]{0,199}$")
_ACCESSION: Final = re.compile(r"^\d{10}-\d{2}-\d{6}$")
# « Nom ou organisation contact@domaine » : la forme seule est contrôlée, le contenu vient du propriétaire.
_USER_AGENT: Final = re.compile(r"^[^\r\n@]{2,80} [^\s@]{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,24}$")


class SecCompanyConceptAdapter:
    def __init__(
        self,
        descriptor: SourceDescriptor,
        client: httpx.Client,
        concepts: Sequence[tuple[str, str, str]],  # (CIK sur 10 chiffres, taxonomie, concept)
        *,
        user_agent: str,
        acquisition: Acquisition = "LIVE",
    ) -> None:
        if acquisition == "SIMULATED":
            raise ValueError("un adaptateur réel n'est jamais simulé")
        if not _USER_AGENT.match(user_agent):
            raise ValueError("SEC : User-Agent « Nom contact@domaine » exigé, fourni par le propriétaire")
        for cik, taxonomy, concept in concepts:
            if not (_CIK.match(cik) and _TAXONOMY.match(taxonomy) and _CONCEPT.match(concept)):
                raise ValueError("SEC : (CIK sur 10 chiffres, taxonomie, concept) attendus")
        if not concepts:
            raise ValueError("au moins un concept")
        self._descriptor = descriptor
        self._client = client
        self._concepts = tuple(concepts)
        self._headers = {"User-Agent": user_agent, "Accept-Encoding": "gzip, deflate"}
        self._acquisition: Acquisition = acquisition

    @property
    def descriptor(self) -> SourceDescriptor:
        return self._descriptor

    @property
    def acquisition(self) -> Acquisition:
        return self._acquisition

    def fetch(self, request: FetchRequest) -> Sequence[RawItem]:
        items: list[RawItem] = []
        since = request.since.date() if request.since is not None else None
        for cik, taxonomy, concept in self._concepts:
            url = f"{BASE_URL}/CIK{cik}/{taxonomy}/{concept}.json"
            payload = get_json(self._client, url, headers=self._headers, what="sec")
            for filed, item in self._parse(payload, cik, taxonomy, concept):
                if since is None or filed >= since:
                    items.append(item)
        return items

    def _parse(self, payload: object, cik: str, taxonomy: str, concept: str) -> list[tuple[date, RawItem]]:
        if not isinstance(payload, dict) or not isinstance(payload.get("units"), dict):
            raise SourceMalformedError("sec : unités absentes (hypothèse de format à vérifier)")
        if payload.get("taxonomy") != taxonomy or payload.get("tag") != concept:
            raise SourceMalformedError("sec : réponse d'un autre concept")
        entity = payload.get("entityName")
        if not isinstance(entity, str) or not entity:
            raise SourceMalformedError("sec : entityName attendu")
        historical = self._acquisition == "HISTORICAL_DOWNLOAD"
        items: list[tuple[date, RawItem]] = []
        for unit, facts in payload["units"].items():
            if not isinstance(unit, str) or not isinstance(facts, list):
                raise SourceMalformedError("sec : unité non conforme")
            for fact in facts:
                body = self._fact(fact, cik=cik, taxonomy=taxonomy, concept=concept, unit=unit, entity=entity)
                filed = parse_iso_date(body["filed"], "sec.filed")
                ref = f"{cik}:{taxonomy}:{concept}:{unit}:{body['accn']}:{body['start']}:{body['end']}"
                raw = RawItem(
                    body=canonical_json(body),
                    title=f"{entity[:80]} {concept} {body['end']}",
                    external_ref=ref,
                    claimed_available_at=edgar_known_by(filed) if historical else None,
                    basis="PROVIDER_CLAIM" if historical else None,
                )
                items.append((filed, raw))
        return items

    @staticmethod
    def _fact(fact: object, *, cik: str, taxonomy: str, concept: str, unit: str, entity: str) -> dict[str, object]:
        if not isinstance(fact, dict):
            raise SourceMalformedError("sec : fait non conforme")
        end = parse_iso_date(fact.get("end"), "sec.end")
        start = parse_iso_date(fact["start"], "sec.start") if fact.get("start") is not None else None
        parse_iso_date(fact.get("filed"), "sec.filed")
        accession, form, value = fact.get("accn"), fact.get("form"), fact.get("val")
        if not isinstance(accession, str) or not _ACCESSION.match(accession):
            raise SourceMalformedError("sec : numéro de dépôt non conforme")
        if not isinstance(form, str) or not 1 <= len(form) <= 20:
            raise SourceMalformedError("sec : formulaire non conforme")
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            raise SourceMalformedError("sec : valeur numérique attendue")
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            raise SourceMalformedError("sec : valeur illisible") from None
        if not number.is_finite():
            raise SourceMalformedError("sec : valeur non finie")
        return {
            "cik": cik,
            "entity_name": entity[:200],
            "taxonomy": taxonomy,
            "concept": concept,
            "unit": unit,
            "start": start.isoformat() if start else None,
            "end": end.isoformat(),
            "val": str(number),
            "accn": accession,
            "form": form,
            "filed": fact["filed"],
            "fy": fact.get("fy") if isinstance(fact.get("fy"), int) else None,
            "fp": fact.get("fp") if isinstance(fact.get("fp"), str) else None,
        }
