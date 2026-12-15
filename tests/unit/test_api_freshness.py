"""Seuil de fraîcheur de la photographie du compte (hypothèse nommée ``H-UI-SNAPSHOT-STALE``, réglable).

Le seuil vient de ``config/ui/freshness.yaml`` ; sa valeur livrée, 300 s, est une hypothèse inscrite au registre
``docs/runbook/xm-facts.md``. Un fichier illisible ou hors bornes refuse le démarrage de l'API ; une photographie plus
ancienne que le seuil reste affichée, marquée périmée, et un montant absent n'est jamais rendu comme zéro.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.unit.test_api_read import NOW, FakeRepository, _snapshot
from traderia.api import freshness as f
from traderia.api.accounts import DeclaredAccounts
from traderia.api.app import API_PREFIX, create_app
from traderia.api.schemas import Availability
from traderia.api.views import Assembler, Freshness
from traderia.config.loading import ConfigError
from traderia.core.ports import FixedClock

ROOT = Path(__file__).resolve().parents[2]


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "freshness.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_hypothesis_is_named_and_shipped_at_300_seconds() -> None:
    assert f.HYPOTHESIS == "H-UI-SNAPSHOT-STALE"
    assert f.DEFAULT_SNAPSHOT_STALE_SECONDS == 300
    assert Freshness().snapshot_stale_after_seconds == f.DEFAULT_SNAPSHOT_STALE_SECONDS
    shipped = ROOT / f.DEFAULT_FRESHNESS_PATH
    assert f.load_snapshot_stale_seconds(shipped) == 300
    assert f.HYPOTHESIS in shipped.read_text(encoding="utf-8")


def test_the_hypothesis_is_in_the_register() -> None:
    register = (ROOT / "docs/runbook/xm-facts.md").read_text(encoding="utf-8")
    rows = [line for line in register.splitlines() if line.startswith(f"| {f.HYPOTHESIS} |")]
    assert len(rows) == 1
    assert "config/ui/freshness.yaml" in rows[0]


def test_a_missing_file_keeps_the_named_default(tmp_path: Path) -> None:
    assert f.load_snapshot_stale_seconds(tmp_path / "absent.yaml") == 300


@pytest.mark.parametrize("seconds", [f.MIN_SNAPSHOT_STALE_SECONDS, 600, f.MAX_SNAPSHOT_STALE_SECONDS])
def test_the_threshold_is_adjustable_within_its_bounds(tmp_path: Path, seconds: int) -> None:
    assert f.load_snapshot_stale_seconds(write(tmp_path, f"snapshot_stale_after_seconds: {seconds}\n")) == seconds


@pytest.mark.parametrize(
    "text",
    [
        "snapshot_stale_after_seconds: 0\n",
        "snapshot_stale_after_seconds: -300\n",
        f"snapshot_stale_after_seconds: {f.MIN_SNAPSHOT_STALE_SECONDS - 1}\n",
        f"snapshot_stale_after_seconds: {f.MAX_SNAPSHOT_STALE_SECONDS + 1}\n",
        "snapshot_stale_after_seconds: true\n",
        "snapshot_stale_after_seconds: '300'\n",
        "snapshot_stale_after_seconds: 300.5\n",
        "snapshot_stale_after_seconds:\n",
        "{}\n",
        "- 300\n",
        "snapshot_stale_after_seconds: 300\nservice_stale_after_seconds: 120\n",
        "snapshot_stale_after_seconds: 300\nsnapshot_stale_after_seconds: 600\n",
    ],
    ids=[
        "zero",
        "negative",
        "below-min",
        "above-max",
        "bool",
        "string",
        "float",
        "null",
        "empty",
        "list",
        "unknown-key",
        "duplicate",
    ],
)
def test_an_invalid_file_refuses_to_start(tmp_path: Path, text: str) -> None:
    with pytest.raises(ConfigError):
        f.load_snapshot_stale_seconds(write(tmp_path, text))


def _accounts(seconds: int, *, age: timedelta, **changes: object) -> Assembler:
    repo = FakeRepository(snapshots=[_snapshot("xm-demo-a", age=age, **changes)])
    return Assembler(
        repo,
        FixedClock(NOW),
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
        freshness=Freshness(snapshot_stale_after_seconds=seconds),
    )


@pytest.mark.parametrize(
    ("seconds", "age", "expected"),
    [
        (300, 299, Availability.AVAILABLE),
        (300, 301, Availability.STALE),
        (600, 400, Availability.AVAILABLE),
        (600, 601, Availability.STALE),
        (60, 61, Availability.STALE),
    ],
)
def test_the_configured_threshold_decides_staleness(seconds: int, age: int, expected: Availability) -> None:
    response = _accounts(seconds, age=timedelta(seconds=age)).accounts()
    assert response.stale_after_seconds == seconds  # l'interface affiche le seuil appliqué, pas une constante
    (account,) = response.accounts
    assert account.snapshot.availability is expected
    assert account.snapshot.age_seconds == age


def test_a_stale_balance_keeps_its_value_and_its_origin() -> None:
    (account,) = _accounts(300, age=timedelta(hours=3)).accounts().accounts
    assert account.snapshot.availability is Availability.STALE
    assert account.snapshot.balance == "100.00"
    assert account.snapshot.source.data_origin is not None
    assert account.snapshot.source.data_origin.value == "SIMULATED"


@pytest.mark.parametrize("missing", ["balance", "equity", "margin", "free_margin"])
def test_a_stale_snapshot_with_a_missing_amount_is_unknown_never_zero(missing: str) -> None:
    (account,) = _accounts(300, age=timedelta(hours=3), **{missing: None}).accounts().accounts
    assert account.snapshot.availability is Availability.UNKNOWN
    assert getattr(account.snapshot, missing) is None
    assert "0" not in {account.snapshot.balance, account.snapshot.equity}


# --- premier solde sécurisé, hors ligne : de la ligne de la vue à la réponse HTTP lue par l'interface -------------


def test_the_first_balance_travels_to_the_interface_with_its_origin_and_threshold() -> None:
    """Ligne de ``tia.account_snapshot_latest`` (provenance ``SIMULATED``, aucune lecture réelle) -> assembleur au
    seuil configuré -> réponse HTTP : montant exact en texte, provenance, âge, seuil appliqué ; aucun identifiant."""
    app = create_app(_accounts(600, age=timedelta(seconds=900)))
    body = TestClient(app, base_url="http://127.0.0.1:8765").get(f"{API_PREFIX}/accounts").json()
    assert body["stale_after_seconds"] == 600
    (account,) = body["accounts"]
    snapshot = account["snapshot"]
    assert snapshot["availability"] == "STALE"
    assert snapshot["age_seconds"] == 900
    assert snapshot["balance"] == "100.00"
    assert snapshot["source"] == {"name": "tia.account_snapshot_latest", "data_origin": "SIMULATED"}
    for forbidden in ('"login"', '"server"', '"password"', '"leverage"', '"account_number"'):
        assert forbidden not in str(body).replace("'", '"')
