"""Écrans du MVP (Simulation, Résultats exploratoires, Incidents), phase 1 : aucun lecteur branché.

Chaque réponse dit ``NOT_DEPLOYED`` et porte des listes vides : ce module ne lit aucune base, aucun fichier, aucune
variable d'environnement, et n'appelle ni MetaTrader5 ni le coffre. La phase 2 (lecture d'une base ``SIMULATION``,
servie sur un autre port que celui du propriétaire) attend un accord séparé.
"""

from __future__ import annotations

from traderia.api.schemas import (
    Availability,
    ExploratoryResultsResponse,
    IncidentsResponse,
    ResponseMeta,
    SimulationChainResponse,
)


def simulation_chain_response(meta: ResponseMeta) -> SimulationChainResponse:
    return SimulationChainResponse(meta=meta, availability=Availability.NOT_DEPLOYED, chains=(), positions=())


def exploratory_results_response(meta: ResponseMeta) -> ExploratoryResultsResponse:
    return ExploratoryResultsResponse(meta=meta, availability=Availability.NOT_DEPLOYED, results=())


def incidents_response(meta: ResponseMeta) -> IncidentsResponse:
    return IncidentsResponse(
        meta=meta,
        blocks_availability=Availability.NOT_DEPLOYED,
        blocks=(),
        refusals_availability=Availability.NOT_DEPLOYED,
        refusals=(),
        audit_availability=Availability.NOT_DEPLOYED,
        audit=(),
    )
