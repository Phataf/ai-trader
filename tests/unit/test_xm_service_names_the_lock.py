"""Le service XM nomme au gardien le verrou en place (ADR 0051) : sans ce branchement, aucun arrêt ne se lèverait."""

from __future__ import annotations

import json
from pathlib import Path
from typing import NoReturn

import pytest

from tests.simulation_support import SESSION
from tests.unit.test_xm_assembly import PASS, Service, SessionWorld
from tests.unit.test_xm_service import Alerts
from traderia.control.kill_switch import KillSwitch
from traderia.control_service.xm_pulse import XmPulse
from traderia.core.contracts import KillSwitchCommand
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin
from traderia.core.ids import uuid7
from traderia.mt5.guardian_bridge import HeartbeatWriter
from traderia.runtime.xm_service import machine

pytestmark = pytest.mark.unit


def test_the_heartbeat_of_the_service_names_the_lock_in_place(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    world = SessionWorld(tmp_path)
    monkeypatch.setattr(XmPulse, "connector_state", lambda _pulse, _account: "CONNECTED")
    made = machine(
        Service(world).made,
        account_ref=SESSION,
        kill_switch=world.kill_switch,
        writer=HeartbeatWriter(world.files, world.clock),
        alerts=Alerts([]),
        clock=world.clock,
    )
    command = KillSwitchCommand(
        command_id=uuid7(),
        issued_at=world.clock.now(),
        level=KillSwitchLevel.PAUSE_ENTRIES,
        origin=KillSwitchOrigin.OWNER_CLI,
        reason="essai",
    )
    assert world.kill_switch.engage(command) == ()
    assert made.signs.tick() == ()
    lock = json.loads(world.files.lock_path.read_bytes())
    beat = json.loads(world.files.heartbeat_path.read_bytes())
    assert beat["lock_seen"] == {"origin": lock["origin"], "since_utc": lock["since_utc"]}


def test_a_long_outage_never_says_that_a_stop_in_place_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Le journal refuse les textes du verrou, et lui seul. Dire « l'arrêt n'est pas posé » ferait fermer pour rien."""

    def refused(*_args: object) -> NoReturn:
        raise OSError("journal occupé")

    world = SessionWorld(tmp_path)
    world.opens()
    service = Service(world)
    service.passes(10)
    world.base_lost = True
    with monkeypatch.context() as patch:
        patch.setattr(KillSwitch, "_texts_record", refused)
        said = service.passes(16 * 60 // PASS)
    assert "base_outage.limit_reached" in said and "base_outage.stop_not_in_place" not in said
    assert "kill_switch_texts_not_kept" in {line["event"] for _at, line in service.lines}  # le cas s'est bien produit
    lock = json.loads(world.files.lock_path.read_bytes())
    assert lock["level"] == KillSwitchLevel.CLOSE_ALL_AND_LOCK.value
    assert world.kill_switch.lock_stamps(SESSION) == ()
    service.passes(10)
    [stamp] = world.kill_switch.lock_stamps(SESSION)
    assert (stamp.origin_text, stamp.since_text) == (lock["origin"], lock["since_utc"])
