"""Adaptateurs Anthropic, compatibles OpenAI (dont modèles locaux) et Google (ADR 0037) : format des requêtes, lecture
des jetons et des appels d'outils, classification des erreurs pour l'imputation au budget. Aucun réseau : transport
``httpx.MockTransport``. La clé utilisée est une valeur de test construite ici, jamais une clé réelle."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import httpx
import pytest

from tests.unit.test_models_gateway import OPEN_TEST_GATE
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.models import (
    ChatMessage,
    ModelBudgetPolicy,
    ModelCapabilities,
    ModelRegistry,
    ModelRegistryEntry,
    ModelRequest,
    ToolCall,
    ToolSpec,
)
from traderia.core.ports import FixedClock, InMemorySecretStore, SecretValue
from traderia.models_gateway.budget import InMemoryBudgetLedger
from traderia.models_gateway.caps import ModelSpendAuthorization
from traderia.models_gateway.gateway import GatewayConfigurationError, ModelGateway
from traderia.models_gateway.pricing import price_unknown
from traderia.models_gateway.providers.anthropic import AnthropicAdapter
from traderia.models_gateway.providers.base import (
    UNTRUSTED_PREAMBLE,
    ProviderBadRequestError,
    ProviderError,
    ProviderFailureError,
    ProviderOverloadedError,
    ProviderRefusalError,
    ProviderRejectedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    prepare_call,
)
from traderia.models_gateway.providers.google import GoogleAdapter
from traderia.models_gateway.providers.http import default_client
from traderia.models_gateway.providers.openai_compatible import OpenAICompatibleAdapter
from traderia.models_gateway.schemas import OutputSchemaRegistry
from traderia.models_gateway.sinks import InMemoryCallSink, InMemoryCostSink, InMemoryResponseArchive
from traderia.models_gateway.tariffs import TariffSheet

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
KEY = "valeur-de-test-" + "k" * 12  # valeur de test, jamais une clé réelle
CAPS = ModelCapabilities(structured_output=True, tool_use=True, max_context_tokens=200_000, max_output_tokens=8_000)
TOOL = ToolSpec(name="lookup", description="cherche un cours", input_schema={"type": "object"})
CALL = ToolCall(call_id="call-1", name="lookup", arguments={"symbol": "XAUUSD"})


def entry(ref: str, family: str, **over: Any) -> ModelRegistryEntry:
    base: dict[str, Any] = dict(
        model_ref=ref,
        provider=ref.split("/", maxsplit=1)[0],
        provider_model_id=ref.split("/")[1],
        kind="LLM",
        endpoint_family=family,
        status="ACTIVE",
        allowed_roles=("TRADE_DECISION",),
        allowed_data_classes=("PUBLIC_MARKET", "EXTERNAL_NEWS"),
        capabilities=CAPS,
        price_input_per_mtok_usd=Decimal("3"),
        price_cached_input_per_mtok_usd=Decimal("0.3"),
        price_output_per_mtok_usd=Decimal("15"),
        knowledge_cutoff=date(2026, 1, 31),
    )
    if family in {"anthropic", "google", "openai_compatible"}:
        base["secret_ref"] = f"models.{base['provider']}"
    base.update(over)
    return ModelRegistryEntry.model_validate(base)


ANTHROPIC = entry("anthropic/claude-test-1", "anthropic")
OPENAI = entry("openai/gpt-test-1", "openai_compatible", base_url="https://api.openai.com/v1")
LOCAL = entry("ollama/llama-test", "local", base_url="http://127.0.0.1:11434/v1")
GOOGLE = entry("google/gemini-test-1", "google")


def request(**over: Any) -> ModelRequest:
    base: dict[str, Any] = dict(
        request_id=uuid4(),
        created_at=NOW,
        role="TRADE_DECISION",
        purpose="décision",
        messages=(
            ChatMessage(role="system", content="Tu es un analyste."),
            ChatMessage(role="user", content="Analyse."),
            ChatMessage(role="assistant", content="", tool_calls=(CALL,)),
            ChatMessage(role="tool", content="2650.1", tool_call_id="call-1", untrusted=True),
        ),
        data_classes=("PUBLIC_MARKET",),
        input_origins=(DataOrigin.SIMULATED,),
        tools=(TOOL,),
        max_output_tokens=400,
        temperature=Decimal("0.2"),
        budget_usd_max=Decimal("0.5"),
    )
    base.update(over)
    return ModelRequest.model_validate(base)


class Recorder:
    def __init__(self, reply: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._reply = reply

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        return self._reply(req)

    @property
    def body(self) -> dict[str, Any]:
        result: dict[str, Any] = json.loads(self.requests[-1].content)
        return result


def client(reply: Callable[[httpx.Request], httpx.Response]) -> tuple[httpx.Client, Recorder]:
    recorder = Recorder(reply)
    return httpx.Client(transport=httpx.MockTransport(recorder)), recorder


def json_reply(payload: dict[str, Any], status: int = 200) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _: httpx.Response(status, json=payload)


def invoke(adapter: Any, model: ModelRegistryEntry, req: ModelRequest | None = None, key: str | None = KEY) -> Any:
    req = req or request()
    return adapter.invoke(model, req, prepare_call(req, None, None, None), SecretValue(key) if key else None)


# --- Anthropic --------------------------------------------------------------------------------------------------------

ANTHROPIC_OK = {
    "id": "msg_1",
    "model": "claude-test-1-20261101",
    "content": [
        {"type": "text", "text": "Je vérifie."},
        {"type": "tool_use", "id": "toolu_2", "name": "lookup", "input": {"symbol": "EURUSD"}},
    ],
    "stop_reason": "tool_use",
    "usage": {
        "input_tokens": 120,
        "output_tokens": 30,
        "cache_creation_input_tokens": 5,
        "cache_read_input_tokens": 40,
    },
}


def test_anthropic_request_and_response_mapping() -> None:
    http, rec = client(json_reply(ANTHROPIC_OK))
    result = invoke(AnthropicAdapter(http), ANTHROPIC)
    sent = rec.requests[0]
    assert str(sent.url) == "https://api.anthropic.com/v1/messages"
    assert sent.headers["x-api-key"] == KEY and sent.headers["anthropic-version"] == "2023-06-01"
    assert KEY not in str(sent.url)
    body = rec.body
    assert body["model"] == "claude-test-1" and body["max_tokens"] == 400
    assert "temperature" not in body  # refusée par les modèles Claude actuels (H-MODELS-05)
    assert body["system"].startswith("Tu es un analyste.") and UNTRUSTED_PREAMBLE in body["system"]
    assert body["tools"] == [{"name": "lookup", "description": "cherche un cours", "input_schema": {"type": "object"}}]
    user, assistant, tool = body["messages"]
    assert user == {"role": "user", "content": "Analyse."}
    assert assistant["content"] == [
        {"type": "tool_use", "id": "call-1", "name": "lookup", "input": {"symbol": "XAUUSD"}}
    ]
    (block,) = tool["content"]
    assert tool["role"] == "user" and block["type"] == "tool_result" and block["tool_use_id"] == "call-1"
    assert block["content"].startswith("<donnees_non_fiables>") and "2650.1" in block["content"]
    assert result.text == "Je vérifie." and result.finish_reason == "tool_use"
    assert (result.input_tokens, result.cached_input_tokens, result.output_tokens) == (125, 40, 30)
    assert result.provider_model_id == "claude-test-1-20261101"
    assert result.tool_calls == (ToolCall(call_id="toolu_2", name="lookup", arguments={"symbol": "EURUSD"}),)


def test_anthropic_requires_a_key() -> None:
    http, rec = client(json_reply(ANTHROPIC_OK))
    with pytest.raises(ProviderRejectedError, match="secret_absent"):
        invoke(AnthropicAdapter(http), ANTHROPIC, key=None)
    assert rec.requests == []


# --- compatibles OpenAI -----------------------------------------------------------------------------------------------

OPENAI_OK = {
    "model": "gpt-test-1-2026-11-01",
    "choices": [
        {
            "message": {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "c2",
                        "type": "function",
                        "function": {"name": "lookup", "arguments": '{"symbol": "GBPUSD"}'},
                    }
                ],
            },
            "finish_reason": "tool_calls",
        }
    ],
    "usage": {"prompt_tokens": 200, "completion_tokens": 25, "prompt_tokens_details": {"cached_tokens": 50}},
}


def test_openai_official_request_and_response_mapping() -> None:
    http, rec = client(json_reply(OPENAI_OK))
    result = invoke(OpenAICompatibleAdapter(http), OPENAI)
    sent = rec.requests[0]
    assert str(sent.url) == "https://api.openai.com/v1/chat/completions"
    assert sent.headers["authorization"] == f"Bearer {KEY}"
    body = rec.body
    assert body["max_completion_tokens"] == 400 and "max_tokens" not in body
    system, user, assistant, tool = body["messages"]
    assert system["role"] == "system" and UNTRUSTED_PREAMBLE in system["content"]
    assert user == {"role": "user", "content": "Analyse."}
    assert assistant["tool_calls"][0]["function"] == {"name": "lookup", "arguments": '{"symbol": "XAUUSD"}'}
    assert tool["role"] == "tool" and tool["tool_call_id"] == "call-1"
    assert body["tools"][0] == {
        "type": "function",
        "function": {"name": "lookup", "description": "cherche un cours", "parameters": {"type": "object"}},
    }
    assert result.text == "" and (result.input_tokens, result.cached_input_tokens, result.output_tokens) == (
        150,
        50,
        25,
    )
    assert result.tool_calls == (ToolCall(call_id="c2", name="lookup", arguments={"symbol": "GBPUSD"}),)


def test_local_model_gets_no_key_and_keeps_max_tokens() -> None:
    http, rec = client(json_reply(OPENAI_OK))
    invoke(OpenAICompatibleAdapter(http), LOCAL, key=None)
    sent = rec.requests[0]
    assert str(sent.url) == "http://127.0.0.1:11434/v1/chat/completions"
    assert "authorization" not in sent.headers and rec.body["max_tokens"] == 400


def test_openai_malformed_tool_arguments_are_a_provider_failure() -> None:
    bad = json.loads(json.dumps(OPENAI_OK))
    bad["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = "{pas du json"
    http, _ = client(json_reply(bad))
    with pytest.raises(ProviderFailureError, match="malformed_tool_arguments"):
        invoke(OpenAICompatibleAdapter(http), OPENAI)


# --- Google -----------------------------------------------------------------------------------------------------------

GOOGLE_OK = {
    "candidates": [
        {
            "content": {
                "role": "model",
                "parts": [
                    {"text": "raisonnement", "thought": True},
                    {"text": '{"action": "ABSTAIN"}'},
                    {"functionCall": {"name": "lookup", "args": {"symbol": "USDJPY"}}},
                ],
            },
            "finishReason": "STOP",
        }
    ],
    "usageMetadata": {
        "promptTokenCount": 300,
        "cachedContentTokenCount": 100,
        "candidatesTokenCount": 20,
        "thoughtsTokenCount": 70,
    },
    "modelVersion": "gemini-test-1-001",
}


def test_google_request_and_response_mapping() -> None:
    http, rec = client(json_reply(GOOGLE_OK))
    req = request()
    call = prepare_call(req, "decision-v1", {"type": "object"}, '{"type": "object"}')
    result = GoogleAdapter(http).invoke(GOOGLE, req, call, SecretValue(KEY))
    sent = rec.requests[0]
    assert str(sent.url) == ("https://generativelanguage.googleapis.com/v1beta/models/gemini-test-1:generateContent")
    assert sent.headers["x-goog-api-key"] == KEY and KEY not in str(sent.url)
    body = rec.body
    assert UNTRUSTED_PREAMBLE in body["systemInstruction"]["parts"][0]["text"]
    assert body["generationConfig"] == {
        "maxOutputTokens": 400,
        "temperature": 0.2,
        "responseMimeType": "application/json",
    }
    user, model, tool = body["contents"]
    assert user == {"role": "user", "parts": [{"text": "Analyse."}]}
    assert model == {"role": "model", "parts": [{"functionCall": {"name": "lookup", "args": {"symbol": "XAUUSD"}}}]}
    response = tool["parts"][0]["functionResponse"]
    assert response["name"] == "lookup" and "2650.1" in response["response"]["content"]
    assert body["tools"][0]["functionDeclarations"][0]["name"] == "lookup"
    assert result.text == '{"action": "ABSTAIN"}' and result.provider_model_id == "gemini-test-1-001"
    assert (result.input_tokens, result.cached_input_tokens, result.output_tokens) == (200, 100, 90)
    assert result.tool_calls == (ToolCall(call_id="call-2", name="lookup", arguments={"symbol": "USDJPY"}),)


def test_google_answer_without_candidate_is_an_uncertain_failure() -> None:
    http, _ = client(json_reply({"promptFeedback": {"blockReason": "SAFETY"}}))
    with pytest.raises(ProviderFailureError) as caught:
        invoke(GoogleAdapter(http), GOOGLE)
    assert caught.value.billing == "UNCERTAIN"


# --- classification des erreurs (commune) -----------------------------------------------------------------------------


def _raise(exc: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def reply(_: httpx.Request) -> httpx.Response:
        raise exc

    return reply


@pytest.mark.parametrize(
    ("reply", "error", "billing", "retryable"),
    [
        # H-MODELS-01 non documentée (décision V20-r1, option prudente) : 429, 503 et 529 restent relançables mais
        # leur facturation est incertaine ; la réservation entière reste imputée jusqu'à réconciliation
        (json_reply({"error": KEY}, 429), ProviderOverloadedError, "UNCERTAIN", True),
        (json_reply({"error": "x"}, 529), ProviderOverloadedError, "UNCERTAIN", True),
        (json_reply({"error": "x"}, 503), ProviderOverloadedError, "UNCERTAIN", True),
        (json_reply({"error": "x"}, 400), ProviderBadRequestError, "NOT_BILLED", False),  # arrête la requête
        (json_reply({"error": "x"}, 401), ProviderRejectedError, "NOT_BILLED", False),
        (json_reply({"error": "x"}, 307), ProviderRejectedError, "NOT_BILLED", False),
        (json_reply({"error": "x"}, 500), ProviderFailureError, "UNCERTAIN", True),
        (json_reply({"error": "x"}, 504), ProviderFailureError, "UNCERTAIN", True),
        (_raise(httpx.ConnectError("refused")), ProviderUnavailableError, "NOT_BILLED", True),
        (_raise(httpx.ConnectTimeout("slow")), ProviderUnavailableError, "NOT_BILLED", True),
        (_raise(httpx.ReadTimeout("slow")), ProviderTimeoutError, "UNCERTAIN", True),
        (_raise(httpx.RemoteProtocolError("cut")), ProviderFailureError, "UNCERTAIN", True),
        (lambda _: httpx.Response(200, content=b"<html>"), ProviderFailureError, "UNCERTAIN", True),
    ],
)
@pytest.mark.parametrize("adapter", [AnthropicAdapter, OpenAICompatibleAdapter, GoogleAdapter])
def test_errors_are_classified_for_budget_and_never_carry_content(
    reply: Callable[[httpx.Request], httpx.Response],
    error: type[ProviderError],
    billing: str,
    retryable: bool,
    adapter: type[Any],
) -> None:
    model = {AnthropicAdapter: ANTHROPIC, OpenAICompatibleAdapter: OPENAI, GoogleAdapter: GOOGLE}[adapter]
    http, _ = client(reply)
    with pytest.raises(error) as caught:
        invoke(adapter(http), model)
    assert caught.value.billing == billing and caught.value.retryable is retryable
    assert KEY not in str(caught.value) and "Analyse" not in str(caught.value)


@pytest.mark.parametrize(
    ("adapter", "model", "payload"),
    [
        (AnthropicAdapter, ANTHROPIC, {**ANTHROPIC_OK, "stop_reason": "refusal", "content": []}),
        (
            OpenAICompatibleAdapter,
            OPENAI,
            {**OPENAI_OK, "choices": [{"message": {"content": None, "refusal": "non"}, "finish_reason": "stop"}]},
        ),
        (GoogleAdapter, GOOGLE, {**GOOGLE_OK, "candidates": [{"content": {"parts": []}, "finishReason": "SAFETY"}]}),
    ],
)
def test_safety_refusal_is_an_uncertain_non_retryable_failure(
    adapter: type[Any], model: ModelRegistryEntry, payload: dict[str, Any]
) -> None:
    http, _ = client(json_reply(payload))
    with pytest.raises(ProviderRefusalError) as caught:
        invoke(adapter(http), model)
    assert caught.value.billing == "UNCERTAIN" and caught.value.retryable is False


def test_default_client_ignores_environment_and_redirects() -> None:
    http = default_client()
    try:
        assert http.trust_env is False and http.follow_redirects is False
    finally:
        http.close()


# --- passerelle et adaptateur réel, de bout en bout -------------------------------------------------------------------


SHEET = TariffSheet.model_validate(
    {
        "provider": "anthropic",
        "read_on": NOW.date(),
        "valid_calendar_days": 1,
        "source_urls": ["https://example.test/tarifs-fictifs"],
        "models": [
            {
                "provider_model_id": ANTHROPIC.provider_model_id,
                "tiers": [
                    {
                        "max_prompt_tokens": None,
                        "input": "3",
                        "output": "15",
                        "cache_write_5m": "3.75",
                        "cache_write_1h": "6",
                        "cache_read": "0.3",
                    }
                ],
                "training_data_cutoff": "2026-01-31",
                "not_retired_before": "2099-01-01",
            }
        ],
    }
)


def test_gateway_with_anthropic_adapter_end_to_end() -> None:
    http, rec = client(json_reply(ANTHROPIC_OK))
    calls = InMemoryCallSink()
    gateway = ModelGateway(
        registry=ModelRegistry(registry_version=1, entries=(ANTHROPIC,)),
        ledger=InMemoryBudgetLedger(
            ModelBudgetPolicy(policy_version=1, per_request_max_usd=Decimal("1"), global_daily_usd=Decimal("5")),
            ModelSpendAuthorization(
                paid_daily_usd_authorized=Decimal("5"), decided_on=date(2026, 12, 7), decided_by="OWNER"
            ),
        ),
        adapters={"anthropic": AnthropicAdapter(http)},
        secrets=InMemorySecretStore({"models.anthropic": KEY}),
        schemas=OutputSchemaRegistry(),
        clock=FixedClock(NOW),
        call_sink=calls,
        cost_sink=InMemoryCostSink(),
        archive=InMemoryResponseArchive(),
        per_request_max_usd=Decimal("1"),
        spend_gate=OPEN_TEST_GATE,
        tariffs=SHEET,
    )
    news = ChatMessage(role="user", content="Dépêche : la Fed relève ses taux.", untrusted=True, source_ref="rss:1")
    response = gateway.complete(request(messages=(news,), tools=(), data_classes=("EXTERNAL_NEWS",)))
    assert response.ok and response.provider_model_id == "claude-test-1-20261101"
    assert response.cost_usd == Decimal("0.000837")  # (125 x 3 + 40 x 0,3 + 30 x 15) / 1e6, arrondi au supérieur
    assert rec.body["messages"][0]["content"].startswith('<donnees_non_fiables source="rss:1">')
    assert KEY not in repr(calls.records) and KEY not in response.model_dump_json()
    leak = gateway.complete(request(messages=(ChatMessage(role="user", content=f"clé {KEY}"),), tools=()))
    assert leak.status == "SECRET_REFUSED" and len(rec.requests) == 1


CACHING = CAPS.model_copy(update={"prompt_caching": True})
UNPRICED = entry(
    "anthropic/claude-unpriced-1",
    "anthropic",
    price_input_per_mtok_usd=Decimal("0"),
    price_cached_input_per_mtok_usd=Decimal("0"),
    price_output_per_mtok_usd=Decimal("0"),
)


@pytest.mark.parametrize(
    "missing",
    ["price_input_per_mtok_usd", "price_output_per_mtok_usd", "price_cached_input_per_mtok_usd"],
)
def test_a_remote_model_without_declared_price_is_never_treated_as_free(missing: str) -> None:
    """Le contrat met 0 par défaut : pour un modèle distant, ce 0 signifie « prix inconnu ». La passerelle refuse de
    démarrer avec un tel modèle, que la dépense payante soit autorisée ou non (ici 5 USD)."""
    unpriced = entry("anthropic/claude-unpriced-1", "anthropic", capabilities=CACHING, **{missing: Decimal("0")})
    http, rec = client(json_reply(ANTHROPIC_OK))
    with pytest.raises(GatewayConfigurationError, match="anthropic/claude-unpriced-1"):
        ModelGateway(
            registry=ModelRegistry(registry_version=1, entries=(unpriced,)),
            ledger=InMemoryBudgetLedger(
                ModelBudgetPolicy(policy_version=1, per_request_max_usd=Decimal("1"), global_daily_usd=Decimal("5")),
                ModelSpendAuthorization(
                    paid_daily_usd_authorized=Decimal("5"), decided_on=date(2026, 12, 7), decided_by="OWNER"
                ),
            ),
            adapters={"anthropic": AnthropicAdapter(http)},
            secrets=InMemorySecretStore({"models.anthropic": KEY}),
            schemas=OutputSchemaRegistry(),
            clock=FixedClock(NOW),
            call_sink=InMemoryCallSink(),
            cost_sink=InMemoryCostSink(),
            archive=InMemoryResponseArchive(),
            per_request_max_usd=Decimal("1"),
            spend_gate=OPEN_TEST_GATE,
        )
    assert rec.requests == []


def test_only_a_model_that_stays_on_the_host_can_be_free() -> None:
    assert price_unknown(UNPRICED)
    assert not price_unknown(ANTHROPIC)
    assert price_unknown(entry("anthropic/claude-half-1", "anthropic", price_output_per_mtok_usd=Decimal("0")))
    no_cache_price = {"price_cached_input_per_mtok_usd": Decimal("0")}
    assert price_unknown(entry("anthropic/claude-cache-1", "anthropic", capabilities=CACHING, **no_cache_price))
    assert not price_unknown(entry("anthropic/claude-nocache-1", "anthropic", **no_cache_price))  # cache non annoncé
    local = entry(
        "local/llm-1",
        "local",
        base_url="http://127.0.0.1:8080",
        price_input_per_mtok_usd=Decimal("0"),
        price_cached_input_per_mtok_usd=Decimal("0"),
        price_output_per_mtok_usd=Decimal("0"),
    )
    assert not price_unknown(local)
