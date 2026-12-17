"""Identifiant de requête du fournisseur (en-tête ``request-id`` d'Anthropic), capté pour la réconciliation.

Documentation : ``docs/intelligence/passerelle-modeles.md``, section 4. Quand le fournisseur a répondu, même par
une erreur, l'identifiant est porté par le résultat ou par l'erreur de l'adaptateur, puis rangé par la passerelle à part
du journal des appels, dont le contrat est figé. Sans réponse (délai, coupure), il n'y a pas d'identifiant. La valeur
est une donnée externe : seule une forme courte et fermée est gardée, jamais une valeur qui ressemble à une clé.

Aucun réseau : ``httpx.MockTransport``. Les identifiants sont fictifs.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from structlog.testing import capture_logs

from tests.unit.test_models_gateway import OPEN_TEST_GATE
from traderia.core.contracts.models import ModelBudgetPolicy, ModelCallRecord, ModelRegistry, ModelRegistryEntry
from traderia.core.ports import FixedClock, SecretValue
from traderia.models_gateway.budget import InMemoryBudgetLedger
from traderia.models_gateway.caps import ModelSpendAuthorization
from traderia.models_gateway.gateway import GatewaySettings, ModelGateway
from traderia.models_gateway.guard import SecretGuard
from traderia.models_gateway.providers.anthropic import REQUEST_ID_HEADER, AnthropicAdapter
from traderia.models_gateway.providers.base import (
    ProviderAccountError,
    ProviderBadRequestError,
    ProviderError,
    ProviderFailureError,
    ProviderOverloadedError,
    ProviderRefusalError,
    ProviderResult,
    ProviderTimeoutError,
    ProviderUnavailableError,
    prepare_call,
)
from traderia.models_gateway.providers.google import GoogleAdapter
from traderia.models_gateway.providers.http import post_json, request_id_of, send_json
from traderia.models_gateway.providers.openai_compatible import OpenAICompatibleAdapter
from traderia.models_gateway.schemas import OutputSchemaRegistry
from traderia.models_gateway.sinks import (
    InMemoryCallSink,
    InMemoryCostSink,
    InMemoryProviderRefSink,
    InMemoryResponseArchive,
    LoggingCallSink,
)

from .test_models_safeguards import ANSWER, GOOGLE, KEY, NOW, OPENAI, SHEET, SONNET, USD, SpySecrets, ask

pytestmark = pytest.mark.unit

RID = "req_test_0001"  # forme d'un identifiant Anthropic, valeur fictive
URL = "https://api.anthropic.com/v1/messages"


def reply(status: int, body: Any = None, rid: str | None = RID, raw: bytes | None = None) -> httpx.Response:
    headers = {} if rid is None else {REQUEST_ID_HEADER: rid}
    if raw is not None:
        return httpx.Response(status, headers=headers, content=raw)
    return httpx.Response(status, headers=headers, json=ANSWER if body is None else body)


def client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def err(kind: str, message: str = "", code: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {"type": "error", "error": {"type": kind, "message": message}}
    if code:
        body["error"]["details"] = {"error_code": code}
    return body


def send(handler: Callable[[httpx.Request], httpx.Response], header: str | None = REQUEST_ID_HEADER) -> Any:
    return send_json(client(handler), URL, headers={}, body={}, timeout_seconds=1.0, request_id_header=header)


# --- lecture de l'en-tête ---------------------------------------------------------------------------------------------


def test_a_success_carries_the_provider_request_id() -> None:
    sent = send(lambda _: reply(200))
    assert sent.request_id == RID and sent.payload == ANSWER


def test_no_header_means_no_identifier() -> None:
    assert send(lambda _: reply(200, rid=None)).request_id is None


def test_an_adapter_that_names_no_header_reads_none() -> None:
    assert send(lambda _: reply(200), header=None).request_id is None


@pytest.mark.parametrize(
    "value",
    [
        "",
        "req 0001",
        "req_0001;drop",
        "x" * 129,
        "réq_0001",
        "sk-ant-api03-" + "a" * 40,  # une valeur en forme de clé n'est jamais gardée, même renvoyée par le serveur
    ],
    ids=["empty", "space", "semicolon", "too-long", "non-ascii", "key-shaped"],
)
def test_only_a_short_closed_form_is_kept(value: str) -> None:
    response = httpx.Response(200, headers={REQUEST_ID_HEADER.encode("ascii"): value.encode("utf-8")}, json=ANSWER)
    assert request_id_of(response, REQUEST_ID_HEADER) is None


def test_the_longest_accepted_identifier_is_kept_whole() -> None:
    response = reply(200, rid="r" * 128)
    assert request_id_of(response, REQUEST_ID_HEADER) == "r" * 128


def test_post_json_still_returns_the_body_alone() -> None:
    assert post_json(client(lambda _: reply(200)), URL, headers={}, body={}, timeout_seconds=1.0) == ANSWER


# --- une erreur après réponse porte l'identifiant ; sans réponse, aucun -----------------------------------------------

ANSWERED = [
    (429, err("rate_limit_error", "slow down"), ProviderOverloadedError),
    (503, err("overloaded_error"), ProviderOverloadedError),
    (529, err("overloaded_error"), ProviderOverloadedError),
    (400, err("invalid_request_error", "bad"), ProviderBadRequestError),
    (402, err("billing_error"), ProviderAccountError),
    (429, err("rate_limit_error", "cap", code="enforced_spend_limit_reached"), ProviderAccountError),
    (500, err("api_error"), ProviderFailureError),
]


@pytest.mark.parametrize(("status", "body", "kind"), ANSWERED, ids=["429", "503", "529", "400", "402", "cap", "500"])
def test_an_answered_error_carries_the_identifier_but_never_in_its_message(
    status: int, body: dict[str, Any], kind: type[ProviderError]
) -> None:
    with pytest.raises(kind) as caught:
        send(lambda _: reply(status, body))
    assert caught.value.provider_request_id == RID
    assert RID not in str(caught.value) and RID not in caught.value.error_class


@pytest.mark.parametrize("raw", [b"not json", b"[1, 2]"], ids=["not-json", "not-object"])
def test_a_malformed_body_still_carries_the_identifier(raw: bytes) -> None:
    with pytest.raises(ProviderFailureError) as caught:
        send(lambda _: reply(200, raw=raw))
    assert caught.value.provider_request_id == RID


def _raise(exc: Exception) -> Callable[[httpx.Request], httpx.Response]:
    def handler(_: httpx.Request) -> httpx.Response:
        raise exc

    return handler


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (httpx.ReadTimeout("slow"), ProviderTimeoutError),
        (httpx.ConnectError("down"), ProviderUnavailableError),
        (httpx.RemoteProtocolError("cut"), ProviderFailureError),
    ],
    ids=["read-timeout", "connect", "cut"],
)
def test_no_answer_means_no_identifier(exc: Exception, kind: type[ProviderError]) -> None:
    with pytest.raises(kind) as caught:
        send(_raise(exc))
    assert caught.value.provider_request_id is None


def test_an_error_class_starts_without_identifier() -> None:
    assert ProviderOverloadedError("http_529").provider_request_id is None
    assert ProviderResult(text="", input_tokens=0, output_tokens=0).provider_request_id is None


# --- adaptateurs ------------------------------------------------------------------------------------------------------


def _invoke(
    adapter_type: type[Any], entry: ModelRegistryEntry, handler: Callable[[httpx.Request], httpx.Response]
) -> Any:
    request = ask()
    adapter = adapter_type(client(handler))
    return adapter.invoke(entry, request, prepare_call(request, None, None, None), SecretValue(KEY))


def test_the_anthropic_adapter_returns_the_identifier_with_the_result() -> None:
    result = _invoke(AnthropicAdapter, SONNET, lambda _: reply(200))
    assert result.provider_request_id == RID and result.text == "ok"


def test_an_anthropic_safety_refusal_carries_the_identifier() -> None:
    refused = dict(ANSWER, stop_reason="refusal")
    with pytest.raises(ProviderRefusalError) as caught:
        _invoke(AnthropicAdapter, SONNET, lambda _: reply(200, refused))
    assert caught.value.provider_request_id == RID


@pytest.mark.parametrize(
    ("adapter_type", "entry", "body"),
    [
        (
            OpenAICompatibleAdapter,
            OPENAI,
            {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {}},
        ),
        (GoogleAdapter, GOOGLE, {"candidates": [{"content": {"parts": [{"text": "ok"}]}}], "usageMetadata": {}}),
    ],
    ids=["openai", "google"],
)
def test_inactive_providers_read_no_identifier(adapter_type: type[Any], entry: ModelRegistryEntry, body: Any) -> None:
    # Anthropic est le seul fournisseur externe prévu ; les autres adaptateurs restent tels quels
    result = _invoke(adapter_type, entry, lambda _: reply(200, body))
    assert result.provider_request_id is None


# --- passerelle : rangé à part du journal des appels ------------------------------------------------------------------


class Rig:
    def __init__(
        self,
        handler: Callable[[httpx.Request], httpx.Response],
        refs: InMemoryProviderRefSink | None,
        call_sink: Any = None,
    ) -> None:
        self.sent: list[httpx.Request] = []

        def counted(req: httpx.Request) -> httpx.Response:
            self.sent.append(req)
            return handler(req)

        policy = ModelBudgetPolicy(policy_version=1, per_request_max_usd=USD, global_daily_usd=USD)
        amount = ModelSpendAuthorization(
            paid_daily_usd_authorized=USD, decided_on=NOW.date(), decided_by="OWNER", note="montant fictif"
        )
        self.calls = InMemoryCallSink()
        kwargs: dict[str, Any] = {} if refs is None else {"provider_ref_sink": refs}
        self.gateway = ModelGateway(
            registry=ModelRegistry(registry_version=1, entries=(SONNET,)),
            ledger=InMemoryBudgetLedger(policy, amount),
            adapters={"anthropic": AnthropicAdapter(client(counted))},
            secrets=SpySecrets(),
            schemas=OutputSchemaRegistry(),
            clock=FixedClock(NOW),
            call_sink=call_sink or self.calls,
            cost_sink=InMemoryCostSink(),
            archive=InMemoryResponseArchive(),
            per_request_max_usd=USD,
            settings=GatewaySettings(max_attempts_per_model=3),
            sleep=lambda _: None,
            tariffs=SHEET,
            spend_gate=OPEN_TEST_GATE,
            **kwargs,
        )


def test_a_billed_call_is_linked_to_the_provider_identifier() -> None:
    refs = InMemoryProviderRefSink()
    rig = Rig(lambda _: reply(200), refs)
    assert rig.gateway.complete(ask()).ok
    (record,) = rig.calls.records
    assert refs.refs == {record.call_id: RID}


@pytest.mark.parametrize("status", [429, 503, 529])
def test_an_uncertain_call_keeps_its_identifier_for_reconciliation(status: int) -> None:
    refs = InMemoryProviderRefSink()
    rig = Rig(lambda _: reply(status, err("overloaded_error")), refs)
    assert not rig.gateway.complete(ask()).ok
    (record,) = rig.calls.records
    assert record.billing == "UNCERTAIN" and refs.refs == {record.call_id: RID}
    assert len(rig.sent) == 1


def test_a_timeout_links_nothing() -> None:
    refs = InMemoryProviderRefSink()
    rig = Rig(_raise(httpx.ReadTimeout("slow")), refs)
    assert not rig.gateway.complete(ask()).ok
    assert rig.calls.records and refs.refs == {}


def test_without_a_sink_the_gateway_works_as_before() -> None:
    rig = Rig(lambda _: reply(200), None)
    assert rig.gateway.complete(ask()).ok


def test_an_identifier_equal_to_the_held_key_is_never_kept() -> None:
    # le serveur renvoie la clé dans l'en-tête : elle passe la forme fermée, mais la passerelle la détient et la refuse
    refs = InMemoryProviderRefSink()
    rig = Rig(lambda _: reply(200, rid=KEY), refs)
    assert rig.gateway.complete(ask()).ok
    assert refs.refs == {}


def test_the_guard_flags_held_values_and_key_patterns_only() -> None:
    guard = SecretGuard([SecretValue(KEY)])
    assert guard.flags(KEY) and guard.flags("sk-ant-api03-" + "b" * 20)
    assert not guard.flags(RID)


def test_the_identifier_stays_out_of_the_call_log_and_its_frozen_record() -> None:
    refs = InMemoryProviderRefSink()
    with capture_logs() as logs:
        rig = Rig(lambda _: reply(200), refs, call_sink=LoggingCallSink(InMemoryCallSink()))
        assert rig.gateway.complete(ask()).ok
    assert refs.refs and RID not in repr(logs)
    assert not any("request" in name and "provider" in name for name in ModelCallRecord.model_fields)
