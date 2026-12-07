"""Adaptateur des API compatibles OpenAI (``POST {base}/chat/completions``) : OpenAI, DeepSeek, Qwen et modèles
locaux (Ollama, vLLM, llama.cpp) servis sur la boucle locale. Sans SDK, client ``httpx`` injecté.

``base_url`` du registre inclut le préfixe de version (``https://api.openai.com/v1``, ``http://127.0.0.1:11434/v1``).
Un modèle local n'a pas de clé : aucun en-tête d'autorisation n'est envoyé. Jetons : ``prompt_tokens`` moins
``prompt_tokens_details.cached_tokens`` au prix d'entrée, les jetons en cache à leur prix, ``completion_tokens`` (qui
comprennent le raisonnement des modèles qui en produisent) au prix de sortie.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlsplit

import httpx

from traderia.core.contracts.models import ChatMessage, ModelRegistryEntry, ModelRequest, ToolCall
from traderia.core.ports import SecretValue

from .base import PreparedCall, ProviderFailureError, ProviderRefusalError, ProviderResult
from .http import as_int, parse_arguments, post_json

DEFAULT_BASE_URL = "https://api.openai.com/v1"
OFFICIAL_HOST = "api.openai.com"


class OpenAICompatibleAdapter:
    family = "openai_compatible"

    def __init__(self, client: httpx.Client) -> None:
        self._client = client

    def invoke(
        self, entry: ModelRegistryEntry, request: ModelRequest, call: PreparedCall, api_key: SecretValue | None
    ) -> ProviderResult:
        headers = {"content-type": "application/json"}
        if api_key is not None:
            key = api_key.reveal()
            headers["authorization"] = "Bearer " + (key.decode("utf-8") if isinstance(key, bytes) else key)
        base = (entry.base_url or DEFAULT_BASE_URL).rstrip("/")
        official = urlsplit(base).hostname == OFFICIAL_HOST
        messages: list[dict[str, Any]] = [{"role": "system", "content": call.system}] if call.system else []
        messages.extend(_message(m) for m in call.messages)
        body: dict[str, Any] = {
            "model": entry.provider_model_id,
            "messages": messages,
            "temperature": float(request.temperature),
            # l'API officielle nomme la limite max_completion_tokens ; les serveurs compatibles gardent max_tokens
            ("max_completion_tokens" if official else "max_tokens"): request.max_output_tokens,
        }
        if request.tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.input_schema},
                }
                for t in request.tools
            ]
        payload = post_json(
            self._client,
            f"{base}/chat/completions",
            headers=headers,
            body=body,
            timeout_seconds=request.timeout_seconds,
        )
        return _result(payload)


def _message(message: ChatMessage) -> dict[str, Any]:
    if message.role == "tool":
        return {"role": "tool", "tool_call_id": message.tool_call_id, "content": message.content}
    out: dict[str, Any] = {"role": message.role, "content": message.content}
    if message.tool_calls:
        out["tool_calls"] = [
            {
                "id": c.call_id,
                "type": "function",
                "function": {"name": c.name, "arguments": json.dumps(c.arguments, ensure_ascii=False)},
            }
            for c in message.tool_calls
        ]
    return out


def _result(payload: dict[str, Any]) -> ProviderResult:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProviderFailureError("malformed_response")
    choice = choices[0]
    message = choice.get("message") or {}
    if message.get("refusal") or choice.get("finish_reason") == "content_filter":
        raise ProviderRefusalError("refusal")
    calls = tuple(
        ToolCall(
            call_id=str(c.get("id")),
            name=str((c.get("function") or {}).get("name")),
            arguments=parse_arguments((c.get("function") or {}).get("arguments")),
        )
        for c in message.get("tool_calls") or []
        if isinstance(c, dict)
    )
    usage = payload.get("usage") or {}
    cached = as_int((usage.get("prompt_tokens_details") or {}).get("cached_tokens"))
    prompt = as_int(usage.get("prompt_tokens"))
    content = message.get("content")
    model = payload.get("model")
    return ProviderResult(
        text=content if isinstance(content, str) else "",
        input_tokens=max(prompt - cached, 0),
        output_tokens=as_int(usage.get("completion_tokens")),
        cached_input_tokens=min(cached, prompt),
        finish_reason=str(choice.get("finish_reason") or "")[:40],
        provider_model_id=model if isinstance(model, str) else None,
        tool_calls=calls,
    )
