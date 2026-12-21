"""Faits de contrôle du service (PR-A1, ADR 0044) : ``traderia.runtime.control_facts.ControlFactsReader``.

Il lit, pour une intention : le mandat en vigueur qui cite son compte avec l'empreinte de son enveloppe, les
propriétaires des commandes du compte et l'état de l'arrêt d'urgence. Règles du port (``control_service/ports.py``) :

- un fait vaut ``None`` quand sa lecture échoue, jamais vide ni une valeur par défaut ; les autres faits restent lus ;
- chaque fait garde l'heure de **sa** lecture, sur l'horloge injectée ;
- une erreur qui n'est pas une erreur de lecture remonte telle quelle : rien n'est avalé en silence.

Le choix du mandat d'un compte reste la règle du contrôle (``traderia.control.boundaries.mandate_for_account``) :
aucun mandat, ou plusieurs en vigueur pour le même compte, donnent ``None``.

Les faits sans producteur sur ``main`` (intégrité, calendrier, mesures) valent ``None`` tant qu'aucun producteur
n'est remis à l'adaptateur. Les intentions passées ont leurs tests dans ``test_runtime_control_facts_history.py`` ;
les entrées sans issue et les sorties dues viennent dans des incréments séparés.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.factories import NOW, intent, mandate
from tests.unit.test_compliance_rules import POLICY
from traderia.control.registry import RegistryEntry
from traderia.control.risk.assemble import KillSwitchReading, MandateReading
from traderia.control_service.judge import JudgeSettings
from traderia.control_service.ports import ControlFactsPort
from traderia.core.contracts import KillSwitchLevel, KillSwitchState, Mandate
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.control_facts import ControlFactsReader
from traderia.storage.chained_log import ChainIntegrityError
from traderia.storage.db.records import IntentRecords

pytestmark = pytest.mark.unit

SHA_A = "a" * 64
SHA_B = "b" * 64
SETTINGS = JudgeSettings(environment=EnvironmentKind.SIMULATION, policy=POLICY)


def entry(document: Mandate, sha: str) -> RegistryEntry[Mandate]:
    return RegistryEntry(
        seq=1,
        doc_id=document.mandate_id,
        version=document.version,
        document=document,
        envelope_sha256=sha,
        content_sha256="c" * 64,
        key_id="owner-2026",
        signed_at=NOW - timedelta(hours=1),
        received_at=NOW,
        effective_at=NOW,
        immediate=True,
    )


@dataclass
class Sources:
    clock: FixedClock = field(default_factory=lambda: FixedClock(NOW))
    entries: list[RegistryEntry[Mandate]] = field(default_factory=list)
    owners: dict[UUID, str] = field(default_factory=dict)
    kill: KillSwitchState | None = None
    records: IntentRecords = field(default_factory=lambda: IntentRecords(intents=(), commanded=frozenset()))
    failing: dict[str, Exception] = field(default_factory=dict)
    asked: list[tuple[str, Any]] = field(default_factory=list)
    step: float = 0.0  # secondes ajoutées à l'horloge par chaque lecture

    def _read[T](self, name: str, argument: Any, value: Callable[[], T]) -> T:
        self.asked.append((name, argument))
        self.clock.advance(self.step)
        if name in self.failing:
            raise self.failing[name]
        return value()

    def in_force_entries(self, now: datetime) -> list[RegistryEntry[Mandate]]:
        return self._read("mandates", now, lambda: list(self.entries))

    def command_owners(self, account_ref: str) -> dict[UUID, str]:
        return self._read("owners", account_ref, lambda: dict(self.owners))

    def state(self, account_ref: str) -> KillSwitchState | None:
        return self._read("kill_switch", account_ref, lambda: self.kill)

    def intent_history(self, account_ref: str, *, since: datetime, now: datetime) -> IntentRecords:
        return self._read("history", (account_ref, since, now), lambda: self.records)


def reader(sources: Sources, settings: JudgeSettings = SETTINGS) -> ControlFactsReader:
    return ControlFactsReader(
        mandates=sources,
        owners=sources,
        kill_switch=sources,
        history=sources,
        settings=settings,
        clock=sources.clock,
    )


def test_the_reader_is_a_control_facts_port() -> None:
    port: ControlFactsPort = reader(Sources())
    assert isinstance(port, ControlFactsReader)


def test_the_mandate_is_the_one_in_force_citing_the_account_with_its_envelope_hash() -> None:
    sources = Sources()
    sources.entries = [
        entry(mandate(mandate_id="m1-demo", account_refs=("xm-demo-a",)), SHA_A),
        entry(mandate(mandate_id="m2-demo", account_refs=("xm-demo-b",)), SHA_B),
    ]
    facts = reader(sources).control_facts(intent(account_ref="xm-demo-a"), frozenset({"XAUUSD"}))
    assert facts.mandate == MandateReading(mandate=sources.entries[0].document, sha256=SHA_A)
    assert sources.asked[0] == ("mandates", NOW)


@pytest.mark.parametrize(
    "citing",
    [(), ("m1-demo", "m2-demo")],
    ids=["none", "ambiguous"],
)
def test_no_mandate_or_two_mandates_for_the_account_give_none(citing: tuple[str, ...]) -> None:
    sources = Sources()
    sources.entries = [entry(mandate(mandate_id=m, account_refs=("xm-demo-a",)), SHA_A) for m in citing]
    sources.entries.append(entry(mandate(mandate_id="m9-demo", account_refs=("xm-demo-b",)), SHA_B))
    assert reader(sources).control_facts(intent(account_ref="xm-demo-a"), frozenset()).mandate is None


def test_the_owners_are_those_of_the_intent_account() -> None:
    sources = Sources()
    command_id = uuid4()
    sources.owners = {command_id: "m1-demo"}
    facts = reader(sources).control_facts(intent(account_ref="xm-demo-a"), frozenset())
    assert facts.command_owners == {command_id: "m1-demo"}
    assert ("owners", "xm-demo-a") in sources.asked


@pytest.mark.parametrize(
    "kill", [None, KillSwitchState(level=KillSwitchLevel.NONE, since=NOW)], ids=["unknown", "none"]
)
def test_the_kill_switch_reading_keeps_its_own_read_time(kill: KillSwitchState | None) -> None:
    sources = Sources(step=1.0)
    sources.kill = kill
    facts = reader(sources).control_facts(intent(account_ref="xm-demo-a"), frozenset())
    assert ("kill_switch", "xm-demo-a") in sources.asked
    assert facts.kill_switch is not None
    assert facts.kill_switch.account_ref == "xm-demo-a"
    assert facts.kill_switch.state == kill  # « ne sait pas répondre » reste None, jamais « aucun arrêt »
    reads = [name for name, _ in sources.asked]
    # l'heure de lecture est celle qui suit la lecture de l'arrêt d'urgence, pas la fin de toutes les lectures
    assert facts.kill_switch.read_at == NOW + timedelta(seconds=reads.index("kill_switch") + 1)


@pytest.mark.parametrize("failing", ["mandates", "owners", "kill_switch"])
@pytest.mark.parametrize(
    "error",
    [ChainIntegrityError("registre altéré"), OSError("lecture impossible")],
    ids=["chain", "os"],
)
def test_a_failed_read_gives_none_for_that_fact_only(failing: str, error: Exception) -> None:
    sources = Sources()
    sources.entries = [entry(mandate(account_refs=("xm-demo-a",)), SHA_A)]
    sources.owners = {uuid4(): "m1-demo"}
    sources.kill = KillSwitchState(level=KillSwitchLevel.NONE, since=NOW)
    sources.failing = {failing: error}
    facts = reader(sources).control_facts(intent(account_ref="xm-demo-a"), frozenset())
    values: dict[str, object] = {
        "mandates": facts.mandate,
        "owners": facts.command_owners,
        "kill_switch": facts.kill_switch,
    }
    assert values[failing] is None
    assert all(value is not None for name, value in values.items() if name != failing)


def test_an_error_that_is_not_a_read_failure_is_never_swallowed() -> None:
    sources = Sources()
    sources.failing = {"owners": ValueError("défaut de programmation")}
    with pytest.raises(ValueError, match="défaut de programmation"):
        reader(sources).control_facts(intent(), frozenset())


def test_facts_without_a_producer_are_none_never_empty() -> None:
    facts = reader(Sources()).control_facts(intent(), frozenset({"XAUUSD"}))
    assert facts.integrity is None
    assert facts.calendar is None
    assert facts.measures is None


def test_the_kill_switch_reading_type_is_the_risk_engine_one() -> None:
    sources = Sources()
    facts = reader(sources).control_facts(intent(), frozenset())
    assert isinstance(facts.kill_switch, KillSwitchReading)
