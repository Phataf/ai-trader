"""Portée de la lecture du coffre et derniers contrôles avant l'envoi (V16, propriétés 3 à 7 et 10).

- une réservation refusée (plafond, plafond de la requête, tarif absent ou périmé) ne lit aucune clé ;
- la clé d'un fournisseur désactivé n'est jamais lue ;
- seule la clé du fournisseur de la tentative est lue, au plus une fois, même avec d'autres fournisseurs éligibles ;
- un tarif qui cesse de valoir entre la réservation et l'envoi arrête l'envoi, réservation libérée sans facturation ;
- clé absente, coffre illisible ou échec de l'appel : aucune réservation ne reste pendante ;
- des requêtes concurrentes ne lisent pas deux fois la même clé et ne réservent pas deux fois la même requête.

Aucun réseau : ``httpx.MockTransport`` (``Bench``). Montants fictifs.
"""

from __future__ import annotations

import threading
import time as clock_time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal

import httpx
import pytest

from tests.unit.test_models_safeguards import (
    KEY,
    OPENAI,
    SHEET,
    SONNET,
    USD,
    Bench,
    SpySecrets,
    ask,
    error,
    ok,
    timeout,
)
from traderia.core.ports import FixedClock, SecretValue
from traderia.models_gateway.tariffs import TariffSheet

pytestmark = pytest.mark.unit

ANTHROPIC_KEY, OPENAI_KEY = "models.anthropic", "models.openai"
TWO_HOSTS = {"anthropic": "api.anthropic.com", "openai_compatible": "api.openai.com"}
# deux fournisseurs éligibles, un rôle chacun : seul celui de la requête doit voir sa clé lue
ANTH_TRADE = SONNET.model_copy(update={"allowed_roles": ("TRADE_DECISION",)})
OAI_RESEARCH = OPENAI.model_copy(update={"allowed_roles": ("RESEARCH",), "status": "ACTIVE"})


class GetCounter(SpySecrets):
    """Coffre factice qui compte les ``get`` et peut ralentir ou avancer l'horloge pendant la lecture."""

    def __init__(self, on_get: Callable[[], None] | None = None, *, missing: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.gets: list[str] = []
        self._on_get = on_get
        for name in missing:
            self._values.pop(name)

    def get(self, name: str) -> SecretValue:
        self.gets.append(name)
        if self._on_get is not None:
            self._on_get()
        return super().get(name)


class VaultReadError(RuntimeError):
    pass


def _last_valid_instant(sheet: TariffSheet) -> datetime:
    return datetime.combine(sheet.last_valid_day, time(23, 59, 59), tzinfo=UTC)


# --- 3. aucune lecture après un refus budgétaire ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("label", "bench", "request_over"),
    [
        ("plafond quotidien", lambda: Bench(ok, authorized=Decimal("0.000001")), {}),
        ("plafond de la requête", lambda: Bench(ok), {"budget_usd_max": Decimal("0.000001")}),
        ("relevé de tarifs absent", lambda: Bench(ok, tariffs=None), {}),
        (
            "relevé de tarifs périmé",
            lambda: Bench(ok, clock=FixedClock(_last_valid_instant(SHEET) + timedelta(seconds=1))),
            {},
        ),
    ],
)
def test_a_budget_refusal_reads_no_key(label: str, bench: Callable[[], Bench], request_over: dict[str, object]) -> None:
    b = bench()
    response = b.gateway.complete(ask(**request_over))
    assert response.status == "BUDGET_REFUSED", label
    assert b.secrets.asked == [] and b.sent == [] and b.ledger.pending_reservations() == 0


def test_a_budget_refusal_after_a_paid_call_reads_nothing_more() -> None:
    b = Bench(ok)
    assert b.gateway.complete(ask()).status == "OK"
    read = list(b.secrets.asked)
    assert b.gateway.complete(ask(budget_usd_max=Decimal("0.000001"))).status == "BUDGET_REFUSED"
    assert b.secrets.asked == read and len(b.sent) == 1


# --- 4. aucune lecture de la clé d'un fournisseur désactivé ------------------------------------------------------


def test_a_disabled_provider_key_is_never_read() -> None:
    b = Bench(ok, ANTH_TRADE, OAI_RESEARCH)  # réglage par défaut : Anthropic seul activé
    assert b.gateway.complete(ask(role="RESEARCH")).status == "NO_MODEL"
    assert b.secrets.asked == [] and b.sent == []
    assert b.gateway.complete(ask(role="TRADE_DECISION")).status == "OK"
    assert OPENAI_KEY not in b.secrets.asked and set(b.secrets.asked) == {ANTHROPIC_KEY}


# --- 5. seule la clé du fournisseur autorisé, sans tout charger à la première réservation ------------------------


def test_only_the_key_of_the_provider_called_is_read() -> None:
    vault = GetCounter()
    b = Bench(ok, ANTH_TRADE, OAI_RESEARCH, secrets=vault, remote_hosts=TWO_HOSTS)
    assert b.gateway.complete(ask(role="TRADE_DECISION")).status == "OK"
    assert vault.gets == [ANTHROPIC_KEY] and OPENAI_KEY not in vault.asked
    # l'autre fournisseur, activé ici, est refusé à la réservation (aucun relevé de ses tarifs) : sa clé reste non lue
    assert b.gateway.complete(ask(role="RESEARCH")).status == "BUDGET_REFUSED"
    assert vault.gets == [ANTHROPIC_KEY] and OPENAI_KEY not in vault.asked


# --- 6. aucun envoi si l'admission cesse de valoir entre la réservation et l'appel -------------------------------


def test_the_reservation_instant_is_valid_on_its_own() -> None:
    b = Bench(ok, clock=FixedClock(_last_valid_instant(SHEET)))
    assert b.gateway.complete(ask()).status == "OK" and len(b.sent) == 1


def test_a_tariff_that_lapses_between_reservation_and_send_stops_the_send() -> None:
    clock = FixedClock(_last_valid_instant(SHEET))
    vault = GetCounter(on_get=lambda: clock.advance(2))  # la lecture du coffre fait passer minuit UTC
    b = Bench(ok, clock=clock, secrets=vault)
    response = b.gateway.complete(ask())
    assert response.status == "BUDGET_REFUSED" and response.cost_usd == 0
    assert b.sent == [] and b.ledger.pending_reservations() == 0
    reserved_day = SHEET.last_valid_day.isoformat()
    assert b.ledger.spent(("global", reserved_day)) == 0 and b.ledger.committed(("global", reserved_day)) == 0
    record = b.calls.records[-1]
    assert record.error_class == "budget:send-expired" and record.billing == "NOT_BILLED" and record.cost_usd == 0
    assert KEY not in repr(b.calls.records)


# --- 7. réservation libérée : clé absente, coffre illisible, appel en échec --------------------------------------


def test_a_missing_key_releases_the_reservation_and_sends_nothing() -> None:
    b = Bench(ok, secrets=GetCounter(missing=(ANTHROPIC_KEY,)))
    response = b.gateway.complete(ask())
    assert response.status == "PROVIDER_ERROR" and response.error == "secret_absent" and response.cost_usd == 0
    assert b.sent == [] and b.ledger.pending_reservations() == 0 and b.spent == 0


def test_an_unreadable_vault_releases_the_reservation_and_propagates() -> None:
    def fail() -> None:
        raise VaultReadError("coffre illisible")

    b = Bench(ok, secrets=GetCounter(on_get=fail))
    with pytest.raises(VaultReadError):
        b.gateway.complete(ask())
    assert b.sent == [] and b.ledger.pending_reservations() == 0 and b.spent == 0
    record = b.calls.records[-1]
    assert record.error_class == "secret_unreadable" and record.billing == "NOT_BILLED"


@pytest.mark.parametrize("reply", [timeout, error(500, "api_error", "panne"), error(401, "authentication_error", "")])
def test_a_failed_call_leaves_no_pending_reservation(reply: Callable[[httpx.Request], httpx.Response]) -> None:
    b = Bench(reply)
    response = b.gateway.complete(ask())
    assert not response.ok and b.sent and b.ledger.pending_reservations() == 0


# --- 10. concurrence : ni double lecture, ni double réservation ------------------------------------------------------


def test_concurrent_first_requests_read_the_key_once() -> None:
    vault = GetCounter(on_get=lambda: clock_time.sleep(0.05))  # élargit la fenêtre d'une course éventuelle
    b = Bench(ok, secrets=vault)
    start = threading.Barrier(8)

    def run() -> str:
        start.wait(5)
        return b.gateway.complete(ask()).status

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = [f.result(timeout=10) for f in [pool.submit(run) for _ in range(8)]]
    assert statuses == ["OK"] * 8 and len(b.sent) == 8
    assert vault.gets == [ANTHROPIC_KEY] and b.ledger.pending_reservations() == 0


def test_the_same_request_sent_concurrently_is_reserved_once() -> None:
    release = threading.Event()

    def slow(req: httpx.Request) -> httpx.Response:
        release.wait(5)
        return ok(req)

    b = Bench(slow)
    req = ask()
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(b.gateway.complete, req) for _ in range(4)]
        deadline = clock_time.monotonic() + 5
        while not b.sent and clock_time.monotonic() < deadline:
            clock_time.sleep(0.005)
        release.set()
        results = [f.result(timeout=10) for f in futures]
    assert all(r is results[0] for r in results) and results[0].status == "OK"
    assert len(b.sent) == 1 and len(b.calls.records) == 1 and b.ledger.pending_reservations() == 0
    assert b.spent == results[0].cost_usd and b.spent <= USD
