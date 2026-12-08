"""Accès HTTP commun aux adaptateurs : un seul GET, borné, sans secret dans les erreurs.

- Le client est injecté (``httpx.Client``). Les redirections ne sont pas suivies : une redirection est un refus.
- La réponse est bornée en taille avant tout décodage.
- Les erreurs sont typées (``SourceUnavailableError``, ``SourceRejectedError``, ``SourceMalformedError``) et leur motif
  ne contient ni l'URL complète (une clé peut figurer dans la requête), ni le contenu reçu.
- Aucune reprise ici : la politique de secours et de quotas appartient au gestionnaire.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Final

import httpx

from traderia.sources.adapter import SourceMalformedError, SourceRejectedError, SourceUnavailableError

MAX_RESPONSE_BYTES: Final = 8 * 1024 * 1024
DEFAULT_TIMEOUT: Final = httpx.Timeout(20.0, connect=10.0)


def get_bytes(
    client: httpx.Client,
    url: str,
    *,
    params: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    what: str,
) -> bytes:
    """GET unique. ``what`` nomme la source dans les motifs d'erreur, à la place de l'URL."""
    try:
        response = client.get(url, params=params, headers=headers, follow_redirects=False, timeout=DEFAULT_TIMEOUT)
    except httpx.TimeoutException:
        raise SourceUnavailableError(f"{what} : délai dépassé") from None
    except httpx.TransportError as exc:
        raise SourceUnavailableError(f"{what} : injoignable ({type(exc).__name__})") from None
    status = response.status_code
    if status == 429 or status >= 500:
        raise SourceUnavailableError(f"{what} : HTTP {status}")
    if 300 <= status < 400:
        raise SourceRejectedError(f"{what} : redirection HTTP {status} refusée")
    if status >= 400:
        raise SourceRejectedError(f"{what} : HTTP {status}")
    body = response.content
    if len(body) > MAX_RESPONSE_BYTES:
        raise SourceMalformedError(f"{what} : réponse trop volumineuse")
    return body


def get_json(
    client: httpx.Client,
    url: str,
    *,
    params: Mapping[str, str] | None = None,
    headers: Mapping[str, str] | None = None,
    what: str,
) -> object:
    body = get_bytes(client, url, params=params, headers=headers, what=what)
    try:
        return json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise SourceMalformedError(f"{what} : JSON illisible") from None


def canonical_json(payload: Mapping[str, object]) -> str:
    """Corps d'un contenu brut : JSON trié et compact, pour une empreinte stable d'une collecte à l'autre."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
