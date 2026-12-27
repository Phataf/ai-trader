"""La base coupe la transaction qui signe une fermeture, restée 60 secondes sans rien lui demander : la fermeture
repart, ni perdue ni doublée (ADR 0058, § 7 et 8). Le bail, trop ancien après cette attente, se bat d'abord de nouveau.

Le service est celui de ``test_xm_assembly.py`` : courtier factice, base en mémoire. La coupure arrive avant l'écriture,
comme dans PostgreSQL, qui annule alors toute la transaction. Ce que PostgreSQL fait vraiment se prouve en CI. Résultat
``SIMULATED``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError, InternalError

from tests.unit.test_runtime_xm_failures import AnswerError, operational
from tests.unit.test_xm_assembly import PASS, Sent, Service, SessionWorld, sent, world
from traderia.control_service.xm_loop import XmState
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import TradeRetcode
from traderia.mt5.fake_broker import ForceRetcode

pytestmark = pytest.mark.unit

__all__ = ["sent", "world"]  # les montages de ``test_xm_assembly.py``, repris tels quels

IDLE = timedelta(seconds=61)
TWENTY_MINUTES = 20 * 60 // PASS


def named() -> DBAPIError:
    """PostgreSQL dit pourquoi : transaction restée inactive."""
    return InternalError("INSERT", {}, AnswerError("25P03"))


def unnamed() -> DBAPIError:
    """La réponse du serveur s'est perdue avec la connexion."""
    return operational()


@pytest.mark.parametrize("refused", [0, 3], ids=["premiere-fermeture", "apres-trois-refus-du-courtier"])
@pytest.mark.parametrize("cut", [named, unnamed])
def test_a_signing_cut_for_its_silence_is_taken_up_again_once(
    world: SessionWorld, sent: Sent, monkeypatch: pytest.MonkeyPatch, cut: Callable[[], DBAPIError], refused: int
) -> None:
    ticket = world.opens(stop_loss=None)
    for _ in range(refused):
        world.broker.script_send(ForceRetcode(TradeRetcode.REJECT))
    cuts: list[int] = []
    real = world.signed.put

    def put(item: Any, *, connection: Any) -> None:
        if len(world.commands) == refused and not cuts:
            cuts.append(len(sent.requests))
            world.clock.advance(IDLE.total_seconds())
            raise cut()
        real(item, connection=connection)

    monkeypatch.setattr(world.signed, "put", put)
    service = Service(world)
    service.passes(TWENTY_MINUTES)
    assert cuts == [refused]
    assert sent.closes() == {ticket: refused + 1} and world.broker.positions() == ()
    ends = [world.moves[command_id].status for command_id in world.commands]
    assert ends.count(CommandStatus.FILLED) == 1 and len(ends) == refused + 1
    assert service.state is XmState.OPEN
