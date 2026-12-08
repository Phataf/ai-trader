"""Grammaire de ``futility_rule`` (jalon 2.4) : formes acceptées, un test par forme refusée, aucune lecture
rétroactive (conditions de la coordination du 2026-12-07)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tests.contract.test_lab_contracts import spec_data
from traderia.core.contracts.lab import ExperimentSpec
from traderia.lab.registry import (
    FUTILITY_GRAMMAR_VERSIONS,
    FutilityRuleError,
    check_futility_rule,
    grammar_version_for,
    parse_futility_rule,
)

ADOPTED = FUTILITY_GRAMMAR_VERSIONS["1"]


def test_the_two_forms_of_version_1() -> None:
    assert parse_futility_rule("none").kind == "NONE"
    rule = parse_futility_rule("conditional-power < 0.10 at 50% min_sample effect 0.2")
    assert (rule.kind, rule.threshold, rule.at_fraction, rule.effect, rule.grammar_version) == (
        "CONDITIONAL_POWER",
        0.10,
        0.5,
        0.2,
        "1",
    )
    assert parse_futility_rule("conditional-power < 0.5 at 90% min_sample effect 12.125").effect == 12.125


@pytest.mark.parametrize(
    "text",
    [
        "aucune",  # texte libre
        "None",  # casse
        " none",  # espace en tête
        "none ",  # espace en fin
        "conditional-power < 0.10 at 50% min_sample",  # effet absent
        "conditional-power  < 0.10 at 50% min_sample effect 0.2",  # double espace
        "conditional-power <= 0.10 at 50% min_sample effect 0.2",  # autre comparateur
        "conditional-power < .10 at 50% min_sample effect 0.2",  # nombre mal formé
        "conditional-power < 1.0 at 50% min_sample effect 0.2",  # hors de ]0, 0.5]
        "conditional-power < 0.6 at 50% min_sample effect 0.2",  # hors de ]0, 0.5]
        "conditional-power < 0.0 at 50% min_sample effect 0.2",  # nul
        "conditional-power < 0.10 at 5% min_sample effect 0.2",  # un chiffre
        "conditional-power < 0.10 at 95% min_sample effect 0.2",  # au-delà de 90 %
        "conditional-power < 0.10 at 50% min_sample effect 0",  # effet nul
        "conditional-power < 0.10 at 50% min_sample effect -0.2",  # effet négatif
        "conditional-power < 0.10 at 50% trades effect 0.2",  # autre unité
        "stop if the mean is negative after 100 trades",  # interprétation libre refusée
    ],
)
def test_every_refused_form_raises_a_typed_error(text: str) -> None:
    with pytest.raises(FutilityRuleError):
        parse_futility_rule(text)


def test_an_unknown_grammar_version_is_refused() -> None:
    with pytest.raises(FutilityRuleError, match="version"):
        parse_futility_rule("none", grammar_version="2")


def test_the_version_in_force_at_registration_applies() -> None:
    assert grammar_version_for(ADOPTED - timedelta(microseconds=1)) is None
    assert grammar_version_for(ADOPTED) == "1"
    assert grammar_version_for(datetime(2030, 1, 1, tzinfo=UTC)) == "1"


def test_an_experiment_registered_before_the_grammar_is_never_refused_afterwards() -> None:
    before = ExperimentSpec.model_validate(spec_data(registered_at=ADOPTED - timedelta(days=1)))
    assert before.futility_rule == "Après 100 trades, borne haute à 90 % sous zéro."
    assert check_futility_rule(before) is None  # texte libre conservé, jamais évalué ni refusé


def test_an_experiment_registered_after_the_grammar_must_follow_it() -> None:
    after = ExperimentSpec.model_validate(spec_data(registered_at=ADOPTED + timedelta(hours=1)))
    with pytest.raises(FutilityRuleError):
        check_futility_rule(after)
    valid = after.model_copy(update={"futility_rule": "conditional-power < 0.10 at 50% min_sample effect 0.2"})
    rule = check_futility_rule(valid)
    assert rule is not None and rule.grammar_version == "1"
