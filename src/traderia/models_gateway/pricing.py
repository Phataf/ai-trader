"""Réservation maximale et coût constaté d'un appel (USD, décimal).

La réservation est un **majorant** : chaque jeton d'entrée couvre au moins un octet UTF-8, donc le nombre de jetons
d'entrée ne dépasse pas le nombre d'octets envoyés (plus une marge fixe par message et par outil) ; la sortie est
bornée par ``max_output_tokens``. Un coût constaté supérieur (anomalie du fournisseur) est imputé tel quel et signalé.

Un prix nul ne vaut « gratuit » que pour un modèle qui ne quitte pas le poste (factice, interne, local). Pour un
modèle distant, le contrat figé met 0 par défaut quand le prix n'est pas renseigné : ce 0 signifie « inconnu », et la
passerelle refuse l'appel (``price_unknown``) au lieu de le réserver à 0 sous un plafond nul.
"""

from __future__ import annotations

import json
from decimal import ROUND_CEILING, Decimal

from traderia.core.contracts.models import ModelRegistryEntry, ModelRequest

MTOK = Decimal(1_000_000)
OVERHEAD_TOKENS_PER_MESSAGE = 16
OVERHEAD_TOKENS_PER_TOOL = 32
OVERHEAD_TOKENS_TOOL_USE = 512  # consigne ajoutée par le fournisseur dès qu'un outil est proposé (286 à 406 relevés)
OVERHEAD_TOKENS_STRUCTURED = 512  # consignes et schéma de sortie ajoutés par la passerelle
CENT_FRACTION = Decimal("0.000001")


def price_unknown(entry: ModelRegistryEntry) -> bool:
    """Vrai si le coût d'un appel ne peut pas être majoré : modèle distant sans prix d'entrée ou de sortie, ou avec
    cache annoncé sans prix du cache. Un modèle qui reste sur le poste peut être gratuit."""
    if not entry.sends_data_off_host:
        return False
    if entry.price_input_per_mtok_usd == 0 or entry.price_output_per_mtok_usd == 0:
        return True
    return entry.capabilities.prompt_caching and entry.price_cached_input_per_mtok_usd == 0


def zero_remote_estimate(entry: ModelRegistryEntry, reservation: Decimal) -> bool:
    """Vrai pour un modèle distant dont la réservation estimée n'est pas positive : un appel qui fait sortir des données
    n'est jamais gratuit, et ne passe jamais à côté de la porte signée au motif d'un coût estimé nul."""
    return entry.sends_data_off_host and reservation <= 0


def input_token_bound(request: ModelRequest, schema_json: str | None = None) -> int:
    total = OVERHEAD_TOKENS_TOOL_USE if request.tools else 0
    for message in request.messages:
        total += len(message.content.encode("utf-8")) + OVERHEAD_TOKENS_PER_MESSAGE
        for call in message.tool_calls:
            total += len(json.dumps(call.arguments, ensure_ascii=False).encode("utf-8")) + OVERHEAD_TOKENS_PER_TOOL
    for tool in request.tools:
        spec = json.dumps(tool.input_schema, ensure_ascii=False) + tool.description
        total += len(spec.encode("utf-8")) + OVERHEAD_TOKENS_PER_TOOL
    if schema_json is not None:
        total += len(schema_json.encode("utf-8")) + OVERHEAD_TOKENS_STRUCTURED
    return total


def reservation_for(entry: ModelRegistryEntry, request: ModelRequest, schema_json: str | None = None) -> Decimal:
    tokens_in = Decimal(input_token_bound(request, schema_json))
    tokens_out = Decimal(min(request.max_output_tokens, entry.capabilities.max_output_tokens))
    cost = (tokens_in * entry.price_input_per_mtok_usd + tokens_out * entry.price_output_per_mtok_usd) / MTOK
    return cost.quantize(CENT_FRACTION, rounding=ROUND_CEILING)


def actual_cost(entry: ModelRegistryEntry, input_tokens: int, output_tokens: int, cached_input_tokens: int) -> Decimal:
    """``input_tokens`` compte les jetons non mis en cache ; ``cached_input_tokens`` ceux lus dans le cache."""
    cost = (
        Decimal(input_tokens) * entry.price_input_per_mtok_usd
        + Decimal(cached_input_tokens) * entry.price_cached_input_per_mtok_usd
        + Decimal(output_tokens) * entry.price_output_per_mtok_usd
    ) / MTOK
    return cost.quantize(CENT_FRACTION, rounding=ROUND_CEILING)
