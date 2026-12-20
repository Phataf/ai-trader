"""D11, ``balance_read`` (arbitrages du propriétaire du 17/12 à 23:51 et du 18/12 à 07:10) : le lanceur dit si le solde
a été lu et validé, à partir du résultat d'``account_info`` déjà obtenu au palier compte, sans nouvel appel MT5 et sans
jamais divulguer le montant.

- ``balance_read`` est vrai seulement si le palier compte est passé et si le solde de ce même résultat est un nombre
  (entier ou flottant, jamais un booléen ni un texte), fini, positif ou nul. Sinon, il est faux : ce n'est pas un motif
  d'arrêt de plus, et les codes de la grille v3 ne changent pas.
- Trois résultats distincts, dans le rapport de réussite comme dans celui d'un refus : ``attached`` (``initialize`` a
  rendu ``True``), ``account_checked`` (palier compte passé : identité, mode, devise, levier, marges), ``balance_read``.
- Le montant n'apparaît nulle part : un solde témoin est cherché dans le rapport, la console et les journaux.

Module simulé ; aucun terminal, aucune connexion.
"""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.fake_broker_support import FX
from tests.unit.test_mt5_observation import Bench
from tests.unit.test_mt5_observation_launch import Launch
from traderia.core.contracts.enums import Side
from traderia.mt5.observation import ObservationStoppedError, Progress

pytestmark = pytest.mark.unit

SENTINEL = 73519.86
"""Solde témoin : aucune de ses écritures ne doit sortir."""
SENTINEL_TEXTS = ("73519", "7351986", "73 519", "73,519", "73.519")

THREE = ("attached", "account_checked", "balance_read")

LAUNCHER_SEQUENCE = [
    "initialize",
    "terminal_info",
    "account_info",
    "positions_get",
    "orders_get",
    "shutdown",
]


@pytest.fixture
def launch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Launch:
    return Launch(tmp_path, monkeypatch, capsys)


def _three(report: dict[str, Any]) -> tuple[object, ...]:
    return tuple(report[key] for key in THREE)


def _no_amount(launch: Launch, report: dict[str, Any], output: str) -> None:
    everywhere = output + json.dumps(report) + repr(launch.logs)
    for text in SENTINEL_TEXTS:
        assert text not in everywhere, text


# --- l'objet de progression


def test_nothing_is_true_before_the_opening() -> None:
    assert Bench().observation.progress == Progress(attached=False, account_checked=False, balance_read=False)


def test_the_progress_holds_three_booleans_and_no_amount() -> None:
    bench = Bench()
    bench.module.account_override.update(balance=SENTINEL)
    bench.observation.open()
    bench.observation.close()
    progress = bench.observation.progress
    assert progress == Progress(attached=True, account_checked=True, balance_read=True)
    assert all(type(getattr(progress, key)) is bool for key in THREE)
    for text in SENTINEL_TEXTS:
        assert text not in repr(progress)


# --- cas nominal : vrai, sans nouvel appel


def test_the_launcher_reports_the_three_results(launch: Launch) -> None:
    launch.bench.module.account_override.update(balance=SENTINEL)
    code, report, output = launch.run()
    assert code == 0 and report["result"] == "observé"
    assert _three(report) == (True, True, True)
    _no_amount(launch, report, output)


def test_balance_read_makes_no_new_mt5_call(launch: Launch) -> None:
    """Le double compte les appels : un seul ``account_info``, et la séquence du lanceur est celle d'avant."""
    launch.bench.module.account_override.update(balance=SENTINEL)
    launch.run()
    calls = launch.bench.module.calls
    assert calls.count("account_info") == 1
    assert calls == LAUNCHER_SEQUENCE


@pytest.mark.parametrize("balance", [0, 0.0, 100, SENTINEL], ids=["zero-int", "zero", "int", "float"])
def test_a_finite_non_negative_number_is_read(launch: Launch, balance: object) -> None:
    launch.bench.module.account_override.update(balance=balance)
    code, report, output = launch.run()
    assert code == 0 and _three(report) == (True, True, True)
    _no_amount(launch, report, output)


# --- faux : le solde est dans le résultat, mais ne passe pas la validation


@pytest.mark.parametrize(
    "balance",
    [float("nan"), float("inf"), float("-inf"), -0.01, -SENTINEL, True, False, "100.0", Decimal(100)],
    ids=["nan", "inf", "-inf", "negative", "negative-sentinel", "true", "false", "text", "decimal"],
)
def test_an_invalid_balance_is_not_read_and_stops_nothing(launch: Launch, balance: object) -> None:
    """Pas de nouveau motif d'arrêt : le palier compte et la suite se déroulent comme avant ; seul ``balance_read`` est
    faux. Aucun appel de plus."""
    launch.bench.module.account_override.update(balance=balance)
    code, report, output = launch.run()
    assert code == 0 and report["result"] == "observé"
    assert _three(report) == (True, True, False)
    assert launch.bench.module.calls == LAUNCHER_SEQUENCE
    _no_amount(launch, report, output)


def test_a_missing_balance_is_not_read(launch: Launch) -> None:
    """Le résultat sans solde ne se lit pas (panne imprévue, comme avant) : le compte n'est pas contrôlé non plus."""
    launch.bench.module.account_gone = frozenset({"balance"})
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["UNEXPECTED_FAILURE"]
    assert _three(report) == (True, False, False)
    assert launch.bench.module.calls.count("account_info") == 1


# --- trois résultats distincts dans un refus


def test_an_account_refusal_reads_no_balance(launch: Launch) -> None:
    """Le solde témoin est dans le résultat, mais le palier compte refuse : rien n'est lu ni validé."""
    launch.bench.module.account_override.update(balance=SENTINEL, leverage=1000)
    code, report, output = launch.run()
    assert code == 1 and report["palier"] == "compte"
    assert report["reasons"] == ["ACCOUNT_LEVERAGE_MISMATCH"]
    assert _three(report) == (True, False, False)
    _no_amount(launch, report, output)


def test_a_refusal_after_the_account_keeps_what_was_read(launch: Launch) -> None:
    launch.bench.module.account_override.update(balance=SENTINEL)
    launch.bench.module.broker.inject_position(symbol=FX, side=Side.BUY, volume=Decimal("0.01"))
    code, report, output = launch.run()
    assert code == 1 and report["palier"] == "engagements"
    assert _three(report) == (True, True, True)
    _no_amount(launch, report, output)


def test_a_terminal_refusal_is_attached_only(launch: Launch) -> None:
    launch.bench.module.terminal.update(connected=False)
    code, report, _ = launch.run()
    assert code == 1 and report["palier"] == "terminal"
    assert _three(report) == (True, False, False)
    assert "account_info" not in launch.bench.module.calls


def test_a_failed_attachment_is_three_times_false(launch: Launch) -> None:
    launch.bench.module.refuse_initialize(-10005)
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["ATTACH_FAILED"]
    assert _three(report) == (False, False, False)


def test_a_refusal_before_the_attachment_is_three_times_false(launch: Launch) -> None:
    launch.bench.machine.ports = (22345,)
    code, report, _ = launch.run()
    assert code == 1 and report["palier"] == "poste"
    assert _three(report) == (False, False, False)
    assert "initialize" not in launch.bench.module.calls


def test_a_configuration_refusal_is_three_times_false(launch: Launch) -> None:
    launch.accounts.write_text("accounts: []\n", encoding="utf-8")
    code, report, _ = launch.run()
    assert code == 1 and report["reasons"] == ["ACCOUNT_A_NOT_CONFIGURED"]
    assert _three(report) == (False, False, False)


# --- seulement au rattachement


def test_a_later_look_does_not_change_the_attachment_results() -> None:
    """Le contrôle d'un lot relit le compte ; la progression reste celle du rattachement, même si le lot échoue."""
    bench = Bench()
    bench.observation.open()
    with pytest.raises(ObservationStoppedError):
        bench.observation.batch(lambda _: bench.module.account_override.update(balance=float("nan"), leverage=1000))
    assert bench.observation.progress == Progress(attached=True, account_checked=True, balance_read=True)
