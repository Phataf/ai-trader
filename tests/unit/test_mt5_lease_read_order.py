"""Ordre des lectures du contrôle de bail avant ``order_send`` (risque A, correctif du jeton de 5d01e6b).

La preuve se lit d'abord, l'heure ensuite, sur une seule horloge monotone : ainsi ``proven_at <= now``, et un battement
réussi entre les deux lectures ne fait pas refuser un envoi à tort. Un battement réussi après la lecture de la preuve
ne compte pas pour cet envoi : au pire, l'envoi est refusé à 20 s, jamais admis à tort.
"""

from __future__ import annotations

import inspect
import time
from typing import cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine

from tests.mt5_support import TickingTime
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.lease_window import lease_fresh_at
from traderia.storage.db.budget import ConnectorLease

pytestmark = pytest.mark.unit


class RenewedOnRead:
    """Preuve renouvelée par un battement à l'instant où on la lit : elle vaut l'heure courante de l'horloge."""

    def __init__(self, clock: TickingTime) -> None:
        self.clock = clock
        self.reads: list[str] = []

    def proven_at(self) -> float | None:
        self.reads.append("proof")
        return self.clock.monotonic()


def test_a_proof_renewed_during_the_check_is_not_refused() -> None:
    clock = TickingTime()
    proof = RenewedOnRead(clock)

    def now() -> float:
        proof.reads.append("now")
        return clock.monotonic()

    assert lease_fresh_at(proof, now) is True
    assert proof.reads == ["proof", "now"]  # la preuve d'abord, l'heure ensuite


def test_the_proof_read_first_is_the_one_that_counts() -> None:
    """Un battement réussi après la lecture de la preuve ne sauve pas l'envoi : refus à 20 s, jamais un envoi à tort."""
    stale = 1000.0

    class Renewed:
        def __init__(self) -> None:
            self.at = stale

        def proven_at(self) -> float | None:
            return self.at

    proof = Renewed()

    def now() -> float:
        proof.at = stale + 25.0  # battement réussi après la lecture de la preuve
        return stale + 25.0

    assert lease_fresh_at(proof, now) is False


def test_the_lease_and_the_connector_read_the_same_monotonic_clock_by_default() -> None:
    """« Preuve, puis heure » ne garantit ``proven_at <= now`` que sur une seule horloge : ``time.monotonic``."""
    lease = ConnectorLease(cast(Engine, object()), "terminal-a", "xm-demo-a", uuid4())
    assert lease.monotonic is time.monotonic
    assert inspect.signature(Mt5Broker).parameters["monotonic"].default is time.monotonic
