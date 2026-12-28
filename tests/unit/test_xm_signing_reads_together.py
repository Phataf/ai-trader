"""Le service XM assemblé signe une nouvelle fermeture après **une seule** lecture des précédentes.

Le courtier factice refuse chaque fermeture : il y en a une de plus à relire à chaque essai. Lues une par une sur une
autre connexion, elles laisseraient la transaction qui signe sans instruction, et la base la coupe au bout de 60
secondes. L'émetteur sait lire en une fois ; ceci prouve que l'assemblage lui donne un journal qui le sait aussi.
Résultat ``SIMULATED``, qui ne mesure aucune durée."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from tests.unit.test_xm_assembly import PASS, Commands, Service, SessionWorld
from tests.unit.test_xm_recovery_fake_broker import SigningTransactions
from traderia.control import exit_issuance
from traderia.core.ports import TradeRetcode
from traderia.mt5.fake_broker import ForceRetcode
from traderia.storage.db.command_journal import CommandState

pytestmark = pytest.mark.unit

MINUTES = 6
REFUSED = 30  # plus que ce service n'en essaie pendant ce temps


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SessionWorld:
    built = SessionWorld(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    return built


@pytest.fixture
def signings(monkeypatch: pytest.MonkeyPatch) -> list[list[tuple[int, bool]]]:
    """Pour chaque signature, les lectures du journal faites pendant sa transaction : combien de commandes, et si c'est
    sur sa connexion."""
    found: list[list[tuple[int, bool]]] = []
    signing: list[object] = []
    begin, states_of = SigningTransactions.begin, Commands.states_of

    @contextmanager
    def watched(transactions: SigningTransactions) -> Iterator[object]:
        with begin(transactions) as connection:
            signing.append(connection)
            found.append([])
            try:
                yield connection
            finally:
                signing.clear()

    def noted(states: Commands, command_ids: Iterable[UUID], *, connection: Any = None) -> Mapping[UUID, CommandState]:
        asked = tuple(command_ids)
        if signing:
            found[-1].append((len(asked), connection is signing[0]))
        return states_of(states, asked, connection=connection)

    monkeypatch.setattr(SigningTransactions, "begin", watched)
    monkeypatch.setattr(Commands, "states_of", noted)
    return found


def test_the_assembled_service_reads_the_earlier_closes_once_for_each_signature(
    world: SessionWorld, signings: list[list[tuple[int, bool]]]
) -> None:
    world.opens(stop_loss=None)
    for _ in range(REFUSED):
        world.broker.script_send(ForceRetcode(TradeRetcode.REJECT))
    Service(world).passes(MINUTES * 60 // PASS)
    first, *later = signings
    assert first == []
    assert len(later) >= 5
    assert [len(reads) for reads in later] == [1] * len(later)
    assert all(on_its_connection for [(_, on_its_connection)] in later)
    assert later[-1][0][0] >= 5
