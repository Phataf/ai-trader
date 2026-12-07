"""Schémas de sortie nommés (ADR 0037, Q4) : chaque schéma est un modèle Pydantic enregistré dans le code ; la
passerelle en déduit le schéma JSON envoyé au fournisseur et valide la réponse. Aucun schéma arbitraire venu d'une
requête, aucune dépendance supplémentaire."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, JsonValue, ValidationError


class UnknownSchemaError(KeyError):
    """Schéma de sortie non enregistré."""


class OutputValidationError(ValueError):
    """Sortie du modèle hors du schéma nommé. Le message ne reprend jamais le contenu de la sortie."""


class OutputSchemaRegistry:
    def __init__(self, schemas: Mapping[str, type[BaseModel]] | None = None) -> None:
        self._schemas: dict[str, type[BaseModel]] = dict(schemas or {})

    def register(self, schema_id: str, model: type[BaseModel]) -> None:
        if schema_id in self._schemas and self._schemas[schema_id] is not model:
            raise ValueError(f"schéma déjà enregistré : {schema_id}")
        self._schemas[schema_id] = model

    def __contains__(self, schema_id: object) -> bool:
        return schema_id in self._schemas

    def json_schema(self, schema_id: str) -> dict[str, Any]:
        model = self._schemas.get(schema_id)
        if model is None:
            raise UnknownSchemaError(schema_id)
        return model.model_json_schema(mode="validation")

    def json_schema_text(self, schema_id: str) -> str:
        return json.dumps(self.json_schema(schema_id), ensure_ascii=False, sort_keys=True, separators=(",", ":"))

    def validate(self, schema_id: str, text: str) -> dict[str, JsonValue]:
        model = self._schemas.get(schema_id)
        if model is None:
            raise UnknownSchemaError(schema_id)
        payload = _extract_json(text)
        try:
            validated = model.model_validate_json(payload)
        except ValidationError as exc:
            raise OutputValidationError(f"sortie hors schéma {schema_id} ({exc.error_count()} erreurs)") from None
        dumped: dict[str, JsonValue] = validated.model_dump(mode="json")
        return dumped


def _extract_json(text: str) -> str:
    """Tolère une clôture Markdown autour d'un objet JSON ; rien d'autre n'est réparé."""
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 2 and lines[-1].strip() == "```":
            stripped = "\n".join(lines[1:-1]).strip()
    if not stripped.startswith("{"):
        raise OutputValidationError("sortie structurée attendue : un objet JSON")
    return stripped
