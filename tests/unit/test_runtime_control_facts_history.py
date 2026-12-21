"""Intentions passées du compte dans les faits de contrôle (PR-A1, ADR 0044) : ``ControlFactsReader``, fait
``history``.

Le lecteur demande au magasin les intentions du compte depuis ``since``, et celles qu'une commande signée a déjà
consommées, lues dans une seule requête (``ContractStore.intent_history``, prouvée en CI par
``tests/integration/test_pg_intent_history.py``). Règles :

- ``since`` vaut l'heure de la lecture moins la fenêtre des doublons de la politique de conformité. Le lecteur reçoit
  l'objet ``JudgeSettings`` du juge lui-même, pas une politique à part : la composition remet le même objet aux deux,
  et la fenêtre de la lecture ne peut pas différer de celle de la règle. Aucune fenêtre n'est écrite dans la racine ;
- une lecture qui échoue (``OSError``, ``ChainIntegrityError``) rend ``None`` pour ce seul fait ; toute autre erreur
  remonte, dont ``RecordIntegrityError`` (empreinte d'une ligne altérée) ;
- une intention plus ancienne que la fenêtre mais encore valable reste dans l'historique : sans elle, son propre
  jugement serait refusé (``INTENT_NOT_IN_HISTORY``). Elle n'ajoute aucun faux doublon, car la règle des doublons
  compare l'heure de création des intentions.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.factories import NOW, intent
from tests.unit.test_compliance_rules import POLICY
from tests.unit.test_runtime_control_facts import SETTINGS, Sources, reader
from traderia.control.compliance.assemble import (
    AssemblyLimits,
    ComplianceReadings,
    IntentHistory,
    compliance_context,
)
from traderia.control.compliance.rules import IntentFootprint, check_duplicate
from traderia.control_service.judge import JudgeSettings
from traderia.core.contracts import TradeIntent
from traderia.core.provenance import EnvironmentKind
from traderia.storage.chained_log import ChainIntegrityError
from traderia.storage.db.records import IntentRecords, RecordIntegrityError

pytestmark = pytest.mark.unit

WINDOW = timedelta(seconds=POLICY.duplicate_intent_window_seconds)
LIMITS = AssemblyLimits(account_max_age_seconds=5, spec_max_age_seconds=60, clock_skew_seconds=2)


def test_the_history_is_read_since_the_duplicate_window_of_the_judge_settings() -> None:
    sources = Sources(step=1.0)
    seen = intent(account_ref="xm-demo-a")
    commanded = intent(account_ref="xm-demo-a")
    sources.records = IntentRecords(intents=(seen, commanded), commanded=frozenset({commanded.intent_id}))
    facts = reader(sources).control_facts(intent(account_ref="xm-demo-a"), frozenset())
    asked = [argument for name, argument in sources.asked if name == "history"]
    assert len(asked) == 1
    account_ref, since, now = asked[0]
    assert account_ref == "xm-demo-a"
    assert since == now - WINDOW
    assert facts.history == IntentHistory(
        since=since, intents=(seen, commanded), commanded=frozenset({commanded.intent_id})
    )


def test_the_window_is_the_one_of_the_settings_handed_to_the_reader() -> None:
    """Deux réglages, deux fenêtres : la lecture suit l'objet reçu, jamais une valeur propre à la racine."""
    longer = JudgeSettings(
        environment=EnvironmentKind.SIMULATION,
        policy=POLICY.model_copy(
            update={"duplicate_intent_window_seconds": 3 * POLICY.duplicate_intent_window_seconds}
        ),
    )
    for settings, window in ((SETTINGS, WINDOW), (longer, 3 * WINDOW)):
        sources = Sources()
        facts = reader(sources, settings).control_facts(intent(), frozenset())
        assert facts.history is not None
        assert facts.history.since == NOW - window


@pytest.mark.parametrize(
    "error",
    [ChainIntegrityError("registre altéré"), OSError("lecture impossible")],
    ids=["chain", "os"],
)
def test_a_failed_history_read_gives_none_for_that_fact_only(error: Exception) -> None:
    sources = Sources()
    sources.failing = {"history": error}
    facts = reader(sources).control_facts(intent(), frozenset())
    assert facts.history is None
    assert facts.command_owners is not None
    assert facts.kill_switch is not None


def test_a_tampered_record_is_never_swallowed() -> None:
    sources = Sources()
    sources.failing = {"history": RecordIntegrityError("empreinte différente")}
    with pytest.raises(RecordIntegrityError):
        reader(sources).control_facts(intent(), frozenset())


def _recent(judged: TradeIntent, history: IntentHistory) -> tuple[IntentFootprint, ...] | None:
    readings = ComplianceReadings(
        risk_decision=None,
        spec=None,
        tick=None,
        account=None,
        other_accounts=None,
        history=history,
        resting=None,
        unsettled=None,
    )
    context = compliance_context(judged, readings, now=NOW, policy=POLICY, expected_others=frozenset(), limits=LIMITS)
    return context.recent_intents


def test_an_older_live_intent_is_judged_and_adds_no_false_duplicate() -> None:
    """Créée avant la fenêtre et encore valable : elle est dans l'historique, donc jugée (pas
    ``INTENT_NOT_IN_HISTORY``), et, vue depuis une intention nouvelle de même cible, elle n'est pas un doublon."""
    since = NOW - WINDOW
    older = intent(created_at=NOW - 2 * WINDOW, expires_at=NOW + timedelta(seconds=60))
    assert older.created_at < since < older.expires_at
    judged_alone = IntentHistory(since=since, intents=(older,), commanded=frozenset())
    assert _recent(older, judged_alone) is not None  # l'historique est retenu : aucun refus de la pièce

    fresh = intent(created_at=NOW)
    both = IntentHistory(since=since, intents=(older, fresh), commanded=frozenset())
    recent = _recent(fresh, both)
    assert recent is not None
    assert check_duplicate(intent=fresh, recent=recent, now=NOW, policy=POLICY).passed


def test_a_same_target_intent_inside_the_window_is_still_a_duplicate() -> None:
    """Témoin : le test précédent peut échouer. Une intention de même cible créée dans la fenêtre reste un doublon."""
    since = NOW - WINDOW
    close = intent(created_at=NOW - WINDOW / 2)
    fresh = intent(created_at=NOW)
    recent = _recent(fresh, IntentHistory(since=since, intents=(close, fresh), commanded=frozenset()))
    assert recent is not None
    assert not check_duplicate(intent=fresh, recent=recent, now=NOW, policy=POLICY).passed
