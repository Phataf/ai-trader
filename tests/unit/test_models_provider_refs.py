"""Registre des identifiants de requête du fournisseur : suites de la n° 75 (V25, tâche 3), avant toute activation.

1. Aucune divulgation : ni ``repr``, ni la sérialisation, ni les journaux ne montrent un identifiant.
2. Erreur du registre : un échec d'écriture de la référence ne fait perdre aucune comptabilisation et ne déclenche
   aucune nouvelle requête ; le coût s'inscrit indépendamment, et la référence est marquée inconnue.
3. Associations contradictoires : deux identifiants pour un même appel sont détectés et signalés ; aucun n'est écrasé.
4. Redémarrage : les références se relisent, et une facture incertaine reste rapprochable plus tard.

Aucun réseau : ``httpx.MockTransport``. Les identifiants sont fictifs.
"""

from __future__ import annotations

import json
import pickle
from collections.abc import Callable
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from structlog.testing import capture_logs

from traderia.core.contracts.models import ModelBudgetPolicy, ModelRegistry
from traderia.core.ports import FixedClock
from traderia.models_gateway.budget import InMemoryBudgetLedger
from traderia.models_gateway.caps import ModelSpendAuthorization
from traderia.models_gateway.gateway import GatewaySettings, ModelGateway
from traderia.models_gateway.providers.anthropic import AnthropicAdapter
from traderia.models_gateway.providers.base import ProviderResult
from traderia.models_gateway.reconcilable import Reconcilable, reconcilable
from traderia.models_gateway.schemas import OutputSchemaRegistry
from traderia.models_gateway.sinks import (
    InMemoryCallSink,
    InMemoryCostSink,
    InMemoryProviderRefSink,
    InMemoryResponseArchive,
    ProviderRefEntry,
    RefOutcome,
)

from .test_models_gateway import OPEN_TEST_GATE
from .test_models_provider_request_id import RID, client, err, reply
from .test_models_safeguards import KEY, NOW, SHEET, SONNET, USD, SpySecrets, ask

pytestmark = pytest.mark.unit

OTHER = "req_test_0002"
THIRD = "req_test_0003"


class FailingRefSink:
    """Registre qui échoue à l'écriture ; son message cite l'identifiant, pour prouver qu'il n'est jamais recopié."""

    def __init__(self, *, unknown_fails: bool = False) -> None:
        self.unknown_fails = unknown_fails
        self.marked_unknown: list[UUID] = []

    def record_ref(self, call_id: UUID, provider_request_id: str) -> RefOutcome:
        raise RuntimeError(f"écriture impossible pour {provider_request_id}")

    def mark_unknown(self, call_id: UUID) -> None:
        if self.unknown_fails:
            raise RuntimeError(f"marquage impossible pour {call_id} ({RID})")
        self.marked_unknown.append(call_id)


class FailingThenMarking:
    """L'écriture échoue ; le marquage « inconnue » arrive dans un registre réel."""

    def __init__(self, inner: InMemoryProviderRefSink) -> None:
        self.inner = inner

    def record_ref(self, call_id: UUID, provider_request_id: str) -> RefOutcome:
        raise RuntimeError("écriture impossible")

    def mark_unknown(self, call_id: UUID) -> None:
        self.inner.mark_unknown(call_id)


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("slow", request=request)


class ConflictingRefSink:
    def record_ref(self, call_id: UUID, provider_request_id: str) -> RefOutcome:
        del call_id, provider_request_id
        return "CONFLICT"

    def mark_unknown(self, call_id: UUID) -> None:
        raise AssertionError("un conflit n'est pas une référence inconnue")


class RefRig:
    def __init__(self, handler: Callable[[httpx.Request], httpx.Response], refs: Any) -> None:
        self.sent: list[httpx.Request] = []

        def counted(req: httpx.Request) -> httpx.Response:
            self.sent.append(req)
            return handler(req)

        self.policy = ModelBudgetPolicy(policy_version=1, per_request_max_usd=USD, global_daily_usd=USD)
        self.amount = ModelSpendAuthorization(
            paid_daily_usd_authorized=USD, decided_on=NOW.date(), decided_by="OWNER", note="montant fictif"
        )
        self.ledger = InMemoryBudgetLedger(self.policy, self.amount)
        self.calls = InMemoryCallSink()
        self.costs = InMemoryCostSink()
        self.gateway = ModelGateway(
            registry=ModelRegistry(registry_version=1, entries=(SONNET,)),
            ledger=self.ledger,
            adapters={"anthropic": AnthropicAdapter(client(counted))},
            secrets=SpySecrets(),
            schemas=OutputSchemaRegistry(),
            clock=FixedClock(NOW),
            call_sink=self.calls,
            cost_sink=self.costs,
            archive=InMemoryResponseArchive(),
            per_request_max_usd=USD,
            spend_gate=OPEN_TEST_GATE,
            settings=GatewaySettings(max_attempts_per_model=3),
            sleep=lambda _: None,
            tariffs=SHEET,
            provider_ref_sink=refs,
        )


def _filled() -> tuple[InMemoryProviderRefSink, UUID, UUID, UUID]:
    sink = InMemoryProviderRefSink()
    known, conflicting, unknown = uuid4(), uuid4(), uuid4()
    sink.record_ref(known, RID)
    sink.record_ref(conflicting, OTHER)
    sink.record_ref(conflicting, THIRD)
    sink.mark_unknown(unknown)
    return sink, known, conflicting, unknown


def _shown(value: object) -> str:
    return f"{value!r} {value!s}"


# --- 1. aucune divulgation --------------------------------------------------------------------------------------------


def test_the_registry_shows_counts_never_identifiers() -> None:
    sink, *_ = _filled()
    shown = _shown(sink)
    assert RID not in shown and OTHER not in shown and THIRD not in shown
    assert "known=2" in shown and "conflicts=1" in shown and "unknown=1" in shown


def test_an_entry_never_shows_its_identifier() -> None:
    sink, *_ = _filled()
    for entry in sink.snapshot():
        shown = _shown(entry)
        assert RID not in shown and OTHER not in shown and THIRD not in shown
        assert str(entry.call_id) in shown and entry.state in shown


def test_a_provider_result_never_shows_its_identifier() -> None:
    result = ProviderResult(text="", input_tokens=1, output_tokens=1, provider_request_id=RID)
    assert RID not in _shown(result)


@pytest.mark.parametrize("dump", [pickle.dumps, json.dumps], ids=["pickle", "json"])
def test_the_registry_and_its_entries_cannot_be_serialized_by_accident(dump: Callable[[Any], Any]) -> None:
    sink, *_ = _filled()
    refused = "ne se sérialise pas" if dump is pickle.dumps else "not JSON serializable"
    with pytest.raises(TypeError, match=refused):
        dump(sink)
    for entry in sink.snapshot():
        with pytest.raises(TypeError, match=refused):
            dump(entry)


def test_a_reconcilable_call_never_shows_its_identifier() -> None:
    refs = InMemoryProviderRefSink()
    rig = RefRig(lambda _: reply(429, err("rate_limit_error")), refs)
    assert not rig.gateway.complete(ask()).ok
    (call,) = reconcilable(rig.calls.records, refs)
    assert RID not in _shown(call)
    with pytest.raises(TypeError):
        pickle.dumps(call)


def test_the_gateway_logs_carry_no_identifier_on_failure_or_conflict() -> None:
    with capture_logs() as logs:
        assert RefRig(lambda _: reply(200), FailingRefSink()).gateway.complete(ask()).ok
        assert RefRig(lambda _: reply(200), FailingRefSink(unknown_fails=True)).gateway.complete(ask()).ok
        assert RefRig(lambda _: reply(200), ConflictingRefSink()).gateway.complete(ask()).ok
    events = [log["event"] for log in logs]
    assert {"provider_ref_unrecorded", "provider_ref_unknown_unrecorded", "provider_ref_conflict"} <= set(events)
    assert RID not in repr(logs) and "écriture impossible" not in repr(logs)


# --- 2. erreur du registre --------------------------------------------------------------------------------------------


def test_a_failing_registry_loses_no_accounting_and_sends_nothing_again() -> None:
    refs = FailingRefSink()
    rig = RefRig(lambda _: reply(200), refs)
    assert rig.gateway.complete(ask()).ok
    (record,) = rig.calls.records
    assert len(rig.sent) == 1
    assert record.billing == "BILLED" and record.cost_usd > 0
    assert [entry.amount_usd for entry in rig.costs.entries] == [record.cost_usd]
    assert rig.ledger.pending_reservations() == 0
    assert refs.marked_unknown == [record.call_id]


@pytest.mark.parametrize("status", [429, 503, 529])
def test_an_uncertain_call_keeps_its_full_charge_when_the_registry_fails(status: int) -> None:
    refs = FailingRefSink()
    rig = RefRig(lambda _: reply(status, err("overloaded_error")), refs)
    assert not rig.gateway.complete(ask()).ok
    (record,) = rig.calls.records
    assert len(rig.sent) == 1  # aucune nouvelle requête vers le fournisseur
    assert record.billing == "UNCERTAIN" and record.cost_usd == record.reserved_usd > 0
    assert [entry.amount_usd for entry in rig.costs.entries] == [record.cost_usd]
    assert refs.marked_unknown == [record.call_id]


def test_when_even_marking_unknown_fails_the_accounting_stands() -> None:
    rig = RefRig(lambda _: reply(200), FailingRefSink(unknown_fails=True))
    with capture_logs() as logs:
        assert rig.gateway.complete(ask()).ok
    (record,) = rig.calls.records
    assert len(rig.sent) == 1 and len(rig.costs.entries) == 1
    assert [log["call_id"] for log in logs if log["event"].startswith("provider_ref_")] == [str(record.call_id)] * 2


def test_an_identifier_the_guard_flags_is_marked_unknown() -> None:
    refs = InMemoryProviderRefSink()
    rig = RefRig(lambda _: reply(200, rid=KEY), refs)
    assert rig.gateway.complete(ask()).ok
    (record,) = rig.calls.records
    assert refs.state(record.call_id) == "UNKNOWN" and refs.refs == {}


def test_a_late_identifier_resolves_an_unknown_reference_but_unknown_never_erases_a_known_one() -> None:
    sink = InMemoryProviderRefSink()
    late, known = uuid4(), uuid4()
    sink.mark_unknown(late)
    assert sink.record_ref(late, RID) == "RECORDED" and sink.state(late) == "KNOWN"
    sink.record_ref(known, OTHER)
    sink.mark_unknown(known)
    assert sink.state(known) == "KNOWN" and sink.refs[known] == OTHER
    assert sink.unknown == frozenset() and len(sink.snapshot()) == 2


# --- 3. associations contradictoires ----------------------------------------------------------------------------------


def test_a_second_identifier_for_the_same_call_is_detected_and_overwrites_nothing() -> None:
    sink = InMemoryProviderRefSink()
    call_id = uuid4()
    assert sink.record_ref(call_id, RID) == "RECORDED"
    assert sink.record_ref(call_id, RID) == "ALREADY"
    assert sink.record_ref(call_id, OTHER) == "CONFLICT"
    assert sink.record_ref(call_id, OTHER) == "CONFLICT"
    assert sink.record_ref(call_id, THIRD) == "CONFLICT"
    assert sink.refs[call_id] == RID  # le premier reste
    assert sink.conflicts == {call_id: (OTHER, THIRD)}  # chacun gardé une fois, dans l'ordre d'arrivée
    assert sink.state(call_id) == "CONFLICT"


def test_the_gateway_signals_a_conflict_with_the_call_only() -> None:
    rig = RefRig(lambda _: reply(200), ConflictingRefSink())
    with capture_logs() as logs:
        assert rig.gateway.complete(ask()).ok
    (record,) = rig.calls.records
    (conflict,) = [log for log in logs if log["event"] == "provider_ref_conflict"]
    assert conflict["call_id"] == str(record.call_id) and conflict["log_level"] == "warning"


# --- 4. redémarrage et réconciliation tardive -------------------------------------------------------------------------


def test_references_are_read_back_after_a_restart() -> None:
    sink, known, conflicting, unknown = _filled()
    restored = InMemoryProviderRefSink.from_entries(sink.snapshot())
    for call_id in (known, conflicting, unknown, uuid4()):
        assert restored.state(call_id) == sink.state(call_id)
    assert restored.refs == sink.refs and restored.conflicts == sink.conflicts and restored.unknown == sink.unknown


@pytest.mark.parametrize(
    "entries",
    [
        "duplicate",
        "known-without-identifier",
        "unknown-with-identifier",
    ],
)
def test_a_corrupt_snapshot_is_refused(entries: str) -> None:
    call_id = uuid4()
    with pytest.raises(ValueError, match="référence"):
        if entries == "duplicate":
            InMemoryProviderRefSink.from_entries(
                (ProviderRefEntry(call_id, "KNOWN", RID), ProviderRefEntry(call_id, "KNOWN", OTHER))
            )
        elif entries == "known-without-identifier":
            ProviderRefEntry(call_id, "KNOWN", None)
        else:
            ProviderRefEntry(call_id, "UNKNOWN", RID)


def test_an_uncertain_bill_stays_reconcilable_after_a_restart() -> None:
    refs = InMemoryProviderRefSink()
    rig = RefRig(lambda _: reply(529, err("overloaded_error")), refs)
    assert not rig.gateway.complete(ask()).ok
    billed = RefRig(lambda _: reply(200), refs)
    assert billed.gateway.complete(ask()).ok  # un appel abouti n'est pas à rapprocher
    (record,) = rig.calls.records
    # redémarrage : journal des appels et registre relus ; le grand livre se reconstruit depuis le journal
    restored_refs = InMemoryProviderRefSink.from_entries(refs.snapshot())
    ledger = InMemoryBudgetLedger(rig.policy, rig.amount)
    ledger.restore(rig.calls.records)
    assert ledger.spent(("global", NOW.date().isoformat())) == record.cost_usd == record.reserved_usd
    (call,) = reconcilable([*rig.calls.records, *billed.calls.records], restored_refs)
    assert call == Reconcilable(
        call_id=record.call_id,
        request_id=record.request_id,
        model_ref=record.model_ref,
        started_at=record.started_at,
        finished_at=record.finished_at,
        reserved_usd=record.reserved_usd,
        charged_usd=record.cost_usd,
        ref_state="KNOWN",
        provider_request_id=RID,
    )


def test_an_uncertain_call_without_a_known_reference_stays_reconcilable_by_its_window() -> None:
    absent_refs = InMemoryProviderRefSink()
    timed_out = RefRig(_timeout, absent_refs)
    assert not timed_out.gateway.complete(ask()).ok
    unknown_refs = InMemoryProviderRefSink()
    failed = RefRig(lambda _: reply(503, err("overloaded_error")), FailingThenMarking(unknown_refs))
    assert not failed.gateway.complete(ask()).ok
    for rig, refs, state in ((timed_out, absent_refs, "ABSENT"), (failed, unknown_refs, "UNKNOWN")):
        (record,) = rig.calls.records
        (call,) = reconcilable(rig.calls.records, InMemoryProviderRefSink.from_entries(refs.snapshot()))
        assert call.ref_state == state and call.provider_request_id is None
        assert (call.call_id, call.model_ref, call.started_at) == (record.call_id, record.model_ref, NOW)
        assert call.charged_usd == call.reserved_usd > Decimal(0)
