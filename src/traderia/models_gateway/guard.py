"""Garde des requêtes : aucun secret ne part vers un fournisseur (M3), et empreintes canoniques des requêtes.

La garde refuse une requête dont un texte contient l'une des valeurs secrètes que détient la passerelle (comparaison
exacte, y compris sur une partie suffisamment longue) ou un motif de clé connu (``SECRET_PATTERNS``). Elle s'applique à
tout le texte envoyé : messages, appels d'outils, descriptions et schémas d'outils, objet et corrélation. Le motif du
refus ne cite jamais la valeur trouvée.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator

from traderia.core.contracts.models import SECRET_PATTERNS, ModelRegistryEntry, ModelRequest
from traderia.core.ports import SecretValue

MIN_SECRET_LENGTH = 8  # une valeur plus courte (code, identifiant) serait cherchée à tort partout


def request_texts(request: ModelRequest) -> Iterator[str]:
    yield request.purpose
    if request.correlation_id:
        yield request.correlation_id
    for message in request.messages:
        yield message.content
        for call in message.tool_calls:
            yield json.dumps(call.arguments, ensure_ascii=False)
    for tool in request.tools:
        yield tool.description
        yield json.dumps(tool.input_schema, ensure_ascii=False)


class SecretGuard:
    def __init__(self, secret_values: Iterable[SecretValue] = ()) -> None:
        values: list[str] = []
        for secret in secret_values:
            raw = secret.reveal()
            text = raw.decode("utf-8", errors="ignore") if isinstance(raw, bytes) else raw
            if len(text) >= MIN_SECRET_LENGTH:
                values.append(text)
        self._values = tuple(values)

    def flags(self, text: str) -> bool:
        """Vrai si le texte contient une valeur détenue ou un motif de clé connu."""
        return any(value in text for value in self._values) or any(p.search(text) for p in SECRET_PATTERNS)

    def violation(self, request: ModelRequest) -> str | None:
        """Motif rédigé du refus, ou ``None`` si la requête est propre."""
        for text in request_texts(request):
            if any(value in text for value in self._values):
                return "valeur secrète détenue par la passerelle"
            for pattern in SECRET_PATTERNS:
                if pattern.search(text):
                    return "motif de clé ou de secret"
        return None


def request_sha256(request: ModelRequest) -> str:
    return hashlib.sha256(request.model_dump_json().encode("utf-8")).hexdigest()


def parameters_sha256(
    entry: ModelRegistryEntry | None, request: ModelRequest, schema_json: str | None, effort: str | None = None
) -> str:
    """Ce qui a été réellement demandé : modèle exact, paramètres, schéma de sortie et outils."""
    payload = {
        "model": None if entry is None else [entry.model_ref, entry.provider_model_id, entry.endpoint_family],
        "max_output_tokens": request.max_output_tokens,
        "temperature": str(request.temperature),
        "timeout_seconds": request.timeout_seconds,
        "schema": schema_json,
        "tools": [t.model_dump(mode="json") for t in request.tools],
    }
    if effort is not None:  # absent : même empreinte qu'avant l'ajout de ce réglage
        payload["effort"] = effort
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
