"""Droits réduits de ``tia_ui`` (migration 0012) : ce qui se prouve sans base.

- Les montants que la vue ``tia.account_snapshot_latest`` accepte couvrent ce que la collecte écrit : la forme
  canonique n'a jamais d'exposant, même pour une marge nulle.
- ``tia_ui`` lit le corps des documents signés (recalcul des empreintes) par une vue qui retient tout corps inattendu.
  Ses clés admises sont exactement celles des contrats, et aucun document porteur d'un compte n'entre au registre.
"""

from __future__ import annotations

import json
import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast, get_args
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.factories import NOW, mandate
from tests.factories import account as contract_account
from tests.fake_broker_support import FX, START, account, make_broker
from tests.unit.test_mt5_translate import normalizer
from traderia.control.registry import DocumentRegistry, global_budget_registry, mandate_registry
from traderia.core.contracts import (
    AccountSnapshot,
    GlobalLossBudget,
    Mandate,
    RealUnlockDocument,
    SignedEnvelope,
    TradingMode,
)
from traderia.core.contracts.enums import MarginMode, Side
from traderia.core.ids import uuid7
from traderia.core.safety import RealTradingLockedError
from traderia.core.signing import seal
from traderia.mt5 import translate
from traderia.storage.chained_log import ChainedLog
from traderia.storage.db import roles as r
from traderia.storage.db.records import payload_of
from traderia.storage.db.truth import CATEGORIES

pytestmark = pytest.mark.unit

SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"
AMOUNTS = ("balance", "equity", "margin", "free_margin")
ACCOUNT_FIELDS = {"login", "server", "expected_login", "expected_server"}


def _amounts(snapshot: AccountSnapshot) -> dict[str, Any]:
    payload = json.loads(payload_of(snapshot)[0])  # exactement ce que ``ContractStore`` écrit dans ``payload``
    return {name: payload[name] for name in AMOUNTS}


def _broker_snapshot(balance: str, *, position: bool) -> AccountSnapshot:
    broker = make_broker(account=account(balance=Decimal(balance)))
    tick = broker.push_tick(FX, Decimal("1.10000"), Decimal("1.10010"))
    if position:
        broker.inject_position(FX, Side.BUY, Decimal("0.01"), stop_loss=Decimal("1.09000"))
    return translate.account_snapshot(
        broker.account_info(),
        broker.terminal_info(),
        broker.positions(),
        source=broker,
        mode=TradingMode.DEMO,
        account_ref="xm-demo-a",
        snapshot_id=uuid7(),
        captured_at=START,
        server_time_raw_msc=tick.time_msc,
        normalizer=normalizer(),
    )


# --- montants -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("position", [False, True], ids=["marge-nulle", "position-ouverte"])
@pytest.mark.parametrize("balance", ["100", "0", "0.01", "0E-8", "1E+5", "99999999.99", "1234567890123.45"])
def test_every_fake_broker_amount_is_readable_through_the_view(balance: str, position: bool) -> None:
    amounts = _amounts(_broker_snapshot(balance, position=position))
    for name, value in amounts.items():
        assert isinstance(value, str) and re.fullmatch(r.UI_AMOUNT_RE, value), (name, value)
    assert (amounts["margin"] == "0") is not position


@pytest.mark.parametrize(
    ("value", "written"),
    [
        (Decimal(0).quantize(Decimal("1e-8")), "0"),  # s'affiche « 0E-8 » en Python
        (Decimal("1E-8"), "0.00000001"),
        (Decimal("1E+17"), "1" + "0" * 17),
        (Decimal(repr(0.1 + 0.2)), "0.30000000000000004"),  # flottant de MetaTrader 5, traduit par ``repr``
        (Decimal("-12.50"), "-12.5"),
    ],
)
def test_the_canonical_form_never_uses_an_exponent(value: Decimal, written: str) -> None:
    assert _amounts(contract_account(balance=value))["balance"] == written
    assert re.fullmatch(r.UI_AMOUNT_RE, written)


def test_a_giant_amount_is_refused_once_written() -> None:
    written = _amounts(contract_account(balance=Decimal("1E+18")))["balance"]
    assert re.fullmatch(r.UI_AMOUNT_RE, written) is None  # la vue rend NULL : « Inconnue », jamais un faux montant


@pytest.mark.parametrize("value", ["1e5", "0E-8", "NaN", "Infinity", "0x10", "1.", ".5", "+1", " 1", ""])
def test_foreign_number_forms_are_refused(value: str) -> None:
    assert re.fullmatch(r.UI_AMOUNT_RE, value) is None


def test_margin_modes_of_the_view_are_the_enumeration() -> None:
    assert set(r.UI_MARGIN_MODES) == {mode.value for mode in MarginMode}


# --- liste des droits -----------------------------------------------------------------------------------------------


def test_exactly_ten_objects_and_none_of_the_forbidden_ones() -> None:
    granted = {*r.UI_COLUMN_GRANTS, *r.UI_VIEW_COLUMNS}
    assert len(granted) == len(r.UI_COLUMN_GRANTS) + len(r.UI_VIEW_COLUMNS) == 10
    for word in (
        "command",
        "intent",
        "message",
        "acl",
        "lease",
        "certificate",
        "deals",
        "account_snapshots",
        "document_registry",
    ):
        assert not [name for name in granted - {r.UI_REGISTRY_VIEW} if word in name]
    columns = {c for group in (r.UI_COLUMN_GRANTS, r.UI_VIEW_COLUMNS) for names in group.values() for c in names}
    assert columns.isdisjoint({"payload", "detail", "body", "login", "server", "leverage", "positions", "last_error"})


# --- corps des journaux : aucun document porteur d'un compte n'entre dans document_registry -------------------------


def _property_names(node: object) -> set[str]:
    if isinstance(node, dict):
        properties = node.get("properties")
        names = set(properties) if isinstance(properties, dict) else set()
        return names.union(*(_property_names(value) for value in node.values()))
    if isinstance(node, list):
        return set().union(*(_property_names(value) for value in node))
    return set()


def test_no_registrable_document_names_an_account_while_the_ui_reads_bodies() -> None:
    """Échoue si un type de document admis au registre porte un numéro de compte ou un serveur. Il faudrait alors
    retirer ``body_json`` à ``tia_ui`` ou séparer ce document, jamais adapter ce test."""
    assert "body_json" in r.UI_VIEW_COLUMNS[r.UI_REGISTRY_VIEW]
    (parameter,) = DocumentRegistry.__type_params__
    admitted = set(get_args(cast(Any, parameter).__bound__))
    assert admitted == {Mandate, GlobalLossBudget}
    for model in admitted:
        assert ACCOUNT_FIELDS.isdisjoint(_property_names(model.model_json_schema())), model.__name__
    # le détecteur voit bien ces champs là où ils existent
    assert _property_names(RealUnlockDocument.model_json_schema()) >= {"expected_login", "expected_server"}


def _keys_and_texts(node: object) -> tuple[set[str], set[str]]:
    if isinstance(node, dict):
        parts = [_keys_and_texts(value) for value in node.values()]
        return set(node).union(*(k for k, _ in parts)), set().union(*(t for _, t in parts))
    if isinstance(node, list):
        parts = [_keys_and_texts(value) for value in node]
        return set().union(*(k for k, _ in parts)), set().union(*(t for _, t in parts))
    return set(), {node} if isinstance(node, str) else set()


def registered_bodies(tmp_path: Path) -> list[dict[str, Any]]:
    """Corps réellement écrits par les deux registres, pour un mandat et un budget signés."""
    owner = Ed25519PrivateKey.generate()
    keys = {"owner-2026": owner.public_key()}
    budget = GlobalLossBudget(
        budget_id="global-demo", version=1, issued_at=NOW - timedelta(hours=2), valid_from=NOW, total_usd=Decimal(100)
    )
    mandate_registry(tmp_path / "m.jsonl").register(
        seal(mandate(), owner, "owner-2026", NOW - timedelta(hours=1)), keys, now=NOW
    )
    global_budget_registry(tmp_path / "b.jsonl").register(
        seal(budget, owner, "owner-2026", NOW - timedelta(hours=1)), keys, now=NOW
    )
    return [dict(record.body) for name in ("m", "b") for record in ChainedLog(tmp_path / f"{name}.jsonl").read()]


def test_the_registry_view_admits_exactly_the_keys_of_the_contracts(tmp_path: Path) -> None:
    """Un champ ajouté à ``Mandate``, ``GlobalLossBudget`` ou ``SignedEnvelope`` exige une migration de la vue, sinon
    l'interface déclarerait la chaîne non démontrée."""
    bodies = registered_bodies(tmp_path)
    assert {body["doc_type"] for body in bodies} == set(r.UI_REGISTRY_DOC_TYPES)
    expected = set().union(*(set(body) for body in bodies))
    for model in (SignedEnvelope, Mandate, GlobalLossBudget):
        expected |= _property_names(model.model_json_schema())
    assert set(r.UI_REGISTRY_KEYS) == expected
    assert len(r.UI_REGISTRY_KEYS) == len(expected)
    assert ACCOUNT_FIELDS.isdisjoint(r.UI_REGISTRY_KEYS)
    assert set(r.UI_REGISTRY_STREAMS) == {c.stream for c in CATEGORIES.values() if c.table == "document_registry"}


def test_a_registered_document_passes_the_text_rule_of_the_view(tmp_path: Path) -> None:
    for body in registered_bodies(tmp_path):
        keys, texts = _keys_and_texts(body)
        assert keys <= set(r.UI_REGISTRY_KEYS)
        assert texts
        assert not [t for t in texts if re.search(r"\s", t) or len(t) > r.UI_REGISTRY_TEXT_MAX]


def test_only_two_streams_write_the_registry(tmp_path: Path) -> None:
    streams = {c.stream for c in CATEGORIES.values() if c.table == "document_registry"}
    assert streams == {"control.mandates", "control.global-budgets"}
    assert mandate_registry(tmp_path / "m.jsonl")._type is Mandate
    assert global_budget_registry(tmp_path / "b.jsonl")._type is GlobalLossBudget
    # Tout nouveau module qui nomme la table doit être relu : écrit-il un document que ``tia_ui`` ne doit pas lire ?
    naming = {p.relative_to(SRC).as_posix() for p in SRC.rglob("*.py") if "document_registry" in p.read_text("utf-8")}
    assert {name for name in naming if "/migrations/" not in name} == {
        "api/governance.py",
        "api/read.py",
        "api/schemas.py",
        "cli/app.py",
        "cli/db.py",
        "runtime/simulated_stores.py",
        "runtime/xm_stores.py",  # le service XM y lit les mandats, comme le service simulé
        "storage/db/roles.py",
        "storage/db/streams.py",
        "storage/db/truth.py",
    }


def test_a_real_unlock_document_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    """Même si un appelant contourne le typage, le registre refuse le document avant toute écriture."""
    owner = Ed25519PrivateKey.generate()
    unlock = RealUnlockDocument(
        document_id=uuid4(),
        issued_at=NOW - timedelta(hours=2),
        account_ref="xm-real-test",
        expected_login=12345678,
        expected_server="Fictif-Serveur",
        valid_from=NOW - timedelta(hours=1),
        valid_until=NOW + timedelta(days=1),
        mandate_id="m1-real",
        mandate_version=1,
        acknowledgement=(
            "Je déverrouille moi-même le trading réel sur ce compte, à mes risques, dans la fenêtre indiquée."
        ),
    )
    path = tmp_path / "registry.jsonl"
    registry = cast(Any, DocumentRegistry)(
        path,
        RealUnlockDocument,
        id_of=lambda document: document.mandate_id,
        is_tightening=lambda _old, _new: False,
        increase_delay=timedelta(hours=24),
    )
    envelope = seal(unlock, owner, "owner-2026", NOW - timedelta(hours=1))
    with pytest.raises(RealTradingLockedError):
        registry.register(envelope, {"owner-2026": owner.public_key()}, now=NOW)
    assert ChainedLog(path).read() == []
