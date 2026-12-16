"""Transport HTTP commun des adaptateurs : un seul appel POST JSON, aucune reprise, erreurs classées.

Les adaptateurs appellent les API REST officielles des fournisseurs avec un client ``httpx`` injecté, plutôt que leurs
SDK : la clé vient uniquement de la passerelle (jamais de l'environnement), aucune reprise automatique ne double un
appel facturé, le client ignore les variables d'environnement (``trust_env=False`` : ni proxy ni ``.netrc`` implicites)
et ne suit aucune redirection. Les messages d'erreur ne contiennent jamais le corps de la requête ni de la réponse.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Final

import httpx

from .base import (
    ProviderAccountError,
    ProviderError,
    ProviderFailureError,
    ProviderRejectedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    classify_http_status,
)

SPEND_CAP_CODE: Final = "enforced_spend_limit_reached"  # 429 : plafond mensuel du palier (documentation Anthropic)
SPEND_CAP_PREFIXES: Final = (  # 400 : plafond fixé par le titulaire, pour l'organisation ou l'espace de travail
    "You have reached your specified API usage limits",
    "You have reached your specified workspace API usage limits",
)
NO_CREDIT_PREFIX: Final = "Your credit balance is too low to access the Anthropic API"  # code HTTP non documenté
# identifiant de requête renvoyé par le fournisseur : donnée externe, gardée seulement sous une forme courte et fermée
REQUEST_ID_FORM: Final = re.compile(r"[A-Za-z0-9_\-]{1,128}")
KEY_SHAPED: Final = re.compile(r"sk-|AIza", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class JsonReply:
    payload: dict[str, Any]
    request_id: str | None = None


def request_id_of(response: httpx.Response, header: str | None) -> str | None:
    """Identifiant de requête lu dans l'en-tête ``header``, ou ``None`` : en-tête absent, forme inattendue, ou valeur
    en forme de clé. La valeur n'est jamais journalisée ni recopiée dans un message d'erreur."""
    if header is None:
        return None
    raw: str | None = response.headers.get(header)
    if raw is None or not REQUEST_ID_FORM.fullmatch(raw) or KEY_SHAPED.match(raw):
        return None
    return raw


def _account_refusal(response: httpx.Response) -> str | None:
    """Motif si le refus dit que le compte ne peut plus payer : plafond atteint ou crédit épuisé. Sans ce contrôle, un
    429 de plafond passerait pour une surcharge passagère et serait relancé, et un 400 laisserait partir un repli. La
    documentation ne donne pas toujours le code HTTP : tout 4xx est lu. Le texte est comparé à une liste fermée et n'est
    jamais recopié."""
    if not 400 <= response.status_code < 500:
        return None
    try:
        error = response.json()["error"]
        details, message = error.get("details") or {}, str(error.get("message"))
        if details.get("error_code") == SPEND_CAP_CODE or message.startswith(SPEND_CAP_PREFIXES):
            return "spend_cap_reached"
        return "credit_exhausted" if message.startswith(NO_CREDIT_PREFIX) else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def default_client() -> httpx.Client:
    """Client de production : TLS vérifié, sans redirection ni configuration implicite de l'environnement."""
    return httpx.Client(follow_redirects=False, trust_env=False, verify=True)


def post_json(
    client: httpx.Client,
    url: str,
    *,
    headers: Mapping[str, str],
    body: Mapping[str, Any],
    timeout_seconds: float,
) -> dict[str, Any]:
    """Envoie la requête et rend le corps JSON d'une réponse 2xx, sinon lève une ``ProviderError`` classée."""
    return send_json(client, url, headers=headers, body=body, timeout_seconds=timeout_seconds).payload


def send_json(
    client: httpx.Client,
    url: str,
    *,
    headers: Mapping[str, str],
    body: Mapping[str, Any],
    timeout_seconds: float,
    request_id_header: str | None = None,
) -> JsonReply:
    """Comme ``post_json``, avec l'identifiant de requête du fournisseur lu dans ``request_id_header``. Toute erreur
    levée après l'arrivée d'une réponse porte cet identifiant ; un délai ou une coupure avant réponse n'en a pas."""
    try:
        response = client.post(url, headers=dict(headers), json=body, timeout=timeout_seconds)
    except httpx.ConnectTimeout as exc:
        raise ProviderUnavailableError("connect_timeout") from exc
    except httpx.ConnectError as exc:
        raise ProviderUnavailableError("connect") from exc
    except httpx.TimeoutException as exc:
        raise ProviderTimeoutError("timeout") from exc
    except httpx.TransportError as exc:
        raise ProviderFailureError("transport") from exc
    request_id = request_id_of(response, request_id_header)
    try:
        return JsonReply(payload=_payload(response), request_id=request_id)
    except ProviderError as exc:
        exc.provider_request_id = request_id
        raise


def _payload(response: httpx.Response) -> dict[str, Any]:
    if (refusal := _account_refusal(response)) is not None:
        raise ProviderAccountError(refusal)
    if response.status_code >= 300:
        error: type[ProviderError] = (
            classify_http_status(response.status_code) if response.status_code >= 400 else ProviderRejectedError
        )
        raise error(f"http_{response.status_code}")
    try:
        payload = response.json()
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ProviderFailureError("malformed_response") from exc
    if not isinstance(payload, dict):
        raise ProviderFailureError("malformed_response")
    return payload


def as_int(value: object) -> int:
    """Compteur de jetons rapporté par le fournisseur ; absent ou invalide = 0."""
    return value if isinstance(value, int) and value >= 0 else 0


def parse_arguments(raw: object) -> dict[str, Any]:
    """Arguments d'un appel d'outil : objet JSON, éventuellement sérialisé en texte (OpenAI)."""
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ProviderFailureError("malformed_tool_arguments") from exc
        if isinstance(parsed, dict):
            return parsed
    raise ProviderFailureError("malformed_tool_arguments")
