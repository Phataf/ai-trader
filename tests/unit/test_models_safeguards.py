"""Gardes de la passerelle avant toute dépense : fournisseurs désactivés, tarifs datés, crédit épuisé, plafond atteint,
révocation, facturation incertaine, remplacement de modèle et absence de fuite de clé.

Aucun réseau : ``httpx.MockTransport``. Les plafonds positifs sont fictifs. Ces tests montrent comment la passerelle lit
un refus du fournisseur ; ils ne prouvent pas qu'un plafond fournisseur existe ni qu'il bloque.
"""

from __future__ import annotations

import importlib.util
import json
import socket
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from structlog.testing import capture_logs

from tests.unit.test_models_gateway import OPEN_TEST_GATE
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.models import (
    ChatMessage,
    ModelBudgetPolicy,
    ModelRegistry,
    ModelRegistryEntry,
    ModelRequest,
    ToolSpec,
)
from traderia.core.ports import FixedClock, InMemorySecretStore, SecretValue
from traderia.models_gateway.budget import InMemoryBudgetLedger
from traderia.models_gateway.caps import ModelSpendAuthorization, load_authorization
from traderia.models_gateway.config import check_tariffs, load_registry
from traderia.models_gateway.gateway import GatewaySettings, ModelGateway
from traderia.models_gateway.pricing import OVERHEAD_TOKENS_TOOL_USE, input_token_bound, reservation_for
from traderia.models_gateway.providers.anthropic import AnthropicAdapter
from traderia.models_gateway.providers.base import (
    ProviderAccountError,
    ProviderRejectedError,
    ProviderUnavailableError,
    classify_http_status,
    prepare_call,
)
from traderia.models_gateway.providers.google import GoogleAdapter
from traderia.models_gateway.providers.http import default_client, post_json
from traderia.models_gateway.providers.openai_compatible import OpenAICompatibleAdapter
from traderia.models_gateway.schemas import OutputSchemaRegistry
from traderia.models_gateway.sinks import InMemoryCallSink, InMemoryCostSink, InMemoryResponseArchive, LoggingCallSink
from traderia.models_gateway.tariffs import TariffSheet, load_tariffs

pytestmark = pytest.mark.unit

MODELS = Path(__file__).parents[2] / "config" / "models"
SHEET = load_tariffs(MODELS / "tariffs.anthropic.yaml")
NOW = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
KEY = "valeur-de-test-" + "z" * 16  # construite ici, jamais une clé réelle
GUARDS = ("_entry_guard", "_held_guard")  # gardes de la passerelle : aucune ne montre la clé dans son repr
USD = Decimal("1")
REGISTRY = load_registry(MODELS / "registry.example.yaml")
HAIKU, SONNET = (
    next(e for e in REGISTRY.entries if e.provider_model_id == m) for m in ("claude-haiku-5-5", "claude-sonnet-5-5")
)
OPENAI = SONNET.model_copy(
    update={
        "model_ref": "openai/modele",
        "provider": "openai",
        "endpoint_family": "openai_compatible",
        "base_url": "https://api.openai.com/v1",
        "secret_ref": "models.openai",
    }
)
GOOGLE = SONNET.model_copy(
    update={
        "model_ref": "google/modele",
        "provider": "google",
        "endpoint_family": "google",
        "secret_ref": "models.google",
    }
)
ANSWER = {
    "model": "claude-sonnet-5-5",
    "content": [{"type": "text", "text": "ok"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 10, "output_tokens": 5},
}


class SpySecrets(InMemorySecretStore):
    """Coffre factice qui note chaque nom demandé."""

    def __init__(self) -> None:
        super().__init__(dict.fromkeys(("models.anthropic", "models.openai", "models.google"), KEY))
        self.asked: list[str] = []

    def exists(self, name: str) -> bool:
        self.asked.append(name)
        return super().exists(name)

    def get(self, name: str) -> SecretValue:
        self.asked.append(name)
        return super().get(name)


class Bench:
    def __init__(
        self,
        reply: Callable[[httpx.Request], httpx.Response],
        *entries: ModelRegistryEntry,
        tariffs: TariffSheet | None = SHEET,
        authorized: Decimal = USD,
        clock: FixedClock | None = None,
        secrets: SpySecrets | None = None,
        **settings: Any,
    ) -> None:
        self.sent: list[httpx.Request] = []
        self.clock = clock or FixedClock(NOW)

        def handler(req: httpx.Request) -> httpx.Response:
            self.sent.append(req)
            return reply(req)

        http = httpx.Client(transport=httpx.MockTransport(handler))
        self.policy = ModelBudgetPolicy(policy_version=1, per_request_max_usd=USD, global_daily_usd=USD)
        self.amount = ModelSpendAuthorization(
            paid_daily_usd_authorized=authorized, decided_on=NOW.date(), decided_by="OWNER", note="montant fictif"
        )
        self.ledger = InMemoryBudgetLedger(self.policy, self.amount)
        self.calls, self.costs, self.secrets = InMemoryCallSink(), InMemoryCostSink(), secrets or SpySecrets()
        self.gateway = ModelGateway(
            registry=ModelRegistry(registry_version=1, entries=entries or (SONNET,)),
            ledger=self.ledger,
            adapters={
                "anthropic": AnthropicAdapter(http),
                "openai_compatible": OpenAICompatibleAdapter(http),
                "google": GoogleAdapter(http),
            },
            secrets=self.secrets,
            schemas=OutputSchemaRegistry(),
            clock=self.clock,
            call_sink=self.calls,
            cost_sink=self.costs,
            archive=InMemoryResponseArchive(),
            per_request_max_usd=USD,
            spend_gate=OPEN_TEST_GATE,
            settings=GatewaySettings(**settings),
            sleep=lambda _: None,
            tariffs=tariffs,
        )

    @property
    def spent(self) -> Decimal:
        return self.ledger.spent(("global", self.clock.now().date().isoformat()))


def ask(**over: Any) -> ModelRequest:
    base: dict[str, Any] = {
        "request_id": uuid4(),
        "created_at": NOW,
        "role": "TRADE_DECISION",
        "purpose": "essai hors ligne",
        "messages": (ChatMessage(role="user", content="?"),),
        "data_classes": ("PUBLIC_MARKET",),
        "input_origins": (DataOrigin.SIMULATED,),
        "max_output_tokens": 500,
        "budget_usd_max": USD,
    }
    return ModelRequest.model_validate(base | over)


def error(status: int, kind: str, message: str = "", code: str | None = None) -> Callable[..., httpx.Response]:
    body: dict[str, Any] = {"type": "error", "error": {"type": kind, "message": message}}
    if code:
        body["error"]["details"] = {"error_code": code}
    return lambda _: httpx.Response(status, json=body)


def ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=ANSWER)


def timeout(_: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("slow")


# --- fournisseurs désactivés ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("model", [OPENAI, GOOGLE], ids=["openai", "google"])
def test_a_disabled_provider_reads_no_key_and_opens_no_connection(model: ModelRegistryEntry) -> None:
    b = Bench(ok, model)
    response = b.gateway.complete(ask())
    assert response.status == "NO_MODEL" and "désactivé" in response.error
    assert b.sent == [] and b.secrets.asked == [] and b.spent == 0


def test_a_disabled_provider_is_never_a_fallback_even_if_the_pair_is_qualified() -> None:
    first = SONNET.model_copy(update={"fallback_model_ref": OPENAI.model_ref})
    spare = OPENAI.model_copy(update={"status": "CANDIDATE"})
    pair = frozenset({(first.model_ref, spare.model_ref)})
    b = Bench(error(404, "not_found_error"), first, spare, qualified_fallbacks=pair)  # refus non facturé : repli tenté
    assert b.gateway.complete(ask()).status == "PROVIDER_ERROR"
    assert {r.url.host for r in b.sent} == {"api.anthropic.com"} and "models.openai" not in b.secrets.asked


@pytest.mark.parametrize("url", ["https://api.anthropic.com.example.test", "https://proxy.example.test/v1"])
def test_the_key_only_goes_to_the_official_host(url: str) -> None:
    b = Bench(ok, SONNET.model_copy(update={"base_url": url}))
    assert b.gateway.complete(ask()).status == "NO_MODEL"
    assert b.sent == [] and b.secrets.asked == []


def test_a_future_provider_needs_a_setting_and_a_tariff_not_an_engine_change() -> None:
    sheet = SHEET.model_copy(
        update={
            "provider": "openai",
            "models": tuple(m for m in SHEET.models if m.provider_model_id == "claude-sonnet-5-5"),
        }
    )
    reply = {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {}}
    b = Bench(
        lambda _: httpx.Response(200, json=reply),
        OPENAI,
        tariffs=sheet,
        remote_hosts={"openai_compatible": "api.openai.com"},
    )
    assert b.gateway.complete(ask()).ok and b.sent[0].url.host == "api.openai.com"


# --- tarifs datés -----------------------------------------------------------------------------------------------------


def test_the_shipped_tariffs_cover_the_shipped_registry() -> None:
    assert check_tariffs(REGISTRY, SHEET, NOW) == []
    assert SHEET.read_on == date(2026, 12, 14)
    assert all(url.startswith("https://platform.claude.com/") for url in SHEET.source_urls)


@pytest.mark.parametrize(
    ("now", "reason"),
    [
        (datetime(2026, 12, 13, 23, 59, 59, tzinfo=UTC), "future"),
        (datetime(2026, 12, 14, tzinfo=UTC), None),
        (datetime(2027, 1, 13, 23, 59, 59, tzinfo=UTC), None),
        (datetime(2027, 1, 14, tzinfo=UTC), "expired"),
    ],
)
def test_a_tariff_sheet_has_a_first_and_a_last_day(now: datetime, reason: str | None) -> None:
    assert SHEET.refusal(SONNET, now) == reason


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"provider_model_id": "claude-inconnu"}, "absent"),
        ({"price_input_per_mtok_usd": Decimal("1.99")}, "understated"),
        ({"price_output_per_mtok_usd": Decimal("9.99")}, "understated"),
        ({"price_cached_input_per_mtok_usd": Decimal("0.09")}, "understated"),
        ({"price_input_per_mtok_usd": Decimal("3")}, None),  # plus cher : la réservation reste un majorant
    ],
)
def test_the_registry_price_never_undercuts_the_sheet(change: dict[str, Any], reason: str | None) -> None:
    assert SHEET.refusal(SONNET.model_copy(update=change), NOW) == reason


def test_the_low_haiku_price_requires_the_short_context_limit() -> None:
    assert SHEET.refusal(HAIKU, NOW) is None
    longer = HAIKU.capabilities.model_copy(update={"max_context_tokens": 100_001})
    assert SHEET.refusal(HAIKU.model_copy(update={"capabilities": longer}), NOW) == "understated"


@pytest.mark.parametrize("sheet", [None, SHEET.model_copy(update={"read_on": NOW.date() - timedelta(days=31)})])
def test_no_valid_tariff_means_no_call(sheet: TariffSheet | None) -> None:
    b = Bench(ok, tariffs=sheet)
    response = b.gateway.complete(ask())
    assert response.status == "BUDGET_REFUSED" and "tarifs" in response.error
    assert b.sent == [] and b.spent == 0 and b.calls.records[0].error_class.startswith("budget:tariff-")


def test_a_sheet_cannot_last_more_than_thirty_days() -> None:
    with pytest.raises(ValidationError):
        TariffSheet.model_validate(SHEET.model_dump() | {"valid_calendar_days": 31})


def test_a_request_over_the_declared_context_is_refused_before_any_reservation() -> None:
    b = Bench(ok, HAIKU)
    long = ChatMessage(role="user", content="a" * 100_000)
    assert b.gateway.complete(ask(role="NEWS_TRIAGE", messages=(long,))).status == "CAPABILITY_REFUSED"
    assert b.sent == [] and b.spent == 0


def test_tools_reserve_the_prompt_added_by_the_provider() -> None:
    tool = ToolSpec(name="lookup", description="x", input_schema={})
    assert input_token_bound(ask(tools=(tool,))) - input_token_bound(ask()) > OVERHEAD_TOKENS_TOOL_USE >= 406


# --- compte : crédit, plafond, révocation -----------------------------------------------------------------------------

NO_CREDIT = "Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing."
ACCOUNT_REFUSALS = [
    (error(429, "rate_limit_error", code="enforced_spend_limit_reached"), "spend_cap_reached"),
    (error(400, "invalid_request_error", "You have reached your specified API usage limits."), "spend_cap_reached"),
    (
        error(400, "invalid_request_error", "You have reached your specified workspace API usage limits."),
        "spend_cap_reached",
    ),
    (error(402, "billing_error"), "http_402"),  # paiement refusé
    # crédit épuisé : le code HTTP n'est pas documenté
    *((error(code, "invalid_request_error", NO_CREDIT), "credit_exhausted") for code in (400, 402, 403, 429)),
    (error(401, "authentication_error"), "http_401"),  # clé révoquée
    (error(403, "permission_error"), "http_403"),
]


@pytest.mark.parametrize(("reply", "reason"), ACCOUNT_REFUSALS)
def test_an_account_refusal_stops_at_once_without_retry_or_fallback(
    reply: Callable[[httpx.Request], httpx.Response], reason: str
) -> None:
    first = SONNET.model_copy(update={"fallback_model_ref": HAIKU.model_ref})
    spare = HAIKU.model_copy(update={"status": "CANDIDATE", "allowed_roles": ("TRADE_DECISION",)})
    b = Bench(reply, first, spare, qualified_fallbacks=frozenset({(first.model_ref, spare.model_ref)}))
    response = b.gateway.complete(ask())
    assert response.status == "PROVIDER_ERROR" and response.error == reason
    assert len(b.sent) == 1 and b.spent == 0 and b.ledger.pending_reservations() == 0


@pytest.mark.parametrize(
    "message",
    [
        "You have reached your API usage limits.",  # libellé modifié par le fournisseur
        "Spend limit reached for this workspace.",
        "",
    ],
)
def test_a_cap_whose_wording_changed_still_never_falls_back_to_another_model(message: str) -> None:
    """Un 400 dont le libellé n'est plus reconnu ne doit pas laisser partir un repli vers un autre modèle du même
    compte : un plafond l'arrêterait aussi, et un refus 400 vient de la requête ou du compte, jamais du modèle (les
    capacités sont vérifiées avant l'envoi)."""
    first = SONNET.model_copy(update={"fallback_model_ref": HAIKU.model_ref})
    spare = HAIKU.model_copy(update={"status": "CANDIDATE", "allowed_roles": ("TRADE_DECISION",)})
    b = Bench(
        error(400, "invalid_request_error", message),
        first,
        spare,
        qualified_fallbacks=frozenset({(first.model_ref, spare.model_ref)}),
    )
    response = b.gateway.complete(ask())
    assert response.status == "PROVIDER_ERROR" and response.error == "http_400"
    assert len(b.sent) == 1 and b.spent == 0 and b.ledger.pending_reservations() == 0
    assert {r.model_ref for r in b.calls.records} == {first.model_ref}


# E5b (V21-r1) : 402 et absence de relance cachée. Chaque tentative déclarée fait partir une seule requête HTTP : la
# passerelle n'utilise aucun SDK de fournisseur et son client httpx n'a aucune reprise ; seule la boucle de la
# passerelle, bornée par ``max_attempts_per_model``, peut renvoyer, et elle ne renvoie jamais une facturation
# incertaine vers un fournisseur externe ni un refus du compte.
ONE_SEND = [
    (error(429, "rate_limit_error", "slow down"), "UNCERTAIN"),
    (error(503, "overloaded_error"), "UNCERTAIN"),
    (error(529, "overloaded_error"), "UNCERTAIN"),
    (error(400, "invalid_request_error", "You have reached your API usage limits."), "NOT_BILLED"),
    (error(402, "billing_error"), "NOT_BILLED"),
    (error(429, "rate_limit_error", code="enforced_spend_limit_reached"), "NOT_BILLED"),
]


@pytest.mark.parametrize(
    ("reply", "billing"), ONE_SEND, ids=["429", "503", "529", "400-cap-reworded", "402", "429-cap"]
)
def test_one_request_leaves_even_with_many_declared_attempts_and_a_qualified_fallback(
    reply: Callable[[httpx.Request], httpx.Response], billing: str
) -> None:
    first = SONNET.model_copy(update={"fallback_model_ref": HAIKU.model_ref})
    spare = HAIKU.model_copy(update={"status": "CANDIDATE", "allowed_roles": ("TRADE_DECISION",)})
    b = Bench(
        reply,
        first,
        spare,
        qualified_fallbacks=frozenset({(first.model_ref, spare.model_ref)}),
        max_attempts_per_model=5,
    )
    question = ask()
    assert not b.gateway.complete(question).ok
    assert len(b.sent) == 1 and b.ledger.pending_reservations() == 0
    (record,) = b.calls.records
    assert record.billing == billing and record.model_ref == first.model_ref
    assert b.spent == (reservation_for(SONNET, question) if billing == "UNCERTAIN" else 0)


def test_402_is_an_account_refusal_that_stops_the_request() -> None:
    assert classify_http_status(402) is ProviderAccountError and ProviderAccountError.stops_request
    assert ProviderAccountError.billing == "NOT_BILLED" and not ProviderAccountError.retryable


def test_the_production_client_has_no_hidden_retry_and_no_provider_sdk(monkeypatch: pytest.MonkeyPatch) -> None:
    # preuve par le comportement, sans attribut privé de ``httpx`` : chaque ouverture de connexion du client de
    # production est comptée et refusée, sans aucun socket ouvert ; une relance du transport en ferait plusieurs
    attempts: list[object] = []

    def refuse(address: object, *args: object, **kwargs: object) -> socket.socket:
        attempts.append(address)
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(socket, "create_connection", refuse)
    with default_client() as client, pytest.raises(ProviderUnavailableError):
        post_json(client, "http://127.0.0.1:9/v1/messages", headers={}, body={}, timeout_seconds=1.0)
    assert attempts == [("127.0.0.1", 9)]
    assert client.follow_redirects is False and client.trust_env is False
    assert [n for n in ("anthropic", "openai", "google.genai") if _spec(n) is not None] == []


def _spec(name: str) -> object:
    try:
        return importlib.util.find_spec(name)
    except ModuleNotFoundError:  # paquet parent absent (``google``)
        return None


# H-MODELS-01 : la documentation d'Anthropic (« Claude API errors », lue le 2026-12-15) ne dit rien de la facturation
# d'un 429, d'un 503 ou d'un 529. Option prudente (décision V20-r1) : facturation incertaine, réservation entière
# imputée et gardée jusqu'à réconciliation ; un fournisseur externe ne reçoit jamais la même requête une seconde fois,
# ni en relance ni en repli.
OVERLOADS = [
    error(429, "rate_limit_error", "slow down"),
    error(503, "overloaded_error"),
    error(529, "overloaded_error"),
]


@pytest.mark.parametrize("reply", OVERLOADS, ids=["429", "503", "529"])
def test_an_overload_or_rate_limit_is_charged_in_full_and_never_sent_again(
    reply: Callable[[httpx.Request], httpx.Response],
) -> None:
    first = SONNET.model_copy(update={"fallback_model_ref": HAIKU.model_ref})
    spare = HAIKU.model_copy(update={"status": "CANDIDATE", "allowed_roles": ("TRADE_DECISION",)})
    b = Bench(reply, first, spare, qualified_fallbacks=frozenset({(first.model_ref, spare.model_ref)}))
    question = ask()
    response = b.gateway.complete(question)
    assert not response.ok and response.error.startswith("http_")
    assert len(b.sent) == 1 and b.spent == reservation_for(SONNET, question)
    assert b.ledger.pending_reservations() == 0  # imputée, jamais libérée
    (record,) = b.calls.records
    assert record.billing == "UNCERTAIN" and record.cost_usd == record.reserved_usd


# --- facturation incertaine et remplacement de modèle -----------------------------------------------------------------


@pytest.mark.parametrize("reply", [timeout, error(500, "api_error"), error(504, "timeout_error")])
def test_an_uncertain_bill_is_charged_in_full_and_never_sent_again(
    reply: Callable[[httpx.Request], httpx.Response],
) -> None:
    first = SONNET.model_copy(update={"fallback_model_ref": HAIKU.model_ref})
    spare = HAIKU.model_copy(update={"status": "CANDIDATE", "allowed_roles": ("TRADE_DECISION",)})
    b = Bench(reply, first, spare, qualified_fallbacks=frozenset({(first.model_ref, spare.model_ref)}))
    question = ask()
    assert not b.gateway.complete(question).ok
    assert len(b.sent) == 1 and b.spent == reservation_for(SONNET, question)


@pytest.mark.parametrize(
    ("qualified", "models"), [(False, {"claude-sonnet-5-5"}), (True, {"claude-sonnet-5-5", "claude-haiku-5-5"})]
)
def test_a_paid_model_is_replaced_only_by_a_prequalified_one(qualified: bool, models: set[str]) -> None:
    first = SONNET.model_copy(update={"fallback_model_ref": HAIKU.model_ref})
    spare = HAIKU.model_copy(update={"status": "CANDIDATE", "allowed_roles": ("TRADE_DECISION",)})
    pairs = frozenset({(first.model_ref, spare.model_ref)}) if qualified else frozenset()
    b = Bench(error(404, "not_found_error"), first, spare, qualified_fallbacks=pairs)  # refus non facturé
    b.gateway.complete(ask())
    assert {r.model_ref for r in b.calls.records} == {f"anthropic/{m}" for m in models}


def test_a_restart_does_not_give_the_spent_budget_back() -> None:
    b = Bench(timeout)
    b.gateway.complete(ask())
    again = InMemoryBudgetLedger(b.policy, b.amount)
    again.restore(b.calls.records)
    assert again.spent(("global", NOW.date().isoformat())) == b.spent > 0


def test_compared_models_get_the_same_declared_effort() -> None:
    """Sans réglage, Haiku et Sonnet prendraient des défauts différents et la comparaison serait faussée."""
    second = HAIKU.model_copy(update={"allowed_roles": ("TRADE_DECISION",)})
    for model in (SONNET, second):
        b = Bench(ok, model, effort_by_role={"TRADE_DECISION": "medium"})
        assert b.gateway.complete(ask()).ok
        assert json.loads(b.sent[0].content)["output_config"] == {"effort": "medium"}
    question = ask()
    digests = {
        Bench(ok, effort_by_role=e).gateway.complete(question).parameters_sha256
        for e in ({}, {"TRADE_DECISION": "low"}, {"TRADE_DECISION": "medium"})
    }
    assert len(digests) == 3


# --- budget nul et enveloppes -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["NEWS_TRIAGE", "TRADE_DECISION", "RESEARCH"])
def test_the_shipped_zero_budget_refuses_every_envelope(role: str) -> None:
    amount = load_authorization(MODELS / "authorization.yaml").paid_daily_usd_authorized
    b = Bench(ok, HAIKU, SONNET, authorized=amount)
    assert b.gateway.complete(ask(role=role)).status == "BUDGET_REFUSED"
    assert b.sent == [] and b.spent == 0


def test_an_experiment_cannot_charge_another_envelope() -> None:
    b = Bench(ok)
    assert b.gateway.complete(ask(lab_experiment_id=uuid4())).status == "BUDGET_REFUSED"
    assert b.sent == [] and b.calls.records[0].error_class == "budget:envelope"


# --- clé --------------------------------------------------------------------------------------------------------------


def test_a_subscription_login_or_an_environment_key_is_never_used(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        monkeypatch.setenv(name, KEY)
    sent: list[httpx.Request] = []

    def record(req: httpx.Request) -> httpx.Response:
        sent.append(req)
        return ok(req)

    adapter = AnthropicAdapter(httpx.Client(transport=httpx.MockTransport(record)))
    call = prepare_call(ask(), None, None, None)
    for value in (None, SecretValue("sk-ant-" + "oat01-" + "valeur-de-test")):
        with pytest.raises(ProviderRejectedError):
            adapter.invoke(SONNET, ask(), call, value)
    assert sent == []


@pytest.mark.parametrize("reply", [ok, timeout, error(401, "authentication_error", KEY), error(500, "api_error", KEY)])
def test_the_key_appears_in_no_log_record_cost_or_response(reply: Callable[[httpx.Request], httpx.Response]) -> None:
    b = Bench(reply)
    with capture_logs() as logs:
        response = b.gateway.complete(ask())
        for item in b.calls.records:
            LoggingCallSink().record_call(item)
    assert b.sent[0].headers["x-api-key"] == KEY and logs
    for shown in (logs, b.calls.records, b.costs.entries, response, *(b.gateway.__dict__[g] for g in GUARDS)):
        assert KEY not in repr(shown)
    assert KEY not in response.model_dump_json()
