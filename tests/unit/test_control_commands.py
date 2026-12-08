"""Assemblage et signature des commandes d'ouverture (jalon 1.6, incrément 3, partie pure).

Une commande n'existe que pour une intention approuvée par le Risk Engine ET autorisée par le Compliance Engine,
avec des décisions fraîches, pour le compte et le mode liés. Elle est signée par la clé active du trousseau (clés de
test seulement). Tout écart lève ``CommandRefusedError`` : aucune commande, donc aucun ordre.
"""

from __future__ import annotations

import secrets
import typing
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.factories import HMAC_KEY_ID, NOW, intent
from tests.unit.test_compliance_rules import risk
from traderia.control import commands
from traderia.control.commands import (
    AccountBinding,
    CommandRefusedError,
    CommandSettings,
    assemble_order_command,
)
from traderia.control.keys import HmacKeyRing
from traderia.core.contracts import (
    ComplianceDecision,
    ComplianceStatus,
    DataOrigin,
    OrderType,
    RiskDecisionStatus,
    TradeIntent,
    TradingMode,
)
from traderia.core.ids import order_comment
from traderia.core.signing import SignatureError

COMMAND_ID = UUID("01890000-0000-7000-8000-0000000000c1")
# Clés de test tirées au hasard à chaque exécution : aucune clé littérale ni fichier de clé dans le dépôt.
RING = HmacKeyRing(HMAC_KEY_ID, {HMAC_KEY_ID: secrets.token_bytes(32)})
SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"
BINDING = AccountBinding(
    account_ref="xm-demo-a",
    mode=TradingMode.DEMO,
    expected_login=12345678,  # identifiant de test, jamais un vrai numéro de compte
    expected_server="Demo-Server-Test",
    magic=101,
)
SETTINGS = CommandSettings()


def compliance(intent_id: UUID, **over: Any) -> ComplianceDecision:
    base: dict[str, Any] = dict(
        decision_id=uuid4(),
        intent_id=intent_id,
        decided_at=NOW,
        status=ComplianceStatus.ALLOWED,
        checks=({"rule_id": "compliance.rate", "passed": True},),
    )
    base.update(over)
    return ComplianceDecision.model_validate(base)


def assemble(i: TradeIntent, **over: Any) -> Any:
    args: dict[str, Any] = dict(
        intent=i,
        risk=risk(i.intent_id),
        compliance=compliance(i.intent_id),
        binding=BINDING,
        keyring=RING,
        now=NOW + timedelta(seconds=1),
        settings=SETTINGS,
        command_id_factory=lambda: COMMAND_ID,
    )
    args.update(over)
    return assemble_order_command(**args)


def test_settings_defaults_and_bounds() -> None:
    assert SETTINGS.command_ttl_seconds == 30
    assert SETTINGS.decision_max_age_seconds == 60
    assert SETTINGS.max_deviation_points == 20  # PROVISOIRE
    assert commands.DEVIATION_HYPOTHESIS == "H-XM-EXEC-DEVIATION"
    for bad in (
        {"command_ttl_seconds": 0},
        {"command_ttl_seconds": 301},
        {"decision_max_age_seconds": 301},
        {"max_deviation_points": 1001},
    ):
        with pytest.raises(ValueError, match="hors bornes"):
            CommandSettings(**bad)


def test_an_approved_and_allowed_market_intent_becomes_a_signed_command() -> None:
    i = intent()
    r, c = risk(i.intent_id), compliance(i.intent_id)
    command = assemble(i, risk=r, compliance=c)
    assert command.command_id == COMMAND_ID
    assert (command.intent_id, command.risk_decision_id, command.compliance_decision_id) == (
        i.intent_id,
        r.decision_id,
        c.decision_id,
    )
    assert command.volume_lots == r.volume_lots
    assert command.price is None
    assert command.stop_loss == i.stop_loss
    assert command.take_profit == i.take_profit
    assert command.comment == order_comment(COMMAND_ID)
    assert command.key_id == HMAC_KEY_ID
    assert command.expected_login == 12345678
    assert command.magic == 101
    assert command.max_deviation_points == 20
    assert command.created_at == NOW + timedelta(seconds=1)
    assert command.expires_at == NOW + timedelta(seconds=31)
    RING.verify(command)  # signature valide


def test_the_command_never_outlives_its_intent() -> None:
    i = intent(expires_at=NOW + timedelta(seconds=10))
    assert assemble(i).expires_at == i.expires_at


def test_a_tampered_command_fails_verification() -> None:
    command = assemble(intent())
    tampered = command.model_copy(update={"volume_lots": Decimal("5")})
    with pytest.raises(SignatureError):
        RING.verify(tampered)


def test_a_pending_intent_carries_its_price_and_expiry() -> None:
    i = intent(
        order_type=OrderType.LIMIT,
        entry_price=Decimal("4540.10"),
        stop_loss=Decimal("4530.10"),
        take_profit=Decimal("4590.00"),
        pending_expires_at=NOW + timedelta(hours=1),
    )
    command = assemble(i)
    assert command.price == Decimal("4540.10")
    assert command.pending_expires_at == i.pending_expires_at


def _rejected_risk(intent_id: UUID) -> Any:
    return risk(
        intent_id,
        status=RiskDecisionStatus.REJECTED,
        volume_lots=None,
        risk_amount=None,
        risk_fraction=None,
        margin_required=None,
        checks=({"rule_id": "risk.kill_switch", "passed": False, "detail": "pause"},),
    )


@pytest.mark.parametrize(
    ("case", "reason"),
    [
        ("risk_rejected", "Risk Engine"),
        ("risk_other_intent", "autre intention"),
        ("compliance_rejected", "Compliance Engine"),
        ("compliance_delayed", "différée"),
        ("compliance_other_intent", "autre intention"),
        ("risk_stale", "périmée"),
        ("compliance_stale", "périmée"),
        ("risk_future", "futur"),
        ("intent_expired", "échue"),
        ("other_account", "compte"),
        ("other_mode", "mode"),
    ],
)
def test_every_gap_refuses_the_command(case: str, reason: str) -> None:
    i = intent()
    over: dict[str, Any] = {
        "risk_rejected": {"risk": _rejected_risk(i.intent_id)},
        "risk_other_intent": {"risk": risk(uuid4())},
        "compliance_rejected": {
            "compliance": compliance(
                i.intent_id,
                status=ComplianceStatus.REJECTED,
                checks=({"rule_id": "compliance.duplicate_intent", "passed": False, "detail": "doublon"},),
            )
        },
        "compliance_delayed": {
            "compliance": compliance(
                i.intent_id,
                status=ComplianceStatus.DELAYED,
                not_before=NOW + timedelta(seconds=10),
                checks=({"rule_id": "compliance.rate", "passed": False, "detail": "plafond"},),
            )
        },
        "compliance_other_intent": {"compliance": compliance(uuid4())},
        "risk_stale": {"risk": risk(i.intent_id, decided_at=NOW - timedelta(seconds=60))},
        "compliance_stale": {"compliance": compliance(i.intent_id, decided_at=NOW - timedelta(seconds=60))},
        "risk_future": {"risk": risk(i.intent_id, decided_at=NOW + timedelta(seconds=10))},
        "intent_expired": {"now": i.expires_at},
        "other_account": {
            "binding": AccountBinding(
                account_ref="xm-demo-b",
                mode=TradingMode.DEMO,
                expected_login=12345679,
                expected_server="Demo-Server-Test",
                magic=101,
            )
        },
        "other_mode": {
            "binding": AccountBinding(
                account_ref="xm-demo-a",
                mode=TradingMode.REAL,
                expected_login=12345678,
                expected_server="Demo-Server-Test",
                magic=101,
            )
        },
    }[case]
    with pytest.raises(CommandRefusedError, match=reason):
        assemble(i, **over)


def test_real_mode_stays_locked_even_with_matching_bindings() -> None:
    real = intent(mode=TradingMode.REAL, data_origin=DataOrigin.XM_REAL)
    binding = AccountBinding(
        account_ref="xm-demo-a",
        mode=TradingMode.REAL,
        expected_login=12345678,
        expected_server="Demo-Server-Test",
        magic=101,
    )
    with pytest.raises(CommandRefusedError, match="réel"):
        assemble(real, binding=binding)


def test_only_the_active_key_signs() -> None:
    other = HmacKeyRing(
        "order-hmac-2027-01",
        {"order-hmac-2027-01": secrets.token_bytes(32), HMAC_KEY_ID: secrets.token_bytes(32)},
    )
    command = assemble(intent(), keyring=other)
    assert command.key_id == "order-hmac-2027-01"
    other.verify(command)


def test_no_production_code_signs_with_a_key_not_loaded_through_control_keys() -> None:
    """Seul le trousseau de ``control/keys`` (clés tirées du coffre-fort) appelle la signature et la vérification
    HMAC ; l'assemblage n'accepte qu'un ``HmacKeyRing``, jamais des octets de clé."""
    allowed = {SRC / "core" / "signing.py", SRC / "control" / "keys.py"}
    callers = sorted(
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if path not in allowed
        and ("hmac_sign(" in (text := path.read_text(encoding="utf-8")) or "hmac_verify(" in text)
    )
    assert not callers, f"signature HMAC hors du trousseau : {callers}"
    hints = typing.get_type_hints(assemble_order_command)
    assert hints["keyring"] is HmacKeyRing
    assert not any(hint is bytes for hint in hints.values())
