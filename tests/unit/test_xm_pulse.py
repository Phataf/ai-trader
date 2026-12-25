"""Signe de vie du service XM (ADR 0058, § 10) : l'état écrit, le silence d'une boucle figée, et l'arrêt d'urgence.

L'écriture est la vraie, dans un dossier d'essai. La boucle est remplacée par ce qu'elle montre à un autre fil. Aucun
gardien ne lit ces fichiers ici.
"""

from __future__ import annotations

import threading
from dataclasses import replace
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from traderia.control_service.repeated_alerts import REPEAT
from traderia.control_service.xm_loop import Ended, EndKind, Halt, LoopView, XmState
from traderia.control_service.xm_pulse import Signs, XmPulse
from traderia.core.contracts import Heartbeat, KillSwitchState
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.ports import FixedClock
from traderia.mt5.guardian_bridge import GuardianFiles, HeartbeatWriter
from traderia.mt5.guardian_loop import GuardianLoop

pytestmark = pytest.mark.unit

REF = "sim-s90"
S = XmState


class Switch:
    def __init__(self) -> None:
        self.syncs = 0
        self.failures: tuple[str, ...] = ()
        self.broken: BaseException | None = None  # panne pendant l'accord des verrous, après le signe

    def state(self, account_ref: str) -> KillSwitchState | None:
        return KillSwitchState(level=KillSwitchLevel.NONE, since=NOW)

    def sync(self) -> tuple[str, ...]:
        self.syncs += 1
        if self.broken is not None:
            raise self.broken
        return self.failures


class Desk:
    def __init__(self, root: Path) -> None:
        self.clock = FixedClock(NOW)
        self.seconds = 1000.0  # horloge sans recul
        self.view = LoopView(state=S.STARTING)
        self.view_broken: Exception | None = None
        self.switch = Switch()
        self.files = GuardianFiles(root, 1)
        self.pulse = XmPulse(account_ref=REF, view=self.seen, clock=self.clock, monotonic=lambda: self.seconds)
        self.signs = GuardianLoop(
            switch=self.switch,
            writers={REF: HeartbeatWriter(self.files, self.clock)},
            connector_state=self.pulse.connector_state,
            clock=self.clock,
        )

    def seen(self) -> LoopView:
        if self.view_broken is not None:
            raise self.view_broken
        return self.view

    def lives(self, seconds: int, *, signs: Signs | None = None) -> None:
        """Le fil, seconde après seconde ; la boucle finit un passage à chaque fois."""
        for _ in range(seconds):
            self.passed()
            self.pulse.safe_turn(signs or self.signs, self.switch)
            self.wait(1)

    def wait(self, seconds: float) -> None:
        self.seconds += seconds
        self.clock.advance(seconds)

    def passed(self, state: XmState = S.OPEN, *, examined: bool = True, once: bool = True) -> None:
        """Un passage vient de finir."""
        self.view = LoopView(state=state, finished_at=self.seconds, exits_examined=examined, exits_once_examined=once)

    def turn(self) -> tuple[str, ...]:
        return self.pulse.turn(self.signs, self.switch)

    def failures(self) -> tuple[str, ...]:
        """Par un appel : une propriété comparée deux fois garderait, pour mypy, le type de la première réponse."""
        return self.pulse.failures

    @property
    def sign(self) -> Heartbeat | None:
        path = self.files.heartbeat_path
        return Heartbeat.model_validate_json(path.read_bytes()) if path.exists() else None

    @property
    def written(self) -> str | None:
        return None if self.sign is None else self.sign.connector_state


@pytest.fixture
def desk(tmp_path: Path) -> Desk:
    return Desk(tmp_path)


# --- l'état écrit -----------------------------------------------------------------------------------------------------

SIGNS = [
    (S.OPEN, True, "CONNECTED"),
    (S.EXITS_ONLY, True, "DEGRADED"),
    (S.RESUMING, True, "DEGRADED"),
    (S.ENTRIES_LOCKED, True, "DEGRADED"),
    (S.STOP_REQUESTED, True, "DEGRADED"),
    (S.BASE_LOST, True, "DEGRADED"),
    (S.BASE_LOST, False, "DEGRADED"),  # la règle des coupures longues court encore : le gardien n'a pas à fermer
    (S.OPEN, False, "PAUSED"),
    (S.EXITS_ONLY, False, "PAUSED"),
    (S.RESUMING, False, "PAUSED"),  # terminal injoignable
    (S.ENTRIES_LOCKED, False, "PAUSED"),
    (S.STOP_REQUESTED, False, "PAUSED"),
]


@pytest.mark.parametrize(("state", "examined", "sign"), SIGNS)
def test_the_sign_says_what_the_loop_does(desk: Desk, state: XmState, examined: bool, sign: str) -> None:
    desk.passed(state, examined=examined)
    assert desk.turn() == ()
    assert desk.written == sign


def test_no_state_is_forgotten() -> None:
    assert {state for state, _, _ in SIGNS} | {S.STARTING} == set(XmState)


@pytest.mark.parametrize("state", [S.RESUMING, S.BASE_LOST, S.ENTRIES_LOCKED])
def test_it_stays_a_start_until_an_exit_may_leave(desk: Desk, state: XmState) -> None:
    desk.passed(state, examined=False, once=False)
    desk.turn()
    assert desk.written == "STARTING"


def test_nothing_is_written_for_an_account_never_verified(desk: Desk) -> None:
    for _ in range(6):
        desk.view = LoopView(state=S.STARTING, finished_at=desk.seconds)
        desk.turn()
        desk.wait(1)
    assert desk.sign is None
    assert desk.switch.syncs == 2  # l'arrêt d'urgence s'accorde déjà : à 0 et à 5 secondes


@pytest.mark.parametrize("halt", list(Halt))
def test_nothing_is_written_once_the_account_may_not_be_ours(desk: Desk, halt: Halt) -> None:
    desk.passed()
    desk.turn()
    last = desk.sign
    desk.wait(5)
    desk.passed()
    desk.view = replace(desk.view, ended=Ended(kind=EndKind.HALTED, halt=halt))
    desk.turn()
    assert desk.sign == last


@pytest.mark.parametrize("kind", [EndKind.FLAT, EndKind.POSITIONS_LEFT])
def test_an_asked_stop_is_written_as_a_stop(desk: Desk, kind: EndKind) -> None:
    desk.passed(S.STOP_REQUESTED)
    desk.view = replace(desk.view, ended=Ended(kind=kind))
    desk.turn()
    assert desk.written == "STOPPING"


# --- la boucle figée --------------------------------------------------------------------------------------------------


def test_a_frozen_loop_is_silent_and_the_locks_are_still_settled(desk: Desk) -> None:
    desk.passed()
    desk.turn()
    desk.wait(119)
    desk.turn()
    last = desk.sign
    assert last is not None
    assert last.seq == 1  # une seconde avant les deux minutes, le signe part encore
    desk.wait(1)
    desk.switch.syncs = 0
    for _ in range(11):
        desk.turn()
        desk.wait(1)
    assert desk.sign == last
    assert desk.switch.syncs == 3  # à 0, 5 et 10 secondes : ni à chaque tour, ni jamais


def test_a_loop_frozen_in_its_first_pass_is_silent_too(desk: Desk) -> None:
    desk.view = LoopView(state=S.RESUMING)  # compte vérifié, aucun passage fini
    desk.turn()
    desk.wait(119)
    desk.turn()
    last = desk.sign
    assert last is not None
    assert (last.connector_state, last.seq) == ("STARTING", 1)
    desk.wait(1)
    desk.turn()
    assert desk.sign == last


def test_the_wait_before_the_verification_does_not_count(desk: Desk) -> None:
    desk.view = LoopView(state=S.STARTING, finished_at=desk.seconds)
    desk.turn()
    desk.wait(300)
    desk.view = replace(desk.view, state=S.RESUMING)
    desk.turn()
    assert desk.written == "STARTING"


def test_a_clock_set_back_does_not_hide_a_frozen_loop(desk: Desk) -> None:
    desk.passed()
    desk.turn()
    last = desk.sign
    desk.seconds += 120
    desk.clock.advance(-3600)
    desk.turn()
    assert desk.sign == last


def test_the_sign_comes_back_with_the_loop_and_both_are_told_once(desk: Desk) -> None:
    desk.passed()
    desk.turn()
    last = desk.sign
    with capture_logs() as logs:
        for _ in range(3):
            desk.wait(120)
            desk.turn()
        assert desk.sign == last
        desk.passed(S.RESUMING)
        desk.turn()
        desk.turn()
    assert desk.written == "DEGRADED"
    told = [(log["event"], log["log_level"]) for log in logs]
    assert told == [("xm_pulse.loop_frozen", "critical"), ("xm_pulse.loop_back", "warning")]


def test_a_loop_that_stays_frozen_is_told_again_every_five_minutes(desk: Desk) -> None:
    """Une seule ligne, puis le silence, se lirait « ne se répète plus » alors que rien n'a changé."""
    desk.passed()
    desk.turn()
    told: list[int] = []
    for second in range(1, 721):
        desk.wait(1)
        with capture_logs() as logs:
            desk.turn()
        told += [second for log in logs if log["event"] == "xm_pulse.loop_frozen"]
    assert told == [120, 420, 720]


# --- des échecs de suite ----------------------------------------------------------------------------------------------

LIMIT = 30  # secondes ; écrite ici, et non lue dans le module : un nombre changé là-bas doit rougir ici


def said(desk: Desk, seconds: int) -> list[tuple[str, str]]:
    with capture_logs() as logs:
        desk.lives(seconds)
    names = {"xm_pulse.failing", "xm_pulse.signs_back"}
    return [(log["event"], log["log_level"]) for log in logs if log["event"] in names or log["log_level"] == "critical"]


def test_failures_that_last_are_critical_repeated_and_end_once(desk: Desk) -> None:
    desk.switch.failures = ("journal indisponible",)
    assert said(desk, LIMIT) == []  # échecs à 0, 5, … 25 secondes
    assert said(desk, int(REPEAT.total_seconds()) + 1) == [("xm_pulse.failing", "critical")] * 2
    desk.switch.failures = ()
    assert said(desk, 20) == [("xm_pulse.signs_back", "warning")]


def test_a_short_failure_is_never_critical_and_the_count_starts_again(desk: Desk) -> None:
    for _ in range(3):
        desk.switch.failures = ("journal indisponible",)
        assert said(desk, LIMIT - 5) == []
        desk.switch.failures = ()
        assert said(desk, 5) == []


# --- ce que les entrées attendent -------------------------------------------------------------------------------------


def test_entries_wait_for_a_new_sign_after_every_silence(desk: Desk) -> None:
    """Après un silence, le compteur du gardien peut être dépassé : il fermerait la position aussitôt ouverte."""
    desk.view = LoopView(state=S.RESUMING)
    desk.turn()
    assert desk.pulse.alive_since is None  # « démarrage » ne remet pas le compteur à zéro
    desk.wait(5)
    desk.passed()
    desk.turn()
    first = desk.clock.now()
    desk.wait(5)
    desk.passed()
    desk.turn()
    assert desk.pulse.alive_since == first
    desk.wait(5)
    desk.passed(S.RESUMING, examined=False)
    desk.turn()
    assert desk.pulse.alive_since is None
    desk.wait(1)
    desk.passed()
    desk.turn()
    assert desk.pulse.alive_since is None  # le signe n'est pas encore écrit
    desk.wait(4)
    desk.passed()
    desk.turn()
    assert desk.pulse.alive_since == desk.clock.now()


def test_a_clock_set_back_does_not_close_the_entries_for_an_hour(desk: Desk) -> None:
    desk.passed()
    desk.turn()
    desk.seconds += 5
    desk.clock.advance(-3600)
    desk.passed()
    desk.turn()
    assert desk.pulse.alive_since == desk.clock.now()


def test_a_failure_stays_known_until_the_next_sign(desk: Desk) -> None:
    desk.switch.failures = ("journal indisponible",)
    desk.passed()
    assert desk.turn() == ("journal indisponible",)
    desk.switch.failures = ()
    desk.wait(1)
    assert desk.turn() == ()
    assert desk.failures() == ("journal indisponible",)
    desk.wait(4)
    desk.turn()
    assert desk.failures() == ()


def test_a_sign_is_never_given_unasked_or_for_another_account(desk: Desk) -> None:
    with pytest.raises(RuntimeError, match="aucun signe"):
        desk.pulse.connector_state(REF)
    desk.passed()
    desk.turn()
    with pytest.raises(RuntimeError, match="aucun signe"):
        desk.pulse.connector_state("sim-s91")


# --- le fil -----------------------------------------------------------------------------------------------------------


class Broken:
    """Une écriture du signe qui tombe en panne à chaque fois, avant l'accord des verrous."""

    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.calls = 0

    def tick(self) -> tuple[str, ...]:
        self.calls += 1
        raise self.error


def test_the_thread_survives_an_unexpected_failure(desk: Desk) -> None:
    stop = threading.Event()

    class Thrice(Broken):
        def tick(self) -> tuple[str, ...]:
            if self.calls == 2:
                stop.set()
            return super().tick()

    broken = Thrice(TypeError("texte-du-serveur"))
    desk.passed()
    desk.pulse.run(stop, broken, desk.switch, period_seconds=0)
    assert broken.calls == 3


@pytest.mark.parametrize("abrupt", [KeyboardInterrupt(), SystemExit(1)], ids=repr)
def test_an_abrupt_stop_is_never_held_back(desk: Desk, abrupt: BaseException) -> None:
    desk.passed()
    with pytest.raises(type(abrupt)):
        desk.pulse.run(threading.Event(), Broken(abrupt), desk.switch, period_seconds=0)
    desk.switch.broken = abrupt
    with pytest.raises(type(abrupt)):
        desk.pulse.safe_turn(desk.signs, desk.switch)


def test_the_failure_is_critical_names_its_type_and_never_its_text(desk: Desk) -> None:
    broken = Broken(TypeError("texte-du-serveur"))
    with capture_logs() as logs:
        desk.lives(int(REPEAT.total_seconds()) + 1, signs=broken)
    assert "texte-du-serveur" not in str(logs) and "texte-du-serveur" not in str(desk.failures())
    told = [(log["event"], log["log_level"], log["error_type"], log["account_ref"]) for log in logs]
    assert told == [("xm_pulse.broken", "critical", "TypeError", REF)] * 2  # au début, puis au bout de cinq minutes


def test_entries_stay_closed_until_a_whole_turn(desk: Desk) -> None:
    broken = ("signe de vie : panne imprévue (TypeError)",)
    desk.lives(1, signs=Broken(TypeError("x")))
    assert desk.failures() == broken and desk.pulse.alive_since is None
    desk.switch.failures = ("journal indisponible",)
    desk.lives(1)  # le signe part, les verrous ne s'accordent pas : ce tour n'est pas entier
    assert desk.failures() == (*broken, "journal indisponible")
    desk.switch.failures = ()
    desk.lives(4)  # aucun signe n'est dû : rien n'est encore prouvé
    assert desk.failures() == (*broken, "journal indisponible")
    with capture_logs() as logs:
        desk.lives(1)
    assert desk.failures() == ()
    assert [(log["event"], log["log_level"]) for log in logs] == [("xm_pulse.whole_again", "warning")]


def test_a_silent_turn_proves_nothing(desk: Desk) -> None:
    """Boucle figée : les verrous s'accordent, aucun signe ne part. Ce n'est pas un tour entier."""
    desk.lives(1, signs=Broken(TypeError("x")))
    desk.wait(120)
    desk.pulse.safe_turn(desk.signs, desk.switch)
    assert desk.sign is None and desk.failures() == ("signe de vie : panne imprévue (TypeError)",)


@pytest.mark.parametrize("before", ["view", "switch"])
def test_a_turn_that_breaks_before_the_sign_writes_nothing(
    desk: Desk, monkeypatch: pytest.MonkeyPatch, before: str
) -> None:
    def refuse(account_ref: str) -> KillSwitchState | None:
        raise TypeError(account_ref)

    desk.lives(5)
    last = desk.sign
    if before == "view":
        desk.view_broken = TypeError("x")
    else:
        monkeypatch.setattr(desk.switch, "state", refuse)
    desk.lives(20)
    assert desk.sign == last and desk.failures() != ()


def test_no_sign_says_connected_before_a_whole_turn(desk: Desk) -> None:
    desk.lives(1)
    assert desk.written == "CONNECTED"
    desk.switch.broken = TypeError("x")
    desk.lives(5)  # cette panne vient après un signe : il était déjà écrit, et les entrées se ferment aussitôt
    assert desk.failures() != ()
    for _ in range(3):
        desk.lives(5)
        assert desk.written == "DEGRADED"
    desk.switch.broken = None
    desk.lives(5)
    assert desk.written == "DEGRADED" and desk.failures() == ()
    desk.lives(5)
    assert desk.written == "CONNECTED"


def test_a_connected_sign_written_just_before_the_locks_break_lasts_five_seconds(desk: Desk) -> None:
    """La limite acceptée : le signe passe avant l'accord des verrous."""
    desk.switch.broken = TypeError("x")
    desk.lives(1)
    first = desk.sign
    assert first is not None and first.connector_state == "CONNECTED"
    for _ in range(4):
        assert desk.failures() != () and desk.pulse.alive_since is None  # aucune entrée, dès ce tour-là
        desk.lives(1)
        assert desk.sign == first
    desk.lives(1)
    assert desk.written == "DEGRADED"


def test_a_connected_sign_that_cannot_be_replaced_only_grows_old(desk: Desk) -> None:
    desk.switch.broken = TypeError("x")
    desk.lives(1)
    first = desk.sign
    assert first is not None and first.connector_state == "CONNECTED"
    desk.lives(60, signs=Broken(TypeError("x")))
    assert desk.sign == first and desk.failures() != ()


def test_a_known_failure_does_not_say_connected_either(desk: Desk) -> None:
    desk.switch.failures = ("journal indisponible",)
    desk.lives(6)
    assert desk.written == "DEGRADED"


def test_the_locks_are_still_settled_after_a_failure(desk: Desk) -> None:
    """Sans cela, une panne du signe, qui passe avant les verrous, empêcherait un arrêt d'urgence de s'accorder."""
    desk.lives(11, signs=Broken(TypeError("x")))
    assert desk.switch.syncs == 3  # à 0, 5 et 10 secondes
    desk.view_broken = TypeError("x")
    desk.lives(10)
    assert desk.switch.syncs == 5


def test_a_failure_of_the_locks_does_not_stop_the_next_signs(desk: Desk) -> None:
    desk.switch.broken = TypeError("x")
    desk.lives(11)
    assert desk.sign is not None and desk.sign.seq == 2  # à 0, 5 et 10 secondes


def test_the_end_of_the_thread_never_refreshes_the_last_sign(desk: Desk) -> None:
    desk.passed()
    desk.turn()
    last = desk.sign
    desk.wait(600)
    stop = threading.Event()
    stop.set()
    desk.pulse.run(stop, desk.signs, desk.switch)
    assert desk.sign == last
