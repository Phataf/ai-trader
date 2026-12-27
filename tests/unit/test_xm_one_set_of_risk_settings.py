"""Un seul jeu de réglages du risque dans le service XM : entrées, fermetures du mandat, durée d'une coupure (ADR 0058).

L'heure limite du vendredi se règle. Avancée à 14:00, elle ferme les positions à 14:00, refuse les entrées à 14:00, et
ramène à 14:00 la coupure de la base de quinze à cinq minutes. Une pièce qui garderait 18:00 contredirait les autres.

Le service est celui de ``test_xm_assembly.py`` : courtier factice, base en mémoire. Résultat ``SIMULATED``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from tests.factories import NOW, mandate
from tests.simulation_support import session_mandate
from tests.unit.test_runtime_signed_mandate import Registry
from tests.unit.test_runtime_xm_mandate import reader
from tests.unit.test_xm_assembly import PASS, Mandates, NoIntent, Sent, Service, SessionWorld, sent, world
from traderia.control.registry import LastSigned
from traderia.control.risk.rules import RiskSettings
from traderia.core.contracts import HoldingRules, Mandate
from traderia.runtime.xm_assembly import Awaited, EntryWay, XmRules
from traderia.runtime.xm_checks import EntryCheck
from traderia.storage.chained_log import LockTimeoutError

pytestmark = pytest.mark.unit

__all__ = ["sent", "world"]  # les montages de ``test_xm_assembly.py``, repris tels quels

TWO = datetime(2027, 1, 8, 14, 0, tzinfo=UTC)  # un vendredi
EARLY = RiskSettings(friday_cutoff_utc_minute=14 * 60)
FIFTEEN = timedelta(minutes=15)
PASSING = timedelta(seconds=PASS)
LIMIT_REACHED = "base_outage.limit_reached"


class Friday(Service):
    """Un lancement dont l'heure limite du vendredi est réglée à 14:00. Sans gardien qualifié, l'alerte seule."""

    def __init__(self, world: SessionWorld) -> None:
        super().__init__(world, guardian_qualified=False)

    @staticmethod
    def _rules(guardian_qualified: bool) -> XmRules:
        return replace(Service._rules(guardian_qualified), risk=EARLY)


def at(world: SessionWorld, moment: datetime) -> None:
    world.clock.advance((moment - world.clock.now()).total_seconds())
    world.quote()


# --- les entrées ------------------------------------------------------------------------------------------------------


def test_the_entries_receive_the_very_settings_of_the_closes(world: SessionWorld) -> None:
    way = Friday(world).intents.way
    assert way is not None and way.risk is EARLY


@pytest.mark.parametrize(
    "other",
    [RiskSettings(), RiskSettings(friday_cutoff_utc_minute=14 * 60)],
    ids=["par-defaut", "memes-valeurs-autre-objet"],
)
def test_a_queue_judged_with_other_settings_refuses_the_start(world: SessionWorld, other: RiskSettings) -> None:
    """Les mêmes valeurs ne suffisent pas : deux objets se règlent un jour séparément."""

    class Apart(NoIntent):
        def __call__(self, way: EntryWay) -> NoIntent:
            super().__call__(way)
            self.risk_settings = other
            return self

    class Wrong(Friday):
        def awaited(self, without: EntryCheck | None = None) -> Awaited:
            return replace(super().awaited(without), intents=Apart())

    with pytest.raises(ValueError, match="les entrées n'emploient pas ceux des fermetures"):
        Wrong(world)


# --- les fermetures ---------------------------------------------------------------------------------------------------


def test_the_position_closes_at_the_set_hour_and_not_before(world: SessionWorld, sent: Sent) -> None:
    at(world, TWO - 20 * PASSING)
    ticket = world.opens()
    service = Friday(world)
    service.passes(19)
    assert sent.requests == []
    service.passes(20)
    assert sent.closes() == {ticket: 1} and world.broker.positions() == ()


# --- la durée d'une coupure -------------------------------------------------------------------------------------------


def limit_reached(service: Service, world: SessionWorld) -> datetime:
    """La base se perd à 13:50 ; l'heure du passage où la limite est dite atteinte."""
    world.opens()
    service.passes(10)
    world.base_lost = True
    lost_at = world.clock.now()
    said = service.passes(16 * 60 // PASS)
    return lost_at + said[LIMIT_REACHED][0] * PASSING


@pytest.mark.parametrize("cited", [True, False], ids=["week-end-interdit", "aucun-mandat"])
def test_from_the_set_hour_a_cut_lasts_five_minutes_at_most(world: SessionWorld, cited: bool) -> None:
    """Dix minutes de coupure à 14:00 : la limite est déjà passée. Sans mandat connu, le plus court vaut aussi."""
    if not cited:
        world.mandate = session_mandate("sim-s09")
    at(world, TWO - timedelta(minutes=10, seconds=20))
    assert limit_reached(Friday(world), world) == TWO


def unread_once(world: SessionWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    """Le mandat permet le week-end, mais sa dernière lecture, juste avant la coupure, échoue."""
    real, readings = Mandates.last_signed_entries, [0]

    def read(self: Mandates, now: datetime) -> list[LastSigned[Mandate]]:
        readings[0] += 1
        if readings[0] >= 10:
            raise LockTimeoutError("verrou")
        return real(self, now)

    monkeypatch.setattr(Mandates, "last_signed_entries", read)


def nothing(world: SessionWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    del world, monkeypatch


@pytest.mark.parametrize("before", [nothing, unread_once], ids=["mandat-lu", "mandat-illisible-juste-avant"])
def test_a_mandate_that_allows_the_weekend_keeps_the_fifteen_minutes(
    world: SessionWorld,
    monkeypatch: pytest.MonkeyPatch,
    before: Callable[[SessionWorld, pytest.MonkeyPatch], None],
) -> None:
    """Base coupée, le mandat ne se relit pas : le dernier lu compte, jamais un mandat supposé."""
    world.mandate = session_mandate(holding=HoldingRules(weekend_positions_allowed=True))
    before(world, monkeypatch)
    at(world, TWO - timedelta(minutes=10, seconds=20))
    lost_at = TWO - timedelta(minutes=10)
    assert limit_reached(Friday(world), world) >= lost_at + FIFTEEN


def test_the_default_hour_keeps_the_fifteen_minutes_at_two(world: SessionWorld) -> None:
    at(world, TWO - timedelta(minutes=10, seconds=20))
    reached = limit_reached(Service(world, guardian_qualified=False), world)
    assert reached >= TWO - timedelta(minutes=10) + FIFTEEN


def test_another_reason_given_from_outside_still_shortens_the_cut(world: SessionWorld) -> None:
    """``Awaited.weekend_ahead`` ajoute une raison ; il n'en retire aucune."""

    class Told(Friday):
        def awaited(self, without: EntryCheck | None = None) -> Awaited:
            return replace(super().awaited(without), weekend_ahead=lambda: True)

    at(world, TWO - timedelta(minutes=10, seconds=20))
    assert limit_reached(Told(world), world) < TWO


# --- le dernier mandat lu ---------------------------------------------------------------------------------------------


def test_an_unread_mandate_stays_known_for_the_cut_and_for_nothing_else() -> None:
    registry = Registry(LastSigned(document=mandate(), expired=False))
    last = reader(registry)
    assert last.last_read() is None
    assert last.read() and last.last_read() == mandate()
    registry.error = LockTimeoutError("verrou")
    assert not last.read()
    assert last.current() is None and last.last_read() == mandate()


def test_a_replaced_or_withdrawn_mandate_replaces_the_last_one_read() -> None:
    registry = Registry(LastSigned(document=mandate(), expired=False))
    last, replaced = reader(registry), mandate(valid_until=NOW + timedelta(days=5))
    assert last.read()
    registry.signed = [LastSigned(document=replaced, expired=False)]
    assert last.read() and last.last_read() == replaced
    registry.signed = []
    assert last.read() and last.last_read() is None
