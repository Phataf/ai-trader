"""Note d'origine d'une finaliste : complète, elle permet de demander l'ouverture d'un scellé ; une valeur inconnue la
bloque. Stratégies, modèles et dates fictifs."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from traderia.lab.registry.finalist_origin import (
    FinalistOrigin,
    FinalistOriginError,
    load_finalist_origin,
    opening_refusals,
)

pytestmark = pytest.mark.unit

WRITTEN: dict[str, Any] = {
    "work": "WRITTEN",
    "author": "DEVELOPER",
    "done_on": date(2026, 2, 3),
    "model": "fictitious-model-1",
    "knowledge_cutoff": date(2026, 1, 31),
    "evidence": "commit fictif",
}
TUNED: dict[str, Any] = {
    "work": "TUNED",
    "author": "OWNER",
    "done_on": date(2026, 2, 4),
    "model": "aucun",
    "knowledge_cutoff": "aucun",
    "evidence": "réponse fictive",
}


def origin(*steps: dict[str, Any]) -> FinalistOrigin:
    return FinalistOrigin.model_validate(
        {"strategy_id": "scripted-test", "strategy_version": "1.0.0", "steps": steps or (WRITTEN, TUNED)}
    )


def refusals(note: FinalistOrigin | None, version: str = "1.0.0") -> tuple[str, ...]:
    return opening_refusals(note, strategy_id="scripted-test", strategy_version=version)


def test_a_complete_note_refuses_nothing() -> None:
    assert refusals(origin()) == ()


@pytest.mark.parametrize(
    ("changes", "named"),
    [
        ({"author": "inconnue"}, ("auteur",)),
        ({"done_on": "inconnue"}, ("date",)),
        ({"knowledge_cutoff": "inconnue"}, ("fin des connaissances",)),
        ({"model": "inconnue", "knowledge_cutoff": "inconnue"}, ("modèle", "fin des connaissances")),
    ],
)
def test_an_unknown_value_is_readable_and_blocks_the_opening(changes: dict[str, Any], named: tuple[str, ...]) -> None:
    found = refusals(origin(WRITTEN, {**WRITTEN, "work": "TUNED", **changes}))
    assert len(found) == len(named)
    for text, name in zip(found, named, strict=True):
        assert "étape 2" in text and f"{name} inconnue" in text


def test_the_lab_agent_with_its_model_or_an_unknown_one_is_a_note() -> None:
    agent = {**WRITTEN, "author": "LAB_AGENT"}
    assert refusals(origin(agent)) == ()
    assert len(refusals(origin({**agent, "model": "inconnue", "knowledge_cutoff": "inconnue"}))) == 2


def test_a_missing_note_or_one_of_another_version_blocks_the_opening() -> None:
    assert "absente" in refusals(None)[0]
    assert "autre version" in refusals(origin(), version="1.0.1")[0]


@pytest.mark.parametrize(
    "changes",
    [
        {"model": "aucun"},  # une date de connaissance sans modèle
        {"knowledge_cutoff": "aucun"},  # un modèle dont la date serait sans objet
        {"model": "inconnue"},  # une date connue pour un modèle inconnu : une supposition
        *(
            {"model": text, "knowledge_cutoff": cutoff}
            for text in ("inconnu", "Inconnue", " inconnue ", "unknown", "UNKNOWN", "modèle inconnu")
            for cutoff in (date(2026, 1, 31), "inconnue")
        ),
        {"model": "Aucun"},
        {"model": " none "},
        {"model": " "},
        {"author": "LAB_AGENT", "model": "aucun", "knowledge_cutoff": "aucun"},  # cet agent est une IA
        *({"evidence": text} for text in ("inconnue", "Inconnu", " unknown ", "aucune", " ")),
        {"knowledge_cutoff": None},
        {"knowledge_cutoff": "vers juin"},
        {"evidence": ""},
        {"comment": "clé en trop"},
        {"work": "TUNED"},  # nul ne dit qui a écrit la stratégie
    ],
)
def test_a_guess_or_a_gap_is_not_a_note(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        origin({**WRITTEN, **changes})
    for name in WRITTEN:
        with pytest.raises(ValidationError):
            origin({key: value for key, value in WRITTEN.items() if key != name})


def test_the_note_is_read_from_its_file(tmp_path: Path) -> None:
    path = tmp_path / "scripted-test-1.0.0.yaml"
    path.write_text(
        yaml.safe_dump({"strategy_id": "scripted-test", "strategy_version": "1.0.0", "steps": [WRITTEN, TUNED]}),
        encoding="utf-8",
    )
    assert load_finalist_origin(path) == origin()
    path.write_text("steps: [", encoding="utf-8")
    with pytest.raises(FinalistOriginError, match="illisible"):
        load_finalist_origin(path)
    with pytest.raises(FinalistOriginError, match="illisible"):
        load_finalist_origin(tmp_path / "absente.yaml")
