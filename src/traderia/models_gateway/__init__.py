"""Passerelle de modèles agnostique (lot 3, ADR 0037).

Registre des modèles, adaptateurs (Anthropic, compatibles OpenAI : OpenAI, DeepSeek, Qwen, modèles locaux ; Google ;
fournisseur factice), budgets réservés avant chaque appel, garde des secrets et des classes de données, régimes
temporels, relecture, journal des appels et des coûts. Seule détentrice des clés des fournisseurs d'IA. Bibliothèque
derrière ``ModelGatewayPort`` au jalon 3.1 ; service isolé avant la démonstration opérationnelle.
"""

from .budget import BudgetAlert, BudgetLedger, BudgetScope, InMemoryBudgetLedger, ReservationRefused
from .gateway import GatewayConfigurationError, GatewaySettings, ModelGateway
from .schemas import OutputSchemaRegistry, OutputValidationError, UnknownSchemaError
from .sinks import InMemoryCallSink, InMemoryCostSink, InMemoryResponseArchive, LoggingCallSink

__all__ = [
    "BudgetAlert",
    "BudgetLedger",
    "BudgetScope",
    "GatewayConfigurationError",
    "GatewaySettings",
    "InMemoryBudgetLedger",
    "InMemoryCallSink",
    "InMemoryCostSink",
    "InMemoryResponseArchive",
    "LoggingCallSink",
    "ModelGateway",
    "OutputSchemaRegistry",
    "OutputValidationError",
    "ReservationRefused",
    "UnknownSchemaError",
]
