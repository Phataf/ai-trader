"""Flux RSS 2.0 officiels (communiqués et discours des banques centrales et des producteurs publics).

Le XML reçu n'est pas fiable : il doit être en UTF-8, et toute déclaration ``DOCTYPE`` ou ``ENTITY`` est refusée
avant l'analyse (pas d'entités externes ni d'expansion) ; la taille est bornée par le client commun. Le texte est
réduit à du texte brut : les balises HTML sont retirées, rien n'est interprété. Le lien d'un élément est une
donnée, jamais suivi automatiquement.

En direct, la disponibilité est la collecte. Un flux RSS n'offre pas d'historique fiable : ``pubDate`` reste une
affirmation de la source (``PROVIDER_CLAIM``) et n'est jamais confirmatoire.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from collections.abc import Sequence
from typing import Final

import httpx

from traderia.core.contracts.sources import Acquisition, SourceDescriptor
from traderia.sources.adapter import FetchRequest, RawItem, SourceMalformedError

from .dates import parse_rfc822
from .http import get_bytes

_FORBIDDEN: Final = re.compile(r"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
_DECLARED_ENCODING: Final = re.compile(r"^\s*<\?xml[^>]*encoding\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)
_TAGS: Final = re.compile(r"<[^>]{0,2000}>")
_SPACES: Final = re.compile(r"\s+")
MAX_ITEMS: Final = 200
MAX_BODY_CHARS: Final = 20_000


def plain_text(value: str | None) -> str:
    """Texte brut d'un fragment HTML : balises retirées, entités décodées, espaces réduits."""
    if not value:
        return ""
    return _SPACES.sub(" ", html.unescape(_TAGS.sub(" ", value))).strip()


class OfficialRssAdapter:
    def __init__(
        self,
        descriptor: SourceDescriptor,
        client: httpx.Client,
        feed_url: str,
        *,
        language: str = "en",
        acquisition: Acquisition = "LIVE",
    ) -> None:
        if acquisition != "LIVE":
            raise ValueError("un flux RSS ne se collecte qu'en direct")
        if not feed_url.startswith("https://"):
            raise ValueError("flux officiel en https seulement")
        self._descriptor = descriptor
        self._client = client
        self._url = feed_url
        self._language = language
        self._acquisition: Acquisition = acquisition

    @property
    def descriptor(self) -> SourceDescriptor:
        return self._descriptor

    @property
    def acquisition(self) -> Acquisition:
        return self._acquisition

    def fetch(self, request: FetchRequest) -> Sequence[RawItem]:
        raw = get_bytes(self._client, self._url, what=self._descriptor.source_id)
        return self.parse(raw)

    def parse(self, raw: bytes) -> list[RawItem]:
        # UTF-8 seulement : un autre encodage pourrait cacher un DOCTYPE au filtre ci-dessous
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise SourceMalformedError("rss : UTF-8 attendu") from None
        declared = _DECLARED_ENCODING.match(text)
        if declared is not None and declared.group(1).lower().replace("_", "-") != "utf-8":
            raise SourceMalformedError("rss : encodage déclaré autre que UTF-8")
        if _FORBIDDEN.search(text):
            raise SourceMalformedError("rss : DOCTYPE ou ENTITY refusés")
        try:
            root = ET.fromstring(raw)  # noqa: S314 - DOCTYPE et ENTITY refusés ci-dessus
        except ET.ParseError:
            raise SourceMalformedError("rss : XML illisible") from None
        channel = root.find("channel")
        if root.tag != "rss" or channel is None:
            raise SourceMalformedError("rss : RSS 2.0 attendu")
        elements = channel.findall("item")
        if len(elements) > MAX_ITEMS:
            raise SourceMalformedError("rss : trop d'éléments")
        items: list[RawItem] = []
        for element in elements:
            title = plain_text(element.findtext("title"))[:500] or None
            body = plain_text(element.findtext("description"))[:MAX_BODY_CHARS]
            link = (element.findtext("link") or "").strip()
            guid = (element.findtext("guid") or "").strip() or link
            if not guid or not (title or body):
                raise SourceMalformedError("rss : élément sans identifiant ni contenu")
            published = parse_rfc822(element.findtext("pubDate"), "rss.pubDate")
            items.append(
                RawItem(
                    body=body or (title or ""),
                    title=title,
                    external_ref=guid,  # jamais tronqué : voir adapter.safe_external_ref
                    url=link[:2000] if link.startswith(("https://", "http://")) else None,
                    published_at=published,
                    language=self._language,
                )
            )
        return items
