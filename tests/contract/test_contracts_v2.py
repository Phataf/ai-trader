"""Contrats v2 (ADR 0034) et décisions de statut signées (ADR 0036).

- les sept contrats en version 2 admettent ``SIMULATED`` en démo, rien d'autre ne change ;
- chaque combinaison mode × provenance est éprouvée ;
- un document signé sous une version antérieure reste vérifiable, sans être modifié, converti ni re-signé ;
- une décision de statut du propriétaire couvre la décision, la stratégie et sa version exacte, l'empreinte de sa
  spécification, sa fenêtre de validité et l'anti-rejeu ; elle ne vaut que pour la démo.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from pydantic import ValidationError

from tests import factories
from tests.contract.test_journal import deal, trade
from tests.contract.test_ledger import entry
from tests.factories import NOW
from traderia.core.contracts import (
    DEMO_EXECUTION_ORIGINS,
    DRAFT_V0,
    FROZEN_V1,
    KNOWN_SIGNED_VERSIONS,
    AccountSnapshot,
    CommandStatus,
    ContractModel,
    DataOrigin,
    DatasetDescriptor,
    DealRecord,
    ExecutionReport,
    ExperimentSpec,
    GuardianConfig,
    GuardianRules,
    GuardianStatus,
    Heartbeat,
    LedgerEntry,
    Mandate,
    RateLimitPolicy,
    SignedEnvelope,
    StrategyStatusChange,
    StrategyStatusDecision,
    SymbolSpec,
    TradeIntent,
    TradeRecord,
    TradingMode,
    ValidationStatus,
    documents,
    execution_origin_allowed,
    status_change_refusals,
)
from traderia.core.signing import (
    SignatureError,
    canonical_json,
    open_envelope,
    seal,
    verify_archived_envelope,
)

pytestmark = pytest.mark.contract

V2_CONTRACTS: tuple[type[ContractModel], ...] = (
    TradeIntent,
    ExecutionReport,
    GuardianConfig,
    GuardianRules,
    GuardianStatus,
    Heartbeat,
    AccountSnapshot,
    DealRecord,
    TradeRecord,
    LedgerEntry,
    SymbolSpec,
)

# Version 2 pour une autre raison que l'ADR 0034 : ADR 0040 et amendement de l'ADR 0024, approuvés le 2026-12-14 ;
# ADR 0047 (accord du propriétaire du 2026-12-18) : ExperimentSpec, champ facultatif random_witness ;
# ADR 0053 (option B) : DatasetDescriptor, champ companion_files.
# ADR 0051 (protocole 2 du gardien) : la version qualifiée entre dans le mandat, et les fichiers du gardien changent
# de forme.
OTHER_V2: tuple[type[ContractModel], ...] = (
    RateLimitPolicy,
    ExperimentSpec,
    DatasetDescriptor,
    Mandate,
    GuardianRules,
    GuardianConfig,
    GuardianStatus,
    Heartbeat,
)

OWNER = Ed25519PrivateKey.generate()
GATE = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER.public_key(), "gate-2026": GATE.public_key()}
SPEC_SHA = "5e" * 32
HEAD = UUID("01900000-0000-7000-8000-000000000001")


# --- versions ------------------------------------------------------------------------------------------------------


def test_exactly_the_seven_contracts_and_the_envelope_move_to_version_2() -> None:
    at_two = {model for model in FROZEN_V1 + DRAFT_V0 if model.CONTRACT_VERSION == 2}
    assert at_two == {*V2_CONTRACTS, *OTHER_V2}
    assert SignedEnvelope.CONTRACT_VERSION == 4  # ADR 0049 : type RecettePhasePlan admis, format signé inchangé
    assert all(model.CONTRACT_VERSION in (1, 2) for model in FROZEN_V1 + DRAFT_V0 if model is not SignedEnvelope)


def test_known_signed_versions_cover_every_signed_type_and_its_current_version() -> None:
    assert set(KNOWN_SIGNED_VERSIONS) == set(documents.SIGNER_ROLE_BY_DOC_TYPE)
    for name, versions in KNOWN_SIGNED_VERSIONS.items():
        model = next(m for m in FROZEN_V1 if m.__name__ == name)
        assert model.CONTRACT_VERSION in versions


# --- mode × provenance ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", list(TradingMode))
@pytest.mark.parametrize("origin", list(DataOrigin))
def test_the_single_execution_rule(mode: TradingMode, origin: DataOrigin) -> None:
    expected = origin is DataOrigin.XM_REAL if mode is TradingMode.REAL else origin in DEMO_EXECUTION_ORIGINS
    assert execution_origin_allowed(mode, origin) is expected
    assert not execution_origin_allowed(mode, DataOrigin.EXTERNAL_HISTORICAL)


def _report(**over: Any) -> ExecutionReport:
    base: dict[str, Any] = dict(
        report_id=uuid4(),
        command_id=uuid4(),
        reported_at=NOW,
        account_ref="xm-demo-a",
        mode=TradingMode.DEMO,
        status=CommandStatus.REJECTED,
        data_origin=DataOrigin.SIMULATED,
    )
    base.update(over)
    return ExecutionReport.model_validate(base)


DEMO_BUILDERS: dict[str, Callable[..., Any]] = {
    "TradeIntent": factories.intent,
    "ExecutionReport": _report,
    "AccountSnapshot": factories.account,
    "DealRecord": deal,
    "TradeRecord": trade,
}


@pytest.mark.parametrize("name", sorted(DEMO_BUILDERS))
@pytest.mark.parametrize("origin", list(DataOrigin))
def test_demo_contracts_accept_xm_demo_and_simulated_only(name: str, origin: DataOrigin) -> None:
    build = DEMO_BUILDERS[name]
    if origin in DEMO_EXECUTION_ORIGINS:
        assert build(data_origin=origin).data_origin is origin
    else:
        with pytest.raises(ValidationError, match="incohérent avec le mode"):
            build(data_origin=origin)


@pytest.mark.parametrize("name", sorted(DEMO_BUILDERS))
def test_real_mode_never_accepts_simulated(name: str) -> None:
    real = dict(mode=TradingMode.REAL, account_ref="xm-real-test")
    assert DEMO_BUILDERS[name](**real, data_origin=DataOrigin.XM_REAL).data_origin is DataOrigin.XM_REAL
    for origin in (DataOrigin.SIMULATED, DataOrigin.XM_DEMO, DataOrigin.EXTERNAL_HISTORICAL):
        with pytest.raises(ValidationError, match="incohérent avec le mode"):
            DEMO_BUILDERS[name](**real, data_origin=origin)


@pytest.mark.parametrize(
    ("build", "origin", "accepted"),
    [
        (entry, DataOrigin.XM_DEMO, True),
        (entry, DataOrigin.XM_REAL, True),
        (entry, DataOrigin.SIMULATED, True),
        (entry, DataOrigin.EXTERNAL_HISTORICAL, False),
        (factories.symbol_spec, DataOrigin.XM_DEMO, True),
        (factories.symbol_spec, DataOrigin.XM_REAL, True),
        (factories.symbol_spec, DataOrigin.SIMULATED, True),
        (factories.symbol_spec, DataOrigin.EXTERNAL_HISTORICAL, False),
    ],
)
def test_modeless_contracts_refuse_external_history(
    build: Callable[..., Any], origin: DataOrigin, accepted: bool
) -> None:
    if accepted:
        assert build(data_origin=origin).data_origin is origin
    else:
        with pytest.raises(ValidationError, match="historique externe"):
            build(data_origin=origin)


def test_qualification_still_refuses_simulated_evidence() -> None:
    with pytest.raises(ValidationError):
        factories.certificate(data_origins=(DataOrigin.SIMULATED,))


def test_a_v1_document_reads_identically_under_v2() -> None:
    """Compatibilité : un document v1 (provenance XM) est valide en v2 et se sérialise à l'identique."""
    for obj in (factories.intent(data_origin=DataOrigin.XM_DEMO), factories.account(data_origin=DataOrigin.XM_DEMO)):
        raw = obj.model_dump(mode="json")
        again = type(obj).model_validate(raw)
        assert canonical_json(again) == canonical_json(obj)


# --- documents signés archivés -------------------------------------------------------------------------------------


def test_a_document_signed_under_an_older_version_stays_verifiable_untouched(monkeypatch: pytest.MonkeyPatch) -> None:
    envelope = seal(factories.mandate(), OWNER, "owner-2026", NOW)
    before = envelope.model_dump(mode="json")
    current = open_envelope(envelope, Mandate, KEYS)

    # le contrat Mandate passe (fictivement) en version 3 : l'acceptation opérationnelle refuse la v2...
    monkeypatch.setattr(Mandate, "CONTRACT_VERSION", 3)
    with pytest.raises(SignatureError, match="obsolète"):
        open_envelope(envelope, Mandate, KEYS)
    # ... mais l'archive reste vérifiable contre la version de sa signature, en lecture seule
    archived = verify_archived_envelope(envelope, KEYS, {"Mandate": frozenset({2, 3})})
    assert archived.doc_version == 2
    assert archived.envelope_sha256 == current.envelope_sha256
    assert archived.payload_canonical == canonical_json(envelope.payload)
    assert envelope.model_dump(mode="json") == before  # ni réécrite, ni re-signée


def test_archived_verification_refuses_unknown_versions_and_tampering() -> None:
    envelope = seal(factories.mandate(), OWNER, "owner-2026", NOW)
    with pytest.raises(SignatureError, match="version de document inconnue"):
        verify_archived_envelope(envelope.model_copy(update={"doc_version": 9}), KEYS)
    tampered = envelope.model_copy(update={"payload": {**envelope.payload, "mandate_id": "autre-mandat"}})
    with pytest.raises(SignatureError, match="Ed25519"):
        verify_archived_envelope(tampered, KEYS)
    assert verify_archived_envelope(envelope, KEYS).doc_version == 2


# --- décisions de statut signées par le propriétaire ---------------------------------------------------------------


def decision(**over: Any) -> StrategyStatusDecision:
    base: dict[str, Any] = dict(
        decision_id=uuid4(),
        issued_at=NOW,
        valid_from=NOW,
        valid_until=NOW + timedelta(days=2),
        strategy_id="xau-orb",
        version="1.0.0",
        strategy_spec_sha256=SPEC_SHA,
        previous_change_id=HEAD,
        from_status=ValidationStatus.LAB_CANDIDATE,
        to_status=ValidationStatus.DEMO_ADMITTED,
        reason="critères d'entrée en démo remplis (expériences citées)",
        evidence_experiment_ids=(UUID("01900000-0000-7000-8000-0000000000e1"),),
    )
    base.update(over)
    return StrategyStatusDecision.model_validate(base)


def change_for(d: StrategyStatusDecision, **over: Any) -> StrategyStatusChange:
    changed = d.as_status_change(change_id=uuid4(), decided_at=NOW + timedelta(hours=1))
    return changed.model_copy(update=over) if over else changed


def test_the_owner_signs_a_status_decision_and_the_gate_cannot() -> None:
    d = decision()
    verified = open_envelope(seal(d, OWNER, "owner-2026", NOW), StrategyStatusDecision, KEYS)
    assert verified.document == d
    with pytest.raises(ValidationError, match="owner-"):
        seal(d, GATE, "gate-2026", NOW)


def test_a_status_decision_is_demo_only() -> None:
    assert decision().scope == "DEMO"
    with pytest.raises(ValidationError):
        decision(scope="REAL")
    assert "scope" in StrategyStatusDecision.model_fields
    assert "account_ref" not in StrategyStatusDecision.model_fields  # aucun compte réel ne peut y être nommé


@pytest.mark.parametrize(
    ("over", "message"),
    [
        (dict(valid_until=NOW + timedelta(days=8)), "7 jours"),
        (dict(valid_from=NOW - timedelta(hours=1)), "fenêtre"),
        (dict(evidence_experiment_ids=()), "cite ses expériences"),
        (dict(to_status=ValidationStatus.OFFENSIVE_QUALIFIED), "qualification offensive"),
        (
            dict(
                from_status=ValidationStatus.DEMO_ADMITTED,
                to_status=ValidationStatus.OFFENSIVE_QUALIFIED,
                certificate_ref=None,
            ),
            "certificat",
        ),
        (dict(from_status=ValidationStatus.RETIRED, to_status=ValidationStatus.SUSPENDED), "RETIRED"),
    ],
)
def test_a_status_decision_follows_the_journal_rules(over: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        decision(**over)


def test_a_matching_change_is_accepted() -> None:
    d = decision()
    assert (
        status_change_refusals(
            change_for(d), d, spec_sha256=SPEC_SHA, head_change_id=HEAD, recorded_at=NOW + timedelta(hours=1)
        )
        == ()
    )


@pytest.mark.parametrize(
    ("kwargs", "change_over", "message"),
    [
        (dict(spec_sha256="00" * 32), {}, "spécification"),
        (dict(head_change_id=uuid4()), {}, "rejeu"),
        (dict(head_change_id=None), {}, "rejeu"),
        (dict(recorded_at=NOW + timedelta(days=3)), {}, "recorded_at"),
        ({}, dict(decided_at=NOW + timedelta(days=3)), "decided_at"),
        ({}, dict(version="1.0.1"), "exactement"),
        ({}, dict(reason="autre motif"), "exactement"),
    ],
)
def test_a_change_that_departs_from_the_decision_is_refused(
    kwargs: dict[str, Any], change_over: dict[str, Any], message: str
) -> None:
    d = decision()
    args: dict[str, Any] = dict(spec_sha256=SPEC_SHA, head_change_id=HEAD, recorded_at=NOW + timedelta(hours=1))
    args.update(kwargs)
    refusals = status_change_refusals(change_for(d, **change_over), d, **args)
    assert any(message in r for r in refusals), refusals


def test_a_decision_cannot_be_replayed_once_the_journal_moved() -> None:
    """Après l'enregistrement, la tête du journal devient ce changement : rejouer la même décision est refusé."""
    d = decision()
    first = change_for(d)
    assert not status_change_refusals(first, d, spec_sha256=SPEC_SHA, head_change_id=HEAD, recorded_at=NOW)
    replay = change_for(d)
    assert status_change_refusals(replay, d, spec_sha256=SPEC_SHA, head_change_id=first.change_id, recorded_at=NOW)
