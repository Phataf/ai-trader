"""Adaptateur Google Gemini : ``POST {base}/v1beta/models/{modèle}:generateContent``, sans SDK, client ``httpx``
injecté, clé dans l'en-tête ``x-goog-api-key`` (jamais dans l'URL, qui peut être journalisée).

Jetons : ``promptTokenCount`` moins ``cachedContentTokenCount`` au prix d'entrée, les jetons en cache à leur prix,
``candidatesTokenCount`` plus ``thoughtsTokenCount`` (raisonnement facturé comme sortie) au prix de sortie. Une sortie
structurée demande ``responseMimeType = application/json`` ; le schéma reste validé par la passerelle.
"""

from __future__ import annotations

from typing import Any

import httpx

from traderia.core.contracts.models import ChatMessage, ModelRegistryEntry, ModelRequest, ToolCall
from traderia.core.ports import SecretValue

from .base import PreparedCall, ProviderFailureError, ProviderRefusalError, ProviderRejectedError, ProviderResult
from .http import as_int, parse_arguments, post_json

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com"
REFUSAL_REASONS = frozenset({"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION"})


class GoogleAdapter:
    family = "google"

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def invoke(
        self, entry: ModelRegistryEntry, request: ModelRequest, call: PreparedCall, api_key: SecretValue | None
    ) -> ProviderResult:
        if api_key is None:
            raise ProviderRejectedError("secret_absent")
        key = api_key.reveal()
        headers = {
            "x-goog-api-key": key.decode("utf-8") if isinstance(key, bytes) else key,
            "content-type": "application/json",
        }
        config: dict[str, Any] = {
            "maxOutputTokens": request.max_output_tokens,
            "temperature": float(request.temperature),
        }
        if call.schema_id is not None:
            config["responseMimeType"] = "application/json"
        body: dict[str, Any] = {"contents": _contents(call.messages), "generationConfig": config}
        if call.system:
            body["systemInstruction"] = {"parts": [{"text": call.system}]}
        if request.tools:
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {"name": t.name, "description": t.description, "parameters": t.input_schema}
                        for t in request.tools
                    ]
                }
            ]
        base = (entry.base_url or DEFAULT_BASE_URL).rstrip("/")
        url = f"{base}/v1beta/models/{entry.provider_model_id}:generateContent"
        payload = post_json(self._client, url, headers=headers, body=body, timeout_seconds=request.timeout_seconds)
        return _result(payload)


def _contents(messages: tuple[ChatMessage, ...]) -> list[dict[str, Any]]:
    names: dict[str, str] = {}  # identifiant d'appel -> nom d'outil, Gemini répond par nom
    contents: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "tool":
            name = names.get(message.tool_call_id or "", "outil")
            part = {"functionResponse": {"name": name, "response": {"content": message.content}}}
            contents.append({"role": "user", "parts": [part]})
            continue
        parts: list[dict[str, Any]] = [{"text": message.content}] if message.content else []
        for c in message.tool_calls:
            names[c.call_id] = c.name
            parts.append({"functionCall": {"name": c.name, "args": c.arguments}})
        contents.append({"role": "model" if message.role == "assistant" else "user", "parts": parts})
    return contents


def _result(payload: dict[str, Any]) -> ProviderResult:
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
        raise ProviderFailureError("malformed_response")  # réponse bloquée sans candidat : facturation incertaine
    candidate = candidates[0]
    if candidate.get("finishReason") in REFUSAL_REASONS:
        raise ProviderRefusalError("refusal")
    texts: list[str] = []
    calls: list[ToolCall] = []
    for index, part in enumerate((candidate.get("content") or {}).get("parts") or []):
        if not isinstance(part, dict):
            continue
        if isinstance(part.get("text"), str) and not part.get("thought"):
            texts.append(part["text"])
        function = part.get("functionCall")
        if isinstance(function, dict):
            call_id = function.get("id")
            calls.append(
                ToolCall(
                    call_id=str(call_id) if call_id else f"call-{index}",
                    name=str(function.get("name")),
                    arguments=parse_arguments(function.get("args") or {}),
                )
            )
    usage = payload.get("usageMetadata") or {}
    prompt = as_int(usage.get("promptTokenCount"))
    cached = min(as_int(usage.get("cachedContentTokenCount")), prompt)
    version = payload.get("modelVersion")
    return ProviderResult(
        text="".join(texts),
        input_tokens=prompt - cached,
        output_tokens=as_int(usage.get("candidatesTokenCount")) + as_int(usage.get("thoughtsTokenCount")),
        cached_input_tokens=cached,
        finish_reason=str(candidate.get("finishReason") or "")[:40],
        provider_model_id=version if isinstance(version, str) else None,
        tool_calls=tuple(calls),
    )
