"""Registre des sources : vérification hors ligne, refus d'une source payante ou sans preuve de droits, CLI."""

from __future__ import annotations

import socket
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from pydantic import ValidationError
from typer.testing import CliRunner

from traderia.cli import app as cli
from traderia.config import ConfigError
from traderia.core.contracts.sources import ALL_USES
from traderia.sources.registry import ACTIVE_REFUSAL, SourceRegistry, check, load_registry

EXAMPLE = Path("config/sources/registry.example.yaml")
TODAY = date(2026, 12, 8)
PROVEN = {
    "automated_collection": True,
    "storage": True,
    "evidence": "conditions d'utilisation, article 3",
    "terms_url": "https://example.org/terms",
    "reviewed_on": "2026-12-08",
}
runner = CliRunner()


def _data() -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))
    return data


def _registry(data: dict[str, Any]) -> SourceRegistry:
    return SourceRegistry.model_validate(data)


def _activate(data: dict[str, Any], index: int = 0, **changes: Any) -> dict[str, Any]:
    data["sources"][index].update({"status": "ACTIVE", "rights": dict(PROVEN), **changes})
    return data


def _refusals(registry: SourceRegistry) -> list[str]:
    return [f.message for f in check(registry, TODAY) if f.level == "refus"]


def test_the_example_registers_only_free_candidates_without_any_right() -> None:
    registry = load_registry(EXAMPLE)
    assert {d.source_id for d in registry.sources} == {"sec-edgar", "cftc-cot", "fred", "dbnomics", "ecb-press-rss"}
    for d in registry.sources:
        assert d.status == "CANDIDATE" and d.billing == "FREE" and d.cost_monthly_usd == 0
        assert d.quota_per_day is not None
        assert not any(d.rights.model_dump(include={"storage", "algorithmic_use", "trading_decision"}).values())
    assert _refusals(registry) == []


def test_the_example_holds_no_secret_and_no_contact() -> None:
    text = EXAMPLE.read_text(encoding="utf-8")
    assert "@" not in text  # aucun courriel, pas même le contact du User-Agent de la SEC
    assert "api_key" not in text.lower() and "password" not in text.lower()


def test_an_active_paid_source_is_refused() -> None:
    data = _activate(_data(), billing="SUBSCRIPTION", cost_monthly_usd="10")
    assert any("payante" in m for m in _refusals(_registry(data)))


def test_an_active_source_of_unknown_billing_is_refused() -> None:
    data = _activate(_data(), billing="UNKNOWN")
    assert any("payante" in m for m in _refusals(_registry(data)))


@pytest.mark.parametrize("missing", ["evidence", "reviewed_on"])
def test_an_active_source_needs_written_proof_of_its_rights(missing: str) -> None:
    data = _activate(_data())
    data["sources"][0]["rights"][missing] = "" if missing == "evidence" else None
    with pytest.raises(ValidationError, match="preuve"):
        _registry(data)


def test_an_active_source_is_refused_until_an_owner_decision_can_be_referenced() -> None:
    data = _activate(_data())
    assert _refusals(_registry(data)) == ["sec-edgar : " + ACTIVE_REFUSAL]


def test_old_terms_are_flagged() -> None:
    data = _activate(_data())
    data["sources"][0]["rights"]["reviewed_on"] = "2026-01-02"
    warnings = [f.message for f in check(_registry(data), TODAY) if f.level == "avertissement"]
    assert any("à relire" in m for m in warnings)


def test_an_active_source_without_daily_quota_is_flagged() -> None:
    data = _activate(_data(), quota_per_day=None)
    warnings = [f.message for f in check(_registry(data), TODAY) if f.level == "avertissement"]
    assert any("quota" in m for m in warnings)


def test_duplicate_ids_and_unknown_fallbacks_are_refused_at_load(tmp_path: Path) -> None:
    duplicate = _data()
    duplicate["sources"].append(dict(duplicate["sources"][0]))
    orphan = _data()
    orphan["sources"] = [s for s in orphan["sources"] if s["source_id"] != "dbnomics"]
    for data in (duplicate, orphan):
        path = tmp_path / "registry.yaml"
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        with pytest.raises(ConfigError):
            load_registry(path)


def test_cli_lists_and_checks_the_example() -> None:
    checked = runner.invoke(cli.app, ["sources", "check", "--registry", str(EXAMPLE)])
    assert "licence non vérifiée" in checked.output
    assert checked.exit_code == 0, checked.output
    assert "cohérent" in checked.output
    listed = runner.invoke(cli.app, ["sources", "list", "--registry", str(EXAMPLE)])
    assert listed.exit_code == 0 and "fred [CANDIDATE, API, FREE]" in listed.output
    assert "aucun droit établi" in listed.output


def test_cli_check_fails_on_a_refusal(tmp_path: Path) -> None:
    path = tmp_path / "registry.yaml"
    path.write_text(yaml.safe_dump(_activate(_data(), billing="UNKNOWN")), encoding="utf-8")
    result = runner.invoke(cli.app, ["sources", "check", "--registry", str(path)])
    assert result.exit_code == 1 and "payante" in result.output


def test_cli_check_refuses_an_invalid_file(tmp_path: Path) -> None:
    path = tmp_path / "registry.yaml"
    path.write_text("registry_version: 2\nsources: []\n", encoding="utf-8")
    assert runner.invoke(cli.app, ["sources", "check", "--registry", str(path)]).exit_code == 1


def test_missing_terms_and_rights_are_reported_never_filled() -> None:
    registry = load_registry(EXAMPLE)
    messages = [f.message for f in check(registry, TODAY)]
    for d in registry.sources:
        assert d.rights.terms_url is None
        assert f"{d.source_id} : URL des conditions d'utilisation non renseignée" in messages
        assert f"{d.source_id} : aucun droit établi, aucune contribution à une décision" in messages
    assert load_registry(EXAMPLE) == registry  # la vérification ne modifie rien


def test_the_example_names_where_to_read_each_source_terms() -> None:
    text = EXAMPLE.read_text(encoding="utf-8")
    for d in load_registry(EXAMPLE).sources:
        before = text.split(f"- source_id: {d.source_id}")[0].rstrip().splitlines()
        comments: list[str] = []
        for line in reversed(before):
            if not line.lstrip().startswith("#"):
                break
            comments.insert(0, line.strip())
        assert comments and comments[0].startswith("# Conditions :"), d.source_id


def test_the_cli_builds_no_network_client(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("aucun accès réseau depuis traderia sources")

    monkeypatch.setattr(httpx.Client, "__init__", refuse)
    monkeypatch.setattr(httpx.AsyncClient, "__init__", refuse)
    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    for command in ("list", "check"):
        result = runner.invoke(cli.app, ["sources", command, "--registry", str(EXAMPLE)])
        assert result.exit_code == 0, result.output
        assert result.exception is None


@pytest.mark.parametrize("licence", ["PUBLIC", "PERSONAL", "INTERNAL_COMMERCIAL", "ENTERPRISE"])
def test_the_declared_licence_grants_no_right_and_activates_nothing(licence: str) -> None:
    data = _data()
    data["sources"][0]["licence_kind"] = licence
    registry = _registry(data)
    source = registry.sources[0]
    assert source.status == "CANDIDATE"
    assert not any(source.rights.allows(use) for use in ALL_USES)
    messages = [f.message for f in check(registry, TODAY)]
    assert any("sec-edgar : licence non vérifiée" in m for m in messages)
    assert "sec-edgar : aucun droit établi, aucune contribution à une décision" in messages


def test_the_example_marks_every_licence_as_declarative() -> None:
    lines = EXAMPLE.read_text(encoding="utf-8").splitlines()
    licence_lines = [line for line in lines if line.strip().startswith("licence_kind:")]
    assert len(licence_lines) == len(load_registry(EXAMPLE).sources)
    assert all("non vérifié" in line for line in licence_lines)
