"""Les deux effets d'une fermeture sans réponse dont le texte ne se lit plus, vus de l'extérieur du service XM.

Rien ici ne cite un nom de la correction : ce fichier se joue aussi sur le code d'avant, où ses deux essais sont rouges.
Une seule position, une seule fermeture ; la base refuse de rendre son texte, comme ``ContractStore.get`` quand
l'empreinte ne correspond plus. Tous les prix sont inventés. Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from tests.unit.test_xm_assembly import ENOUGH, Sent, Service, SessionWorld, sent, world
from traderia.control_service.xm_loop import XmState
from traderia.core.contracts.enums import CommandStatus
from traderia.mt5.fake_broker import Timeout
from traderia.storage.db.records import RecordIntegrityError

pytestmark = pytest.mark.unit
__all__ = ["sent", "world"]  # le montage du banc


class Unreadable(Service):
    broken: frozenset[UUID] = frozenset()

    def _command(self, command_id: UUID) -> Any:
        if command_id in self.broken:
            raise RecordIntegrityError("management_commands : contenu différent de son empreinte")
        return super()._command(command_id)


def unanswered(world: SessionWorld, sent: Sent) -> tuple[Unreadable, frozenset[UUID]]:
    """Une fermeture partie, sans réponse du courtier. Sa position est toujours là."""
    service = Unreadable(world)
    world.opens(stop_loss=None)
    world.broker.script_send(Timeout(executed=False))
    for _ in range(ENOUGH):
        service.passes(1)
        if sent.requests:
            break
    [(command_id, reading)] = world.moves.items()
    assert reading.status is CommandStatus.UNKNOWN and len(sent.requests) == 1
    return service, frozenset({command_id})


def test_the_exits_stay_examined(world: SessionWorld, sent: Sent) -> None:
    """Sinon le gardien, une fois qualifié, prend le relais et ferme tout le compte."""
    service, broken = unanswered(world, sent)
    service.passes(5)
    assert service.made.loop.view.exits_examined, "témoin : lisible, elle ne gêne pas"
    service.broken = broken
    service.passes(5)
    assert service.made.loop.view.exits_examined, "sorties non examinées"


def test_a_restart_still_ends(world: SessionWorld, sent: Sent) -> None:
    _, broken = unanswered(world, sent)
    world.clock.advance(60)  # le bail du premier service est libre
    service = Unreadable(world)
    service.broken = broken
    service.passes(ENOUGH)
    assert service.state is not XmState.RESUMING, "reprise jamais finie"
    assert len(sent.requests) == 1  # jamais renvoyée
