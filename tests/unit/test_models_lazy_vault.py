"""Le coffre n'est lu qu'au premier envoi autorisé : jamais à la construction, jamais pour une requête refusée avant.

Avant ce changement, la passerelle lisait toutes les clés des fournisseurs éligibles dès sa construction, pour sa garde
de rédaction, même avec un budget à zéro. Désormais :

- à l'entrée, la garde cherche les motifs de clé connus (``SECRET_PATTERNS``) sans lire le coffre ; une fois le coffre
  lu, elle compare aussi les valeurs détenues dès l'entrée ;
- après une réservation acceptée et avant l'envoi, le coffre est lu une fois, et la garde complète (valeurs exactes)
  s'applique ; un refus à ce moment libère la réservation, sans facturation, et rien ne part.

Aucun réseau : ``httpx.MockTransport`` (``Bench``).
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.unit.test_models_safeguards import HAIKU, KEY, MODELS, SONNET, Bench, ask, ok
from traderia.core.contracts.models import ChatMessage
from traderia.models_gateway.caps import load_authorization

pytestmark = pytest.mark.unit

ZERO = load_authorization(MODELS / "authorization.yaml").paid_daily_usd_authorized


def test_building_the_gateway_reads_no_secret() -> None:
    b = Bench(ok)
    assert b.secrets.asked == []


@pytest.mark.parametrize("role", ["NEWS_TRIAGE", "TRADE_DECISION", "RESEARCH"])
def test_the_zero_budget_never_reads_the_vault_from_construction_to_refusal(role: str) -> None:
    assert Decimal(0) == ZERO
    b = Bench(ok, HAIKU, SONNET, authorized=ZERO)
    assert b.gateway.complete(ask(role=role)).status == "BUDGET_REFUSED"
    assert b.secrets.asked == [] and b.sent == [] and b.spent == 0


def test_a_policy_refusal_reads_no_secret() -> None:
    b = Bench(ok)
    assert b.gateway.complete(ask(data_classes=("ACCOUNT_STATE",))).status == "DATA_CLASS_REFUSED"
    assert b.secrets.asked == [] and b.sent == []


def test_a_key_pattern_is_refused_at_entry_without_reading_the_vault() -> None:
    b = Bench(ok)
    leak = ChatMessage(role="user", content="contexte sk-ant-" + "a" * 16 + " fin")
    response = b.gateway.complete(ask(messages=(leak,)))
    assert response.status == "SECRET_REFUSED"
    assert b.secrets.asked == [] and b.sent == [] and b.ledger.pending_reservations() == 0


def test_a_held_value_is_refused_after_the_reservation_and_before_any_send() -> None:
    b = Bench(ok)
    leak = ChatMessage(role="user", content=f"contexte {KEY} fin")
    response = b.gateway.complete(ask(messages=(leak,)))
    assert response.status == "SECRET_REFUSED" and KEY not in response.error and KEY not in repr(response)
    assert b.sent == [] and b.spent == 0 and b.ledger.pending_reservations() == 0  # réservation libérée
    record = b.calls.records[-1]
    assert record.status == "SECRET_REFUSED" and record.billing == "NOT_BILLED" and record.cost_usd == 0
    assert record.error_class == "secret:held-value"  # refus après réservation, distinct du refus d'entrée
    assert KEY not in repr(b.calls.records) and KEY not in repr(b.costs.entries)
    assert set(b.secrets.asked) == {"models.anthropic"}  # le coffre est lu ici, au premier envoi autorisé


def test_once_read_the_held_values_are_refused_at_entry() -> None:
    b = Bench(ok)
    assert b.gateway.complete(ask()).status == "OK"
    first = len(b.calls.records)
    leak = ChatMessage(role="user", content=f"contexte {KEY} fin")
    assert b.gateway.complete(ask(messages=(leak,))).status == "SECRET_REFUSED"
    assert len(b.sent) == 1 and b.ledger.pending_reservations() == 0
    assert b.calls.records[first].error_class == "secret_refused"  # refus d'entrée, sans réservation


def test_the_vault_is_read_once_for_many_requests() -> None:
    b = Bench(ok)
    for _ in range(3):
        assert b.gateway.complete(ask()).status == "OK"
    reads = [name for name in b.secrets.asked if name == "models.anthropic"]
    # une lecture pour la garde (exists et get), puis exists et get à chaque envoi, comme avant
    assert len(reads) == 2 + 2 * 3
