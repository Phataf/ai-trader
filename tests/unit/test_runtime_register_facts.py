"""Faits du registre du service (PR-A1, ADR 0044) : ``traderia.runtime.control_facts.RegisterFactsReader``.

Il lit, pour un compte et sans intention : le dernier mandat signé qui cite ce compte, même expiré
(``DocumentRegistry.last_signed_entries`` puis la règle ``register_mandate_for_account``), et les propriétaires des
commandes du compte. Règles :

- une lecture qui échoue (``OSError``, ``ChainIntegrityError``) rend ``None`` pour ce seul fait ; toute autre erreur
  remonte ;
- ``mandate_expired`` vient de la règle ; sans mandat, il vaut ``False`` et la mise à jour s'arrête avant de le lire
  (``MANDATE_MISSING``) ;
- les mesures n'ont pas de producteur : ``None``. Avec une position ouverte, la mise à jour s'arrête alors sur
  ``EXPOSURE_UNKNOWN`` (limite écrite, épinglée ici pour qu'elle ne change pas en silence).

Changement de mandat : m1 expiré cite encore le compte, m2 en vigueur aussi. La mise à jour du registre s'arrête
(``MANDATE_MISSING``) ; le jugement lit toujours m2, seul mandat en vigueur. « Préférer celui en vigueur » n'est pas
codé : c'est une question au propriétaire.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.control_service_support import OPENED, A, World, keeper_of, refresher_of, signed
from tests.factories import NOW, intent, mandate
from tests.unit.test_runtime_control_facts import SETTINGS, Sources
from traderia.control.registry import DocumentRegistry, LastSigned, mandate_registry
from traderia.control_service.outcomes import NotJudgedCode, NotRefreshed, Refreshed
from traderia.control_service.ports import RegisterFacts, RegisterFactsPort
from traderia.core.contracts import Mandate
from traderia.core.ports import FixedClock
from traderia.core.signing import seal
from traderia.runtime.control_facts import ControlFactsReader, RegisterFactsReader
from traderia.storage.chained_log import ChainIntegrityError

pytestmark = pytest.mark.unit

OWNER = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key()}


@dataclass
class Fake:
    clock: FixedClock = field(default_factory=lambda: FixedClock(NOW))
    signed: list[LastSigned[Mandate]] = field(default_factory=list)
    owners: dict[UUID, str] = field(default_factory=dict)
    failing: dict[str, Exception] = field(default_factory=dict)
    asked: list[tuple[str, Any]] = field(default_factory=list)

    def _read[T](self, name: str, argument: Any, value: Callable[[], T]) -> T:
        self.asked.append((name, argument))
        if name in self.failing:
            raise self.failing[name]
        return value()

    def last_signed_entries(self, now: datetime) -> list[LastSigned[Mandate]]:
        return self._read("mandates", now, lambda: list(self.signed))

    def command_owners(self, account_ref: str) -> dict[UUID, str]:
        return self._read("owners", account_ref, lambda: dict(self.owners))


def reader(fake: Fake) -> RegisterFactsReader:
    return RegisterFactsReader(mandates=fake, owners=fake, clock=fake.clock)


def last(mandate_id: str, *accounts: str, expired: bool = False) -> LastSigned[Mandate]:
    return LastSigned(document=mandate(mandate_id=mandate_id, account_refs=accounts), expired=expired)


def test_the_reader_is_a_register_facts_port() -> None:
    port: RegisterFactsPort = reader(Fake())
    assert isinstance(port, RegisterFactsReader)


@pytest.mark.parametrize("expired", [False, True], ids=["in-force", "expired"])
def test_the_mandate_is_the_last_signed_one_citing_the_account(expired: bool) -> None:
    fake = Fake()
    mine = last("m1-demo", "xm-demo-a", expired=expired)
    fake.signed = [mine, last("m2-demo", "xm-demo-b")]
    command_id = uuid4()
    fake.owners = {command_id: "m1-demo"}
    facts = reader(fake).register_facts("xm-demo-a", frozenset({"XAUUSD"}))
    assert facts == RegisterFacts(
        mandate=mine.document, command_owners={command_id: "m1-demo"}, measures=None, mandate_expired=expired
    )
    assert ("mandates", NOW) in fake.asked
    assert ("owners", "xm-demo-a") in fake.asked


@pytest.mark.parametrize(
    "signed_entries",
    [[], [last("m1-demo", "xm-demo-a", expired=True), last("m2-demo", "xm-demo-a")]],
    ids=["none", "two"],
)
def test_no_mandate_or_two_give_none_and_not_expired(signed_entries: list[LastSigned[Mandate]]) -> None:
    fake = Fake()
    fake.signed = signed_entries
    facts = reader(fake).register_facts("xm-demo-a", frozenset())
    assert facts.mandate is None
    assert facts.mandate_expired is False


@pytest.mark.parametrize("failing", ["mandates", "owners"])
@pytest.mark.parametrize(
    "error",
    [ChainIntegrityError("registre altéré"), OSError("lecture impossible")],
    ids=["chain", "os"],
)
def test_a_failed_read_gives_none_for_that_fact_only(failing: str, error: Exception) -> None:
    fake = Fake()
    fake.signed = [last("m1-demo", "xm-demo-a")]
    fake.owners = {uuid4(): "m1-demo"}
    fake.failing = {failing: error}
    facts = reader(fake).register_facts("xm-demo-a", frozenset())
    values: dict[str, object] = {"mandates": facts.mandate, "owners": facts.command_owners}
    assert values[failing] is None
    assert all(value is not None for name, value in values.items() if name != failing)
    if failing == "mandates":
        assert facts.mandate_expired is False


def test_an_error_that_is_not_a_read_failure_is_never_swallowed() -> None:
    fake = Fake()
    fake.failing = {"owners": ValueError("défaut de programmation")}
    with pytest.raises(ValueError, match="défaut de programmation"):
        reader(fake).register_facts("xm-demo-a", frozenset())


# --- dans le service : changement de mandat, et mesures absentes -----------------------------------------------------


@dataclass
class Owners:
    mapping: dict[UUID, str]

    def command_owners(self, account_ref: str) -> dict[UUID, str]:
        return dict(self.mapping)


@dataclass
class RegistryWorld(World):
    """Le monde de test du service, dont les faits du registre viennent du lecteur de la racine."""

    reader: RegisterFactsReader | None = None

    def register_facts(self, account_ref: str, symbols: frozenset[str]) -> RegisterFacts:
        assert self.reader is not None
        self._called("register_facts", symbols)
        return self.reader.register_facts(account_ref, symbols)


def registered(registry: DocumentRegistry[Mandate], doc: Mandate, at: datetime) -> None:
    registry.register(seal(doc, OWNER, "owner-2026", at - timedelta(hours=1)), KEYS, now=at)


def world_on(registry: DocumentRegistry[Mandate], current: Mandate) -> RegistryWorld:
    world = RegistryWorld(mandate=current)
    world.reader = RegisterFactsReader(
        mandates=registry, owners=Owners({world.command: current.mandate_id}), clock=world.clock
    )
    return world


def test_during_a_change_of_mandate_the_refresh_stops_and_the_judge_reads_the_one_in_force(tmp_path: Path) -> None:
    registry = mandate_registry(tmp_path / "m.jsonl")
    old = signed(mandate_id="m1-demo", valid_until=NOW - timedelta(minutes=1))
    new = signed(mandate_id="m2-demo")
    registered(registry, old, OPENED)
    registered(registry, new, OPENED + timedelta(minutes=1))
    world = world_on(registry, new)

    result = refresher_of(world, keeper_of(world)).refresh(A)
    assert isinstance(result, NotRefreshed), result
    assert result.code is NotJudgedCode.MANDATE_MISSING

    sources = Sources(clock=world.clock)
    judged = ControlFactsReader(
        mandates=registry,
        owners=sources,
        kill_switch=sources,
        history=sources,
        settings=SETTINGS,
        clock=world.clock,
    ).control_facts(intent(account_ref=A), frozenset())
    assert judged.mandate is not None
    assert judged.mandate.mandate == new


def test_without_measures_a_held_position_stops_the_refresh_on_unknown_exposure(tmp_path: Path) -> None:
    registry = mandate_registry(tmp_path / "m.jsonl")
    current = signed()
    registered(registry, current, OPENED)
    world = world_on(registry, current)
    refresher = refresher_of(world, keeper_of(world))
    assert isinstance(refresher.refresh(A), Refreshed)  # aucune position : rien à évaluer
    world.open()
    world.clock.advance(5)
    result = refresher.refresh(A)
    assert isinstance(result, NotRefreshed), result
    assert result.code is NotJudgedCode.EXPOSURE_UNKNOWN
