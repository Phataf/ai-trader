"""Le service XM entier, quand le texte d'une fermeture signée est abîmé en base.

Une ligne abîmée, une autre position du même compte : celle-ci doit encore se fermer, seule la boucle assemblée agit.
Banc de ``test_xm_assembly`` : courtier factice, base en mémoire, qui répond ici comme la vraie quand une ligne ne se
lit plus. Tous les prix sont inventés. Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

from itertools import pairwise
from pathlib import Path as FsPath
from typing import Any
from uuid import UUID

import pytest

from tests.damaged_close_support import SomeDamaged
from tests.unit.test_xm_assembly import ENOUGH, PASS, Sent, Service, SessionWorld, sent
from traderia.control import exit_issuance
from traderia.control_service.xm_loop import XmState
from traderia.core.contracts.enums import CommandStatus
from traderia.mt5.fake_broker import Timeout
from traderia.storage.db.records import DamagedClose, RecordIntegrityError

pytestmark = pytest.mark.unit
__all__ = ["sent"]  # le montage du banc

DAMAGED, RESTORED = "management_command_record_damaged", "management_command_record_restored"
REASON = "GATE:fermeture signée abîmée en base"


class DamagedWorld(SessionWorld):
    def __init__(self, tmp_path: FsPath) -> None:
        super().__init__(tmp_path)
        self.base = SomeDamaged(self.signed)


class DamagedService(Service):
    """Relire la commande abîmée par son numéro lève, comme ``ContractStore.get``."""

    def _command(self, command_id: UUID) -> Any:
        assert isinstance(self.world, DamagedWorld)
        if command_id in self.world.base.damaged:
            raise RecordIntegrityError("management_commands : contenu différent de son empreinte")
        return super()._command(command_id)

    def _damaged_closes(self, account_ref: str) -> tuple[DamagedClose, ...]:
        assert isinstance(self.world, DamagedWorld)
        self.world.ask()
        return self.world.base.damaged_closes(account_ref)

    def until_sent(self, sent: Sent, count: int) -> None:
        for _ in range(ENOUGH):
            if len(sent.requests) >= count:
                return
            self.passes(1)
        pytest.fail("la fermeture n'est pas partie")


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> DamagedWorld:
    built = DamagedWorld(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.base)
    return built


def lost(world: DamagedWorld, service: DamagedService, sent: Sent) -> int:
    """Une fermeture partie sans issue connue, puis dont le texte s'abîme. Sa position est toujours là."""
    ticket = world.opens(stop_loss=None)
    world.broker.script_send(Timeout(executed=False))
    service.until_sent(sent, 1)
    [(command_id, reading)] = world.moves.items()
    assert reading.status is CommandStatus.UNKNOWN
    world.base.damaged.add(command_id)
    return ticket


@pytest.mark.parametrize("restarted", [False, True], ids=["meme-service", "apres-redemarrage"])
def test_another_position_of_the_account_still_closes(world: DamagedWorld, sent: Sent, restarted: bool) -> None:
    service = DamagedService(world)
    first = lost(world, service, sent)
    if restarted:
        world.clock.advance(60)  # le bail du premier service est libre
        service = DamagedService(world)
    second = world.opens(stop_loss=None)
    service.passes(ENOUGH)
    assert sent.closes() == {first: 1, second: 1}  # la première jamais renvoyée
    assert [one.ticket for one in world.broker.positions()] == [first]
    assert service.state is XmState.EXITS_ONLY  # la reprise est finie, seules les entrées restent fermées


def test_a_damaged_line_is_a_doubt_that_lasts_and_never_a_failure_of_the_exits(world: DamagedWorld, sent: Sent) -> None:
    """Le gardien ferme tout le compte si les sorties ne sont plus examinées. Une issue que personne ne peut plus lire
    ne doit pas lui faire fermer les autres positions."""
    service = DamagedService(world)
    lost(world, service, sent)
    held = world.opens()
    for _ in range(ENOUGH):
        service.passes(1)
        assert service.made.loop.view.exits_examined
    assert held in {one.ticket for one in world.broker.positions()} and len(sent.requests) == 1


def test_the_alert_is_told_once_and_no_entry_leaves(world: DamagedWorld, sent: Sent) -> None:
    """La fermeture abîmée est finie depuis longtemps : rien d'autre qu'elle ne ferme les entrées."""
    service = DamagedService(world)
    first = world.opens(stop_loss=None)
    service.passes(ENOUGH)
    assert sent.closes() == {first: 1} and service.state is XmState.OPEN
    world.base.damaged.update(world.moves)
    second = world.opens(stop_loss=None)
    said = service.passes(ENOUGH)
    assert sent.closes() == {first: 1, second: 1} and world.broker.positions() == ()
    assert len(said[DAMAGED]) == 1
    asked = service.intents.asked
    service.passes(ENOUGH)
    assert service.intents.asked == asked
    assert REASON in service.made.loop._steps.entry_doubts()


def reminded(service: DamagedService) -> list[float]:
    return [at for at, line in service.lines if line["event"] == DAMAGED]


def damaged_after_its_end(world: DamagedWorld, service: DamagedService) -> None:
    """La première fermeture est finie, puis s'abîme ; la seconde la trouve ainsi. Plus aucune position."""
    world.opens(stop_loss=None)
    service.passes(ENOUGH)
    world.base.damaged.update(world.moves)
    world.opens(stop_loss=None)
    service.passes(ENOUGH)
    assert world.broker.positions() == () and len(reminded(service)) == 1


def test_the_alert_is_written_again_every_five_minutes_while_it_lasts(world: DamagedWorld, sent: Sent) -> None:
    """Sans rappel, le lecteur des alertes écrirait que cela ne se répète plus, avec les entrées toujours fermées."""
    service = DamagedService(world)
    damaged_after_its_end(world, service)
    service.passes(650 // PASS)
    waits = [later - before for before, later in pairwise(reminded(service))]
    assert waits == [300, 300]
    assert REASON in service.made.loop._steps.entry_doubts() and len(sent.requests) == 2


def test_no_reminder_follows_the_end(world: DamagedWorld, sent: Sent) -> None:
    service = DamagedService(world)
    damaged_after_its_end(world, service)
    before = len(service.lines)  # le démarrage, sans rien d'abîmé, écrit déjà cette fin
    world.base.damaged.clear()
    world.opens(stop_loss=None)
    service.passes(ENOUGH)
    assert [line["event"] for _, line in service.lines[before:]].count(RESTORED) == 1 and len(sent.requests) == 3
    told = len(reminded(service))
    service.passes(650 // PASS)
    assert len(reminded(service)) == told
    assert REASON not in service.made.loop._steps.entry_doubts()


def test_without_any_damage_the_entries_open_again(world: DamagedWorld, sent: Sent) -> None:
    """Le témoin du précédent : le même parcours, sans ligne abîmée."""
    service = DamagedService(world)
    for _ in range(2):
        world.opens(stop_loss=None)
        said = service.passes(ENOUGH)
        assert DAMAGED not in said
    asked = service.intents.asked
    service.passes(ENOUGH)
    assert service.state is XmState.OPEN and service.intents.asked > asked and len(sent.requests) == 2
