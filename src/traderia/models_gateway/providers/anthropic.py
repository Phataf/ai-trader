"""Adaptateur Anthropic : API Messages (``POST /v1/messages``), sans SDK, client ``httpx`` injecté.

Jetons : ``usage.input_tokens`` (non mis en cache) plus ``cache_creation_input_tokens`` comptés au prix d'entrée,
``cache_read_input_tokens`` au prix d'entrée en cache. L'écriture en cache est facturée un peu plus cher que l'entrée
(hypothèse ``H-MODELS-04`` : l'écart est sous-estimé tant que la passerelle n'active pas le cache, ce qu'elle ne fait
pas au jalon 3.1).

Échantillonnage : les modèles Claude actuels (4.7 et suivants) n'acceptent que les valeurs par défaut et refusent
``temperature`` (erreur 400), comme toute requête à partir de la version d'API ``2026-10-21`` : l'adaptateur ne l'envoie
pas. La température de la requête reste dans l'empreinte des paramètres mais n'est pas appliquée (hypothèse
``H-MODELS-05``). Un refus de sécurité (``stop_reason = refusal``, HTTP 200) devient ``ProviderRefusalError``.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import httpx

from traderia.core.contracts.models import ChatMessage, ModelRegistryEntry, ModelRequest, ToolCall
from traderia.core.ports import SecretValue

from .base import (
    PreparedCall,
    ProviderAccountError,
    ProviderError,
    ProviderRefusalError,
    ProviderRejectedError,
    ProviderResult,
)
from .http import as_int, send_json

DEFAULT_BASE_URL = "https://api.anthropic.com"
API_VERSION = "2023-06-01"
REQUEST_ID_HEADER = "request-id"  # identifiant de chaque réponse, erreurs comprises (documentation Anthropic)
# préfixe d'un jeton de connexion d'abonnement Claude : jamais utilisé comme clé d'API
SUBSCRIPTION_TOKEN_PREFIX = "sk-ant-oat"  # noqa: S105 - un préfixe public, pas un secret


class AnthropicAdapter:
    family = "anthropic"

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def invoke(
        self, entry: ModelRegistryEntry, request: ModelRequest, call: PreparedCall, api_key: SecretValue | None
    ) -> ProviderResult:
        if api_key is None:
            raise ProviderRejectedError("secret_absent")
        raw = api_key.reveal()
        key = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        if key.startswith(SUBSCRIPTION_TOKEN_PREFIX):
            raise ProviderAccountError("subscription_token_refused")
        headers = {
            "x-api-key": key,
            "anthropic-version": API_VERSION,
            "content-type": "application/json",
        }
        body: dict[str, Any] = {
            "model": entry.provider_model_id,
            "max_tokens": request.max_output_tokens,
            "messages": [_message(m) for m in call.messages],
        }
        if call.system:
            body["system"] = call.system
        if call.effort is not None:
            body["output_config"] = {"effort": call.effort}
        if request.tools:
            body["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in request.tools
            ]
        base = (entry.base_url or DEFAULT_BASE_URL).rstrip("/")
        reply = send_json(
            self._client,
            f"{base}/v1/messages",
            headers=headers,
            body=body,
            timeout_seconds=request.timeout_seconds,
            request_id_header=REQUEST_ID_HEADER,
        )
        try:
            return dataclasses.replace(_result(reply.payload), provider_request_id=reply.request_id)
        except ProviderError as exc:  # refus de sécurité : une réponse est arrivée, son identifiant est gardé
            exc.provider_request_id = reply.request_id
            raise


def _message(message: ChatMessage) -> dict[str, Any]:
    if message.role == "tool":
        return {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": message.tool_call_id, "content": message.content}],
        }
    if message.role == "assistant" and message.tool_calls:
        blocks: list[dict[str, Any]] = [{"type": "text", "text": message.content}] if message.content else []
        blocks.extend(
            {"type": "tool_use", "id": c.call_id, "name": c.name, "input": c.arguments} for c in message.tool_calls
        )
        return {"role": "assistant", "content": blocks}
    return {"role": message.role, "content": message.content}


def _result(payload: dict[str, Any]) -> ProviderResult:
    if payload.get("stop_reason") == "refusal":
        raise ProviderRefusalError("refusal")
    texts: list[str] = []
    calls: list[ToolCall] = []
    for block in payload.get("content") or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text" and isinstance(block.get("text"), str):
            texts.append(block["text"])
        elif block.get("type") == "tool_use":
            calls.append(
                ToolCall(call_id=str(block.get("id")), name=str(block.get("name")), arguments=block.get("input") or {})
            )
    usage = payload.get("usage") or {}
    model = payload.get("model")
    return ProviderResult(
        text="".join(texts),
        input_tokens=as_int(usage.get("input_tokens")) + as_int(usage.get("cache_creation_input_tokens")),
        output_tokens=as_int(usage.get("output_tokens")),
        cached_input_tokens=as_int(usage.get("cache_read_input_tokens")),
        finish_reason=str(payload.get("stop_reason") or "")[:40],
        provider_model_id=model if isinstance(model, str) else None,
        tool_calls=tuple(calls),
    )
