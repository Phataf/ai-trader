"""Chaîne simulée, refus, blocages et part des limites consommée, lus dans les vues de la migration 0019.

Seule ``traderia api serve-sim`` branche ce lecteur : les vues sont ouvertes à ``tia_ui`` sur une base ``SIMULATION``
seulement. Tous les prix et montants sont simulés. Une valeur non lue reste ``None``, jamais zéro ; une liste trop
longue n'est jamais coupée en silence, la section devient indisponible.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date
from decimal import Decimal
from typing import Any, Final, Protocol
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import Connection, text

from traderia.api import read as r
from traderia.api.lost_positions import Reading, SessionContext, lost_sessions
from traderia.api.schemas import (
    Availability,
    CommandStepView,
    ComplianceStepView,
    DurableBlockView,
    ExecutionStepView,
    FailedRuleView,
    IncidentsResponse,
    IntentStepView,
    LimitUsageView,
    LostSessionView,
    ProvenanceBasis,
    ProvenanceView,
    RefusalEngine,
    RefusalView,
    ResponseMeta,
    RiskResponse,
    RiskStepView,
    SimulatedPositionView,
    SimulationChainResponse,
    SimulationChainView,
    ViewOrigin,
)
from traderia.core.contracts import AuditEvent
from traderia.observability.logging import get_logger

log = get_logger("traderia.api")

MAX_ROWS: Final = 2_000
Row = Mapping[str, Any]

_SELECTS: Final[Mapping[str, str]] = {
    "intents": "SELECT intent_id, account_ref, created_at, symbol, side, order_type, strategy_id, data_origin "
    "FROM tia.ui_sim_intents ORDER BY created_at DESC, intent_id DESC LIMIT :n",
    "risk": "SELECT intent_id, decided_at, status, volume_lots, failed_rules, risk_amount, margin_required, "
    "ledger_equity_before, data_origin FROM tia.ui_sim_risk_decisions ORDER BY decided_at DESC LIMIT :n",
    "compliance": "SELECT intent_id, decided_at, status, not_before, failed_rules, data_origin "
    "FROM tia.ui_sim_compliance_decisions ORDER BY decided_at DESC LIMIT :n",
    "commands": "SELECT command_id, intent_id, created_at, expires_at, data_origin "
    "FROM tia.ui_sim_commands ORDER BY created_at DESC LIMIT :n",
    "executions": "SELECT command_id, reported_at, status, data_origin "
    "FROM tia.ui_sim_executions ORDER BY reported_at DESC LIMIT :n",
    "positions": "SELECT position_id, account_ref, symbol, side, opened_at, closed_at, volume_lots, entry_price, "
    "exit_price, net_profit, data_origin FROM tia.ui_sim_positions ORDER BY opened_at DESC, position_id LIMIT :n",
    "blocks": "SELECT account_ref, kind, posed_at, first_seq, last_seq, data_origin "
    "FROM tia.ui_sim_blocks ORDER BY posed_at DESC LIMIT :n",
}


@dataclass(frozen=True, slots=True)
class SimulationRows:
    """Les sept vues lues dans une seule transaction, les plus récentes d'abord."""

    intents: Sequence[Row] = ()
    risk: Sequence[Row] = ()
    compliance: Sequence[Row] = ()
    commands: Sequence[Row] = ()
    executions: Sequence[Row] = ()
    positions: Sequence[Row] = ()
    blocks: Sequence[Row] = ()
    # La base porte la table des issues d'entrée : les intentions perdues y sont inscrites. ``False`` : leur comptage
    # est indisponible, ce qui n'est pas « aucune perte ».
    outcomes_recorded: bool = False


# Table de la preuve d'audit : cherchée au catalogue, jamais lue, pour que l'API démarre aussi sans elle.
ENTRY_OUTCOMES = "tia.entry_outcomes"


def relation_exists(connection: Connection, name: str) -> bool:
    query = text("SELECT to_regclass(CAST(:name AS text)) IS NOT NULL")
    return bool(connection.execute(query, {"name": name}).scalar())


class SimulationReads(Protocol):
    def simulation_rows(self) -> SimulationRows: ...


class PgSimulationReads(r.PgReadRepository):
    """Sous ``tia_ui``, en lecture seule, comme les autres lectures de l'API."""

    def simulation_rows(self) -> SimulationRows:
        def work(c: Connection) -> SimulationRows:
            found: dict[str, list[Row]] = {}
            for name, sql in _SELECTS.items():
                rows: list[Row] = [dict(row) for row in c.execute(text(sql), {"n": MAX_ROWS + 1}).mappings()]
                if len(rows) > MAX_ROWS:
                    raise r.ReadUnavailableError("too_many_rows")
                found[name] = rows
            return SimulationRows(**found, outcomes_recorded=relation_exists(c, ENTRY_OUTCOMES))

        return self._run(work)


# --- écriture des valeurs -----------------------------------------------------------------------------------------


def _decimal(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _provenance(origin: str | None, basis: ProvenanceBasis) -> ProvenanceView:
    """Les vues ne rendent que ``SIMULATED`` ; une origine absente reste inconnue."""
    if origin != ViewOrigin.SIMULATED:
        return ProvenanceView(origin=ViewOrigin.UNKNOWN, basis=ProvenanceBasis.UNKNOWN)
    return ProvenanceView(origin=ViewOrigin.SIMULATED, basis=basis)


def _rules(value: Sequence[str] | None) -> tuple[FailedRuleView, ...] | None:
    """``None`` : contrôles illisibles, « non lues » à l'écran ; jamais « aucune règle » pour ce qui n'est pas lu."""
    return None if value is None else tuple(FailedRuleView(rule_id=rule) for rule in value)


def _latest(rows: Sequence[Row], key: str) -> dict[UUID, Row]:
    """La première ligne de chaque clé : les lectures sont triées de la plus récente à la plus ancienne."""
    found: dict[UUID, Row] = {}
    for row in rows:
        found.setdefault(row[key], row)
    return found


def _decision_of(rows: Sequence[Row], commands: Mapping[UUID, Row]) -> dict[UUID, Row]:
    """Une décision par intention, la plus récente ; avec une commande, la plus récente prise avant elle : une décision
    plus tardive ne décrit pas la commande émise."""
    eligible = [
        row
        for row in rows
        if row["intent_id"] not in commands or row["decided_at"] <= commands[row["intent_id"]]["created_at"]
    ]
    return _latest(eligible, "intent_id")


# --- refus vus à l'audit ------------------------------------------------------------------------------------------


def audited_refusals(events: Sequence[AuditEvent]) -> frozenset[UUID] | None:
    """Intentions pour lesquelles l'audit compte un refus à l'émission, quel qu'en soit le motif. ``None`` : un refus
    sans intention lisible rend le nombre inconnu, jamais sous-estimé."""
    return _audited_intents(events, "order_command.refused")


def audited_losses(events: Sequence[AuditEvent]) -> frozenset[UUID] | None:
    """Intentions échues sans issue prouvée (``entry_intent.lost``) : la trace dit la perte, pas son motif. ``None`` :
    une perte sans intention lisible rend le nombre inconnu."""
    return _audited_intents(events, "entry_intent.lost")


def _audited_intents(events: Sequence[AuditEvent], action: str) -> frozenset[UUID] | None:
    found: set[UUID] = set()
    for event in events:
        if event.action == action:
            try:
                found.add(UUID(event.subject_id or ""))
            except ValueError:
                return None
    return frozenset(found)


# --- chaîne et positions ------------------------------------------------------------------------------------------


def _risk_step(row: Row) -> RiskStepView:
    return RiskStepView.model_validate(
        {
            "decided_at": row["decided_at"],
            "status": row["status"],
            "volume_lots": _decimal(row["volume_lots"]),
            "failed_rules": _rules(row["failed_rules"]),
            "risk_amount": _decimal(row["risk_amount"]),
            "margin_required": _decimal(row["margin_required"]),
            "ledger_equity_before": _decimal(row["ledger_equity_before"]),
            "provenance": _provenance(row["data_origin"], ProvenanceBasis.INTENT),
        }
    )


def _compliance_step(row: Row) -> ComplianceStepView:
    return ComplianceStepView.model_validate(
        {
            "decided_at": row["decided_at"],
            "status": row["status"],
            "not_before": row["not_before"],
            "failed_rules": _rules(row["failed_rules"]),
            "provenance": _provenance(row["data_origin"], ProvenanceBasis.INTENT),
        }
    )


def _command_step(row: Row) -> CommandStepView:
    return CommandStepView(
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        signed=None,
        provenance=_provenance(row["data_origin"], ProvenanceBasis.INTENT),
    )


def _execution_step(row: Row) -> ExecutionStepView:
    """L'issue du journal des commandes. Prix, volume, code, glissement et ticket : non lus, jamais zéro ni « faux »."""
    return ExecutionStepView.model_validate(
        {
            "reported_at": row["reported_at"],
            "status": row["status"],
            "broker_retcode": None,
            "fill_price": None,
            "filled_volume_lots": None,
            "slippage_points": None,
            "broker_ticket_present": "UNREAD",
            "provenance": _provenance(row["data_origin"], ProvenanceBasis.OWN),
        }
    )


def _chains(rows: SimulationRows) -> tuple[SimulationChainView, ...]:
    commands, executions = _latest(rows.commands, "intent_id"), _latest(rows.executions, "command_id")
    risk, compliance = _decision_of(rows.risk, commands), _decision_of(rows.compliance, commands)
    chains: list[SimulationChainView] = []
    for row in rows.intents:
        key = row["intent_id"]
        command = commands.get(key)
        execution = None if command is None else executions.get(command["command_id"])
        intent = IntentStepView.model_validate(
            {
                **{name: row[name] for name in ("intent_id", "created_at", "symbol", "side")},
                "order_type": row["order_type"],
                "strategy_id": row["strategy_id"],
                "provenance": _provenance(row["data_origin"], ProvenanceBasis.OWN),
            }
        )
        chains.append(
            SimulationChainView(
                intent=intent,
                risk=_risk_step(risk[key]) if key in risk else None,
                compliance=_compliance_step(compliance[key]) if key in compliance else None,
                command=None if command is None else _command_step(command),
                execution=None if execution is None else _execution_step(execution),
            )
        )
    return tuple(chains)


def _status(row: Row, context: SessionContext | None) -> str | None:
    """Volume non établi (transaction ou montant illisible) : état inconnu, jamais « ouverte » par défaut. Sans
    fermeture écrite, « ouverte » seulement si la session le confirme encore."""
    if row["volume_lots"] is None:
        return None
    if row["closed_at"] is not None:
        return "CLOSED"
    standing = "RUNNING" if context is None else context.standing(row["account_ref"])
    return "OPEN" if standing == "RUNNING" else standing


def _position(row: Row, context: SessionContext | None = None) -> SimulatedPositionView:
    return SimulatedPositionView.model_validate(
        {
            "trade_id": row["position_id"],
            "symbol": row["symbol"],
            "side": row["side"],
            "status": _status(row, context),
            "opened_at": row["opened_at"],
            "closed_at": row["closed_at"],
            "volume_lots": _decimal(row["volume_lots"]),
            "entry_price": _decimal(row["entry_price"]),
            "exit_price": _decimal(row["exit_price"]),
            "r_multiple": None,  # risque initial non enregistré : « non lu »
            "net_profit": _decimal(row["net_profit"]),
            "provenance": _provenance(row["data_origin"], ProvenanceBasis.OWN),
        }
    )


def _invalid(section: str, exc: ValidationError) -> None:
    """Noms de champs seulement, jamais une valeur lue."""
    fields = sorted({".".join(str(part) for part in error["loc"]) for error in exc.errors()})
    log.warning("api_simulation_row_refused", section=section, fields=fields)


def _lost(rows: SimulationRows, context: SessionContext) -> tuple[LostSessionView, ...]:
    return lost_sessions(
        context,
        intents=rows.intents,
        commands=rows.commands,
        executions=_latest(rows.executions, "command_id"),
        positions=rows.positions,
    )


def chain_response(
    meta: ResponseMeta,
    rows: SimulationRows | None,
    availability: Availability,
    # ``None`` : aucune session à confronter, les positions gardent ce que disent les transactions ; ``views`` la donne.
    context: SessionContext | None = None,
) -> SimulationChainResponse:
    """Une seule ligne non conforme rend la section indisponible : jamais une liste amputée sans le dire."""
    if rows is not None:
        try:
            return SimulationChainResponse(
                meta=meta,
                availability=Availability.AVAILABLE,
                chains=_chains(rows),
                positions=tuple(_position(row, context) for row in rows.positions),
                lost_sessions=None if context is None or context.sessions is None else _lost(rows, context),
            )
        except ValidationError as exc:
            _invalid("chain", exc)
            availability = Availability.UNAVAILABLE
    return SimulationChainResponse(meta=meta, availability=availability, chains=(), positions=())


# --- incidents ----------------------------------------------------------------------------------------------------


def _refusals(rows: SimulationRows) -> tuple[RefusalView, ...]:
    decisions = [(RefusalEngine.RISK, row) for row in rows.risk if row["status"] == "REJECTED"]
    decisions += [(RefusalEngine.COMPLIANCE, row) for row in rows.compliance if row["status"] == "REJECTED"]
    return tuple(
        RefusalView.model_validate(
            {
                "decided_at": row["decided_at"],
                "engine": engine,
                "intent_id": row["intent_id"],
                "failed_rules": _rules(row["failed_rules"]),
                "provenance": _provenance(row["data_origin"], ProvenanceBasis.INTENT),
            }
        )
        for engine, row in sorted(decisions, key=lambda item: item[1]["decided_at"], reverse=True)
    )


def _block(row: Row) -> DurableBlockView:
    return DurableBlockView.model_validate(
        {
            **{name: row[name] for name in ("account_ref", "kind", "posed_at", "first_seq", "last_seq")},
            "provenance": _provenance(row["data_origin"], ProvenanceBasis.OWN),
        }
    )


def incidents_response(
    meta: ResponseMeta,
    rows: SimulationRows | None,
    availability: Availability,
    refused: frozenset[UUID] | None,
    # Vide par défaut : un appelant sans journal des pertes n'en compte aucune ; ``views`` passe toujours les deux.
    lost: frozenset[UUID] | None = frozenset(),
) -> IncidentsResponse:
    """Blocages et refus ; le journal d'audit reste ``NOT_DEPLOYED`` à l'écran des incidents. Le service simulé ne
    publie aucun blocage durable : une vue vide est ``NOT_DEPLOYED``, jamais « aucun blocage ».

    Les refus non enregistrés comptent les intentions perdues. ``lost_intents`` ne compte que les pertes sans refus au
    journal : une intention refusée puis inscrite perdue garde son motif connu. Il reste ``None`` tant que rien
    n'inscrit les pertes (table absente) et qu'aucune n'est écrite. Zéro veut dire « aucune perte inscrite », pas
    « aucune perte » : une intention échue pendant que le service est arrêté n'est inscrite qu'à son démarrage
    suivant."""
    blocks: tuple[DurableBlockView, ...] = ()
    refusals: tuple[RefusalView, ...] = ()
    unrecorded: int | None = None
    lost_unrecorded: int | None = None
    blocks_availability = availability
    if rows is not None:
        try:
            blocks = tuple(_block(row) for row in rows.blocks)
            refusals = _refusals(rows)
            # Une intention déjà commandée (représentée par la file) n'est pas un ordre refusé.
            settled = {item.intent_id for item in refusals} | {row["intent_id"] for row in rows.commands}
            if refused is not None and lost is not None:
                unrecorded = len((refused | lost) - settled)
                if rows.outcomes_recorded or lost:
                    lost_unrecorded = len(lost - refused - settled)
            blocks_availability = availability if blocks else Availability.NOT_DEPLOYED
        except ValidationError as exc:
            _invalid("incidents", exc)
            blocks, refusals, availability = (), (), Availability.UNAVAILABLE
            blocks_availability = availability
    return IncidentsResponse(
        meta=meta,
        blocks_availability=blocks_availability,
        blocks=blocks,
        refusals_availability=availability,
        refusals=refusals,
        unrecorded_refusals=unrecorded,
        lost_intents=lost_unrecorded,
        audit_availability=Availability.NOT_DEPLOYED,
        audit=(),
    )


# --- part des limites consommée -----------------------------------------------------------------------------------


def with_consumption(
    response: RiskResponse,
    rows: SimulationRows | None,
    availability: Availability,
    today: date,
    context: SessionContext | None = None,
) -> RiskResponse:
    """Positions ouvertes et positions ouvertes ce jour (UTC, ``cycles.deals.limit_day``) des comptes de chaque mandat.
    Les autres limites restent non lues. Une position non conforme : rien n'est compté ; un état ou une date d'ouverture
    inconnus sur un compte du mandat : sa part est inconnue, jamais un compte partiel. Une position perdue ou non
    confirmée n'est ni ouverte ni absente : la part est inconnue ; une ouverture peut-être non écrite rend de même
    inconnus les trades du jour."""
    doubts: dict[str, LostSessionView] = {}
    if rows is not None:
        try:
            for row in rows.positions:
                _position(row)
            if context is not None:
                doubts = {view.session_ref: view for view in _lost(rows, context)}
        except ValidationError as exc:
            _invalid("risk", exc)
            rows, availability = None, Availability.UNAVAILABLE

    def used(accounts: frozenset[str], usage: LimitUsageView) -> LimitUsageView:
        if usage.limit not in ("max_positions", "max_trades_per_day"):
            return usage
        if rows is None:
            return usage.model_copy(update={"used": None, "used_availability": availability})
        mine = [row for row in rows.positions if row["account_ref"] in accounts]
        needed = "volume_lots" if usage.limit == "max_positions" else "opened_at"
        unsure = [doubts[account] for account in accounts if account in doubts]
        if usage.limit == "max_trades_per_day":
            unsure = [v for v in unsure if v.unsettled_openings or v.unrecorded_fills or v.reading_mismatch]
        if unsure or any(row[needed] is None for row in mine):
            return usage.model_copy(update={"used": None, "used_availability": Availability.UNKNOWN})
        if usage.limit == "max_positions":
            count = sum(1 for row in mine if row["closed_at"] is None)
        else:
            count = sum(1 for row in mine if row["opened_at"].astimezone(UTC).date() == today)
        return usage.model_copy(update={"used": str(count), "used_availability": Availability.AVAILABLE})

    mandates = tuple(
        mandate.model_copy(
            update={
                "limits": tuple(
                    used(frozenset((*mandate.account_refs, *mandate.simulated_account_refs)), usage)
                    for usage in mandate.limits
                )
            }
        )
        for mandate in response.mandates
    )
    return response.model_copy(update={"mandates": mandates})


__all__ = [
    "ENTRY_OUTCOMES",
    "MAX_ROWS",
    "PgSimulationReads",
    "Reading",
    "SessionContext",
    "SimulationReads",
    "SimulationRows",
    "audited_losses",
    "audited_refusals",
    "chain_response",
    "incidents_response",
    "relation_exists",
    "with_consumption",
]
