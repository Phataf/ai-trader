"""Fenêtre d'envoi sous bail prouvé (risque A, lot A1).

Un successeur ne peut reprendre le bail qu'après 30 s sans battement (``LEASE_STALE_SECONDS``, horloge de la base).
Un envoi n'est admis que si la dernière preuve locale du bail a moins de 20 s : 10 s de marge pour l'écart entre les
horloges et le délai de la base. Une preuve absente n'est jamais « fraîche ».
"""

from __future__ import annotations

import pytest

from traderia.mt5.lease_window import LEASE_SEND_WINDOW_SECONDS, lease_fresh

pytestmark = pytest.mark.unit


class Proof:
    def __init__(self, at: float | None) -> None:
        self.at = at

    def proven_at(self) -> float | None:
        return self.at


def test_the_window_is_twenty_seconds() -> None:
    assert LEASE_SEND_WINDOW_SECONDS == 20.0


@pytest.mark.parametrize(
    ("age", "fresh"),
    [(0.0, True), (5.0, True), (19.999, True), (20.0, False), (25.0, False), (3600.0, False)],
)
def test_a_proof_is_fresh_strictly_under_twenty_seconds(age: float, fresh: bool) -> None:
    assert lease_fresh(Proof(1000.0), 1000.0 + age) is fresh


def test_no_lease_or_no_proof_is_never_fresh() -> None:
    assert lease_fresh(None, 1000.0) is False
    assert lease_fresh(Proof(None), 1000.0) is False


def test_a_proof_from_the_future_is_not_trusted() -> None:
    """Une horloge qui recule n'arrive pas avec une même horloge monotone : si elle arrive, rien n'est prouvé."""
    assert lease_fresh(Proof(1000.0), 999.0) is False
