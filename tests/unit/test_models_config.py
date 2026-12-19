"""Exemples de configuration de la passerelle de modèles et commandes ``traderia models`` (ADR 0037) : registre et
budgets conformes aux contrats, aucun secret, passerelle constructible, vérification hors ligne."""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from tests.factories import NOW
from tests.unit.test_models_gateway import OPEN_TEST_GATE
from traderia.cli import app as cli
from traderia.core.contracts.models import SECRET_PATTERNS
from traderia.core.ports import FixedClock, InMemorySecretStore
from traderia.models_gateway import (
    InMemoryBudgetLedger,
    InMemoryCallSink,
    InMemoryCostSink,
    InMemoryResponseArchive,
    ModelGateway,
    OutputSchemaRegistry,
)
from traderia.models_gateway.caps import load_authorization
from traderia.models_gateway.config import check, load_budget_policy, load_registry
from traderia.models_gateway.providers.fake import FakeProvider

pytestmark = pytest.mark.unit

CONFIG = Path(__file__).resolve().parents[2] / "config" / "models"
REGISTRY = CONFIG / "registry.example.yaml"
BUDGET = CONFIG / "budget.example.yaml"
AUTHORIZATION = CONFIG / "authorization.yaml"
runner = CliRunner()


def test_example_registry_and_budget_are_valid_and_coherent() -> None:
    registry = load_registry(REGISTRY)
    policy = load_budget_policy(BUDGET)
    assert not [f for f in check(registry, policy) if f.level == "refus"]
    assert registry.active_for("TRADE_DECISION") is not None
    for entry in registry.entries:
        if entry.sends_data_off_host:
            assert entry.secret_ref is not None and entry.price_output_per_mtok_usd > 0
            assert not {"ACCOUNT_STATE", "OWNER_CONVERSATION"} & set(entry.allowed_data_classes)


@pytest.mark.parametrize("path", [REGISTRY, BUDGET], ids=lambda p: p.name)
def test_examples_hold_no_secret(path: Path) -> None:
    text = path.read_text(encoding="utf-8")
    assert not [p.pattern for p in SECRET_PATTERNS if p.search(text)]
    data = yaml.safe_load(text)
    keys = re.findall(r"^\s*-?\s*([a-z_]+):", text, flags=re.MULTILINE)
    assert not {"api_key", "key", "password", "token"} & set(keys)
    assert data


def test_gateway_starts_on_the_example_registry() -> None:
    gateway = ModelGateway(
        registry=load_registry(REGISTRY),
        ledger=InMemoryBudgetLedger(load_budget_policy(BUDGET), load_authorization(AUTHORIZATION)),
        adapters={"anthropic": FakeProvider(), "local": FakeProvider()},
        secrets=InMemorySecretStore(),
        schemas=OutputSchemaRegistry(),
        clock=FixedClock(NOW),
        call_sink=InMemoryCallSink(),
        cost_sink=InMemoryCostSink(),
        archive=InMemoryResponseArchive(),
        per_request_max_usd=Decimal("0.5"),
        spend_gate=OPEN_TEST_GATE,
    )
    assert gateway is not None


def test_cli_check_and_list_examples() -> None:
    result = runner.invoke(cli.app, ["models", "check", "--registry", str(REGISTRY), "--budget", str(BUDGET)])
    assert result.exit_code == 0, result.output
    assert "cohérents" in result.output
    listed = runner.invoke(cli.app, ["models", "list", "--registry", str(REGISTRY)])
    assert listed.exit_code == 0 and "anthropic/claude-sonnet-5-5 [ACTIVE, distant]" in listed.output


def test_cli_check_refuses_an_unpriced_remote_model(tmp_path: Path) -> None:
    data = yaml.safe_load(REGISTRY.read_text(encoding="utf-8"))
    data["entries"][0]["price_output_per_mtok_usd"] = "0"
    data["entries"][0]["price_input_per_mtok_usd"] = "0"
    bad = tmp_path / "registry.yaml"
    bad.write_text(yaml.safe_dump(data), encoding="utf-8")
    result = runner.invoke(cli.app, ["models", "check", "--registry", str(bad), "--budget", str(BUDGET)])
    assert result.exit_code == 1 and "sans prix" in result.output


def test_cli_check_refuses_an_invalid_file(tmp_path: Path) -> None:
    bad = tmp_path / "registry.yaml"
    bad.write_text("registry_version: 1\nentries: []\n", encoding="utf-8")
    result = runner.invoke(cli.app, ["models", "check", "--registry", str(bad), "--budget", str(BUDGET)])
    assert result.exit_code == 1
