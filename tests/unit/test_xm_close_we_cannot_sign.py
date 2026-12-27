"""Une fermeture que le programme ne sait pas signer n'accuse jamais la base (ADR 0058, § 8).

Suite de ``test_xm_refused_base_counts``, sur le même banc. Un refus du courtier y est un essai abouti : chaque passage
se finit, et la durée d'une coupure repart de zéro. Ici, aucun passage ne se finit, donc rien ne la remet à zéro : seule
la règle « la passerelle est fermée » empêche de compter. Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest
from structlog.testing import capture_logs

from tests.unit.test_xm_recovery_fake_broker import ENOUGH, Program, SignedInBase, World, world
from tests.unit.test_xm_refused_base_counts import QUARTER, SOME
from traderia.control_service.base_outage import LIMIT
from traderia.control_service.exit_alerts import WaitCause
from traderia.core.ports import BrokerError
from traderia.core.signing import SignatureError

pytestmark = pytest.mark.unit
__all__ = ["world"]  # le montage du banc


def key_lost(world: World, patch: pytest.MonkeyPatch) -> None:
    del world

    def refused(*_args: object, **_kwargs: object) -> None:
        raise SignatureError("clé inconnue")

    patch.setattr(SignedInBase, "put", refused)


def symbol_not_described(world: World, patch: pytest.MonkeyPatch) -> None:
    """Le terminal répond, sauf pour les caractéristiques du symbole : la fermeture ne se prépare pas."""

    def refused(*_args: object, **_kwargs: object) -> None:
        raise BrokerError("caractéristiques refusées")

    patch.setattr(world.broker, "symbol_info", refused)


@pytest.mark.parametrize("fail", [key_lost, symbol_not_described], ids=["cle", "caracteristiques"])
def test_a_close_we_cannot_sign_never_counts_as_a_cut_base(
    world: World, monkeypatch: pytest.MonkeyPatch, fail: Callable[[World, pytest.MonkeyPatch], None]
) -> None:
    """La base répond et la passerelle est ouverte. L'alerte des 60 secondes nomme la fermeture, qui attend encore après
    15 minutes. La règle des coupures se tait : elle fermerait tout pour une panne qui ne vient pas de la base."""
    ticket, program = world.hold(), Program(world)
    with monkeypatch.context() as meanwhile, capture_logs() as logs:
        fail(world, meanwhile)
        assert program.run(SOME)
        since = world.clock.now()
        for _ in range(QUARTER + SOME):
            assert program.run(1)
            assert program.gateway.exits_open and not program.loop.view.exits_examined
    overdue = [log for log in logs if log["event"] == "exit_alert.overdue"]
    assert len(overdue) > 1
    assert {(log["position_ticket"], log["cause"]) for log in overdue} == {(ticket, WaitCause.OTHER.value)}
    assert {log["event"] for log in logs if str(log["event"]).startswith("base_outage.")} == set()
    assert world.clock.now() - since > LIMIT and not world.base_lost
    assert world.held() == {ticket} and world.requests == []
    assert program.run(ENOUGH)
    assert world.closes() == {ticket: 1} and world.held() == frozenset()
