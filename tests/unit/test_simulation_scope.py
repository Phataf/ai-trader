"""Portée de simulation : les quatre faits ensemble, ou rien (base, courtier, compte, cible DEV-SIM).

Le statut de simulation et la clé éphémère ne se construisent qu'avec elle. Un fait faux et un fait illisible refusent
de la même façon ; le refus nomme le fait, jamais la valeur lue. La clé ne sort du trousseau par aucun message.
"""

from __future__ import annotations

import hashlib
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.factories import command, management
from tests.mt5_support import demo_config
from tests.simulation_support import SESSION, declared, scope, session_account
from traderia.control.simulation import SimulationScopeError, ephemeral_keyring
from traderia.core.contracts import DataOrigin
from traderia.core.provenance import EnvironmentKind
from traderia.core.signing import SignatureError

pytestmark = pytest.mark.unit

FALSE: list[tuple[dict[str, Any], str]] = [
    ({"environment": EnvironmentKind.OPERATIONAL}, "base"),
    ({"environment": None}, "base"),
    ({"broker_origin": None}, "courtier"),
    *(({"broker_origin": origin}, "courtier") for origin in DataOrigin if origin is not DataOrigin.SIMULATED),
    ({"account": None}, "compte"),
    ({"account": demo_config()}, "compte"),
    ({"account": SESSION}, "compte"),
    ({"target_refusals": ("port différent de celui de DEV-SIM",)}, "cible"),
    ({"target_refusals": None}, "cible"),
]


def test_the_four_facts_together_open_the_scope() -> None:
    assert scope().account_ref == SESSION


@pytest.mark.parametrize(("over", "named"), FALSE)
def test_one_false_or_unread_fact_refuses(over: dict[str, Any], named: str) -> None:
    with pytest.raises(SimulationScopeError) as caught:
        scope(**over)
    assert len(caught.value.refusals) == 1
    assert named in caught.value.refusals[0]


def test_every_false_fact_is_named_at_once() -> None:
    with pytest.raises(SimulationScopeError) as caught:
        scope(environment=None, broker_origin=None, account=None, target_refusals=None)
    assert len(caught.value.refusals) == 4


def test_a_refusal_never_shows_the_value_that_was_read() -> None:
    with pytest.raises(SimulationScopeError) as caught:
        scope(account=demo_config(login=87654321, server="Serveur-Lu"))
    assert "87654321" not in str(caught.value)
    assert "Serveur-Lu" not in str(caught.value)


def test_the_scope_cannot_be_changed_afterwards() -> None:
    opened: Any = scope()
    with pytest.raises(AttributeError):
        opened.environment = EnvironmentKind.OPERATIONAL


@pytest.mark.parametrize("outside", [None, True, SESSION, EnvironmentKind.SIMULATION])
def test_nothing_reserved_to_the_simulation_exists_without_the_scope(outside: Any) -> None:
    with pytest.raises(SimulationScopeError):
        declared(scope=outside)
    with pytest.raises(SimulationScopeError):
        ephemeral_keyring(outside)


# --- clé éphémère -----------------------------------------------------------------------------------------------------


class Draw:
    """Tirage noté : ce que le test cherche ensuite partout."""

    def __init__(self) -> None:
        self.drawn: list[bytes] = []

    def __call__(self, size: int) -> bytes:
        self.drawn.append(bytes([len(self.drawn) + 65]) * size)
        return self.drawn[-1]


def test_the_key_signs_and_verifies_in_the_same_process() -> None:
    ring = ephemeral_keyring(scope())
    for unsigned in (command(key_id=ring.active_key_id), management(key_id=ring.active_key_id)):
        ring.verify(ring.sign(unsigned))
    assert tuple(ring.accepted_key_ids) == (ring.active_key_id,)


def test_the_key_id_names_the_session_and_changes_at_each_start() -> None:
    names = {ephemeral_keyring(scope()).active_key_id for _ in range(20)}
    assert len(names) == 20
    assert all(name.startswith(f"{SESSION}-") for name in names)
    other = ephemeral_keyring(scope(account=session_account("sim-s02")))
    assert other.active_key_id.startswith("sim-s02-")


def test_the_key_is_32_bytes_and_its_name_comes_from_another_draw() -> None:
    draw = Draw()
    ring = ephemeral_keyring(scope(), token=draw)
    assert sorted(len(value) for value in draw.drawn) == [8, 32]
    key = next(value for value in draw.drawn if len(value) == 32)
    for shape in (key.hex(), hashlib.sha256(key).hexdigest()):
        assert not any(shape[start : start + 8] in ring.active_key_id for start in range(len(shape) - 7))


def test_a_command_of_an_earlier_start_is_never_verified_again() -> None:
    first, second = ephemeral_keyring(scope()), ephemeral_keyring(scope())
    old = first.sign(command(key_id=first.active_key_id))
    with pytest.raises(SignatureError):
        second.verify(old)
    renamed = old.model_copy(update={"key_id": second.active_key_id})
    with pytest.raises(SignatureError):
        second.verify(renamed)


def test_the_key_never_leaves_the_ring() -> None:
    draw = Draw()
    with capture_logs() as logs:
        ring = ephemeral_keyring(scope(), token=draw)
        messages = []
        for attempt in (command(key_id="order-hmac-2026-12"), command(key_id=ring.active_key_id)):
            with pytest.raises(SignatureError) as caught:
                ring.verify(attempt)
            messages.append(repr(caught.value))
    key = next(value for value in draw.drawn if len(value) == 32)
    told = " ".join([repr(ring), str(ring), repr(scope()), repr(logs), *messages])
    for shape in (repr(key)[2:-1], key.hex(), hashlib.sha256(key).hexdigest()):
        assert shape not in told
