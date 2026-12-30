"""Magasin des contrats sur PostgreSQL (jalon 1.2) : une seule source de vérité pour les ordres, transactions,
registre comptable, cycles, contrôle, exploitation et expériences.

- Chaque contrat est écrit en JSON canonique exact (``payload``) avec son empreinte (``payload_sha256``) et les
  colonnes de clé, de recherche et d'intégrité (clés étrangères) ; la lecture revalide le contrat et son empreinte.
- Écriture idempotente : réécrire le même contenu sous la même clé est sans effet (``duplicate=True``) ; un contenu
  différent sous une clé existante est refusé (``RecordConflictError``), jamais écrasé.
- Le registre comptable est une chaîne par (compte, mandat) : l'écriture vérifie l'empreinte de l'entrée
  (``chain_hash``), la séquence et le chaînage sous verrou consultatif.
- Tout peut s'écrire dans une transaction fournie (``connection=``) : intention, décisions, commande et message de file
  ensemble, ou rien.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Connection, Engine, text

from traderia.core.contracts import (
    AccountSnapshot,
    Alert,
    ComplianceDecision,
    CycleClosure,
    DealRecord,
    EvaluationWindows,
    ExecutionReport,
    KillSwitchCommand,
    KillSwitchState,
    LedgerEntry,
    ManagementCommand,
    ManagementIntent,
    MandateLedgerState,
    OrderCommand,
    QualificationCertificate,
    RiskDecision,
    ShadowMandateResult,
    TargetEvent,
    TradeIntent,
    TradeRecord,
)
from traderia.core.contracts.base import ContractModel
from traderia.core.contracts.market import CalendarEvent, SymbolSpec
from traderia.core.contracts.portfolio import CostEntry, ExperimentCampaign, PortfolioReport, TradingExperimentResult
from traderia.core.signing import canonical_json, chain_hash
from traderia.storage.db.streams import advisory_key

GENESIS: Final = "0" * 64


class RecordError(RuntimeError):
    pass


class RecordConflictError(RecordError):
    """Une clé existante porte un autre contenu : rien n'est écrasé."""


class RecordIntegrityError(RecordError):
    """Contenu relu différent de son empreinte, ou chaîne comptable rompue."""


@dataclass(frozen=True, slots=True)
class Stored:
    duplicate: bool
    payload_sha256: str


@dataclass(frozen=True, slots=True, kw_only=True)
class DamagedClose:
    """Une fermeture signée dont le texte a changé, ou ne se lit plus : rien ne dit quelle position elle vise. Ses
    colonnes se lisent encore ; son état se lit au journal des commandes, par son numéro."""

    command_id: UUID
    account_ref: str
    symbol: str
    expires_at: datetime
    # texte intact que le contrat refuse : ``position_closes`` ne le rend que pour la position qu'il nomme
    only_from_its_position: bool = field(default=False, compare=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class IntentRecords:
    """Intentions d'un compte et celles qu'une commande signée a déjà consommées, lues dans une seule requête."""

    intents: tuple[TradeIntent, ...]
    commanded: frozenset[UUID]


@dataclass(frozen=True, slots=True)
class Spec:
    table: str
    key: tuple[str, ...]  # clé d'idempotence (unique dans la table)
    columns: Callable[[Any], dict[str, Any]]
    parent: Callable[[Any], tuple[str, dict[str, Any], tuple[str, ...]]] | None = None


def _v(value: Any) -> Any:
    return getattr(value, "value", value)


def _order_like(kind: str) -> Callable[[Any], tuple[str, dict[str, Any], tuple[str, ...]]]:
    def parent(cmd: Any) -> tuple[str, dict[str, Any], tuple[str, ...]]:
        return "commands", {"command_id": cmd.command_id, "kind": kind, "comment": cmd.comment}, ("command_id",)

    return parent


def _intent_like(kind: str) -> Callable[[Any], tuple[str, dict[str, Any], tuple[str, ...]]]:
    def parent(intent: Any) -> tuple[str, dict[str, Any], tuple[str, ...]]:
        return "intents", {"intent_id": intent.intent_id, "kind": kind}, ("intent_id",)

    return parent


def _cycle(closure: CycleClosure) -> tuple[str, dict[str, Any], tuple[str, ...]]:
    return (
        "cycles",
        {
            "account_ref": closure.account_ref,
            "mandate_id": closure.mandate_id,
            "cycle_id": closure.cycle_id,
            "kind": _v(closure.cycle_kind),
            "started_at": closure.started_at,
        },
        ("account_ref", "mandate_id", "cycle_id"),
    )


SPECS: Final[Mapping[type[ContractModel], Spec]] = {
    TradeIntent: Spec(
        "trade_intents",
        ("intent_id",),
        lambda m: {
            "intent_id": m.intent_id,
            "account_ref": m.account_ref,
            "mode": _v(m.mode),
            "symbol": m.symbol,
            "created_at": m.created_at,
            "expires_at": m.expires_at,
            "data_origin": _v(m.data_origin),
        },
        _intent_like("trade"),
    ),
    ManagementIntent: Spec(
        "management_intents",
        ("intent_id",),
        lambda m: {
            "intent_id": m.intent_id,
            "account_ref": m.account_ref,
            "mode": _v(m.mode),
            "symbol": m.symbol,
            "action": _v(m.action),
            "created_at": m.created_at,
            "expires_at": m.expires_at,
        },
        _intent_like("management"),
    ),
    RiskDecision: Spec(
        "risk_decisions",
        ("decision_id",),
        lambda m: {
            "decision_id": m.decision_id,
            "intent_id": m.intent_id,
            "status": _v(m.status),
            "mandate_id": m.mandate_id,
            "mandate_version": m.mandate_version,
            "decided_at": m.decided_at,
        },
    ),
    ComplianceDecision: Spec(
        "compliance_decisions",
        ("decision_id",),
        lambda m: {
            "decision_id": m.decision_id,
            "intent_id": m.intent_id,
            "status": _v(m.status),
            "decided_at": m.decided_at,
        },
    ),
    OrderCommand: Spec(
        "order_commands",
        ("command_id",),
        lambda m: {
            "command_id": m.command_id,
            "intent_id": m.intent_id,
            "risk_decision_id": m.risk_decision_id,
            "compliance_decision_id": m.compliance_decision_id,
            "account_ref": m.account_ref,
            "mode": _v(m.mode),
            "symbol": m.symbol,
            "comment": m.comment,
            "created_at": m.created_at,
            "expires_at": m.expires_at,
            "key_id": m.key_id,
        },
        _order_like("order"),
    ),
    ManagementCommand: Spec(
        "management_commands",
        ("command_id",),
        lambda m: {
            "command_id": m.command_id,
            "reason": _v(m.reason),
            "action": _v(m.action),
            "management_intent_id": m.management_intent_id,
            "risk_decision_id": m.risk_decision_id,
            "compliance_decision_id": m.compliance_decision_id,
            "kill_switch_command_id": m.kill_switch_command_id,
            "account_ref": m.account_ref,
            "mode": _v(m.mode),
            "symbol": m.symbol,
            "comment": m.comment,
            "created_at": m.created_at,
            "expires_at": m.expires_at,
            "key_id": m.key_id,
        },
        _order_like("management"),
    ),
    ExecutionReport: Spec(
        "execution_reports",
        ("report_id",),
        lambda m: {
            "report_id": m.report_id,
            "command_id": m.command_id,
            "status": _v(m.status),
            "account_ref": m.account_ref,
            "mode": _v(m.mode),
            "order_ticket": m.order_ticket,
            "deal_ticket": m.deal_ticket,
            "position_ticket": m.position_ticket,
            "reported_at": m.reported_at,
            "data_origin": _v(m.data_origin),
        },
    ),
    DealRecord: Spec(
        "deals",
        ("login", "server", "deal_ticket"),  # un ticket de transaction du serveur n'est enregistré qu'une fois
        lambda m: {
            "record_id": m.record_id,
            "account_ref": m.account_ref,
            "login": m.login,
            "server": m.server,
            "deal_ticket": m.deal_ticket,
            "position_ticket": m.position_ticket,
            "origin": _v(m.origin),
            "command_id": m.command_id,
            "mode": _v(m.mode),
            "executed_at": m.executed_at,
            "data_origin": _v(m.data_origin),
        },
    ),
    TradeRecord: Spec(
        "trades",
        ("trade_id", "revision"),
        lambda m: {
            "trade_id": m.trade_id,
            "revision": m.revision,
            "account_ref": m.account_ref,
            "mode": _v(m.mode),
            "mandate_id": m.mandate_id,
            "position_ticket": m.position_ticket,
            "status": _v(m.status),
            "opened_at": m.opened_at,
            "closed_at": m.closed_at,
            "data_origin": _v(m.data_origin),
        },
    ),
    LedgerEntry: Spec(
        "ledger_entries",
        ("entry_id",),
        lambda m: {
            "entry_id": m.entry_id,
            "account_ref": m.account_ref,
            "mandate_id": m.mandate_id,
            "seq": m.seq,
            "prev_hash": m.prev_hash,
            "hash": m.hash,
            "kind": _v(m.kind),
            "amount": m.amount,
            "cycle_id": m.cycle_id,
            "corrects_entry_id": m.corrects_entry_id,
            "effective_at": m.effective_at,
            "entry_recorded_at": m.recorded_at,
            "data_origin": _v(m.data_origin),
        },
    ),
    MandateLedgerState: Spec(
        "ledger_states",
        ("account_ref", "mandate_id", "as_of"),
        lambda m: {
            "account_ref": m.account_ref,
            "mandate_id": m.mandate_id,
            "as_of": m.as_of,
            "ledger_head_seq": m.ledger_head_seq,
        },
    ),
    CycleClosure: Spec(
        "cycle_closures",
        ("account_ref", "mandate_id", "cycle_id"),  # un cycle ne se clôt qu'une fois
        lambda m: {
            "closure_id": m.closure_id,
            "account_ref": m.account_ref,
            "mandate_id": m.mandate_id,
            "cycle_id": m.cycle_id,
            "ended_at": m.ended_at,
            "last_entry_seq": m.last_entry_seq,
            "ledger_head_hash": m.ledger_head_hash,
        },
        _cycle,
    ),
    TargetEvent: Spec(
        "target_events",
        ("event_id",),
        lambda m: {
            "event_id": m.event_id,
            "account_ref": m.account_ref,
            "mandate_id": m.mandate_id,
            "cycle_id": m.cycle_id,
            "at": m.at,
        },
    ),
    ShadowMandateResult: Spec(
        "shadow_results",
        ("period_id", "mandate_id", "account_ref"),
        lambda m: {
            "period_id": m.period_id,
            "mandate_id": m.mandate_id,
            "account_ref": m.account_ref,
            "data_origin": _v(m.data_origin),
        },
    ),
    KillSwitchCommand: Spec(
        "kill_switch_commands",
        ("command_id",),
        lambda m: {"command_id": m.command_id, "level": _v(m.level), "origin": _v(m.origin), "issued_at": m.issued_at},
    ),
    KillSwitchState: Spec("kill_switch_states", (), lambda m: {"level": _v(m.level), "since": m.since}),
    QualificationCertificate: Spec(
        "certificates",
        ("certificate_id",),
        lambda m: {
            "certificate_id": m.certificate_id,
            "strategy_id": m.strategy_id,
            "issued_at": m.issued_at,
            "expires_at": m.expires_at,
        },
    ),
    EvaluationWindows: Spec("evaluation_windows", ("payload_key",), lambda m: {}),
    Alert: Spec(
        "alerts",
        ("alert_id",),
        lambda m: {
            "alert_id": m.alert_id,
            "dedup_key": m.dedup_key,
            "severity": _v(m.severity),
            "code": m.code,
            "raised_at": m.raised_at,
        },
    ),
    AccountSnapshot: Spec(
        "account_snapshots",
        ("snapshot_id",),
        lambda m: {
            "snapshot_id": m.snapshot_id,
            "account_ref": m.account_ref,
            "mode": _v(m.mode),
            "captured_at": m.captured_at,
            "data_origin": _v(m.data_origin),
        },
    ),
    SymbolSpec: Spec(
        "symbol_specs",
        ("account_ref", "symbol", "captured_at"),
        lambda m: {"account_ref": m.account_ref, "symbol": m.symbol, "captured_at": m.captured_at},
    ),
    CalendarEvent: Spec(
        "calendar_events",
        ("value_id", "captured_at"),
        lambda m: {
            "value_id": m.value_id,
            "captured_at": m.captured_at,
            "event_time_utc": m.time_utc,
            "currency": m.currency,
            "importance": _v(m.importance),
        },
    ),
    ExperimentCampaign: Spec(
        "experiment_campaigns",
        ("campaign_id", "version"),
        lambda m: {
            "campaign_id": m.campaign_id,
            "version": m.version,
            "mode": _v(m.mode),
            "starts_at": m.starts_at,
            "ends_at": m.ends_at,
            "data_origin": _v(m.data_origin),
        },
    ),
    TradingExperimentResult: Spec(
        "experiment_results",
        ("experiment_id", "campaign_id", "payload_sha256"),
        lambda m: {
            "experiment_id": m.experiment_id,
            "campaign_id": m.campaign_id,
            "account_ref": m.account_ref,
            "mandate_id": m.mandate_id,
            "data_origin": _v(m.data_origin),
        },
    ),
    CostEntry: Spec(
        "costs",
        ("cost_id",),
        lambda m: {
            "cost_id": m.cost_id,
            "scope": _v(m.scope),
            "experiment_id": m.experiment_id,
            "category": _v(m.category),
            "period_start": m.period_start,
            "period_end": m.period_end,
            "amount_usd": m.amount_usd,
        },
    ),
    PortfolioReport: Spec(
        "portfolio_reports",
        ("report_id",),
        lambda m: {
            "report_id": m.report_id,
            "generated_at": m.generated_at,
            "period_start": m.period_start,
            "period_end": m.period_end,
        },
    ),
}


def payload_of(model: ContractModel) -> tuple[str, str]:
    """JSON canonique exact du contrat et son empreinte SHA-256."""
    raw = canonical_json(model)
    return raw.decode("utf-8"), hashlib.sha256(raw).hexdigest()


def _insert(connection: Connection, table: str, values: Mapping[str, Any], key: tuple[str, ...]) -> bool:
    columns = ", ".join(values)
    params = ", ".join(f":{name}" for name in values)
    conflict = f"ON CONFLICT ({', '.join(key)}) DO NOTHING" if key else ""
    row = connection.execute(
        text(f"INSERT INTO tia.{table} ({columns}) VALUES ({params}) {conflict} RETURNING 1"),  # noqa: S608 - colonnes des SPECS
        dict(values),
    ).first()
    return row is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class PositionTickets:
    """Numéros sous lesquels la base connaît une position. ``shared`` : elle connaît aussi son ticket actuel sous un
    autre identifiant, qui est alors dans ``numbers``."""

    numbers: frozenset[int]
    shared: bool


class ContractStore:
    """Écriture et lecture des contrats. Le moteur porte le rôle de service ; la base refuse ce que le rôle n'a pas
    le droit d'écrire (moindre privilège), même si l'appelant se trompe."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    @contextmanager
    def _tx(self, connection: Connection | None) -> Iterator[Connection]:
        if connection is not None:
            yield connection
            return
        with self._engine.begin() as own:
            yield own

    def put(self, model: ContractModel, *, connection: Connection | None = None) -> Stored:
        spec = SPECS.get(type(model))
        if spec is None:
            raise TypeError(f"contrat sans table : {type(model).__name__}")
        payload, sha = payload_of(model)
        values = {**spec.columns(model), "payload": payload, "payload_sha256": sha}
        if spec.table == "evaluation_windows":
            values["payload_key"] = sha
        with self._tx(connection) as tx:
            if isinstance(model, LedgerEntry):
                self._check_ledger_link(tx, model)
            if spec.parent is not None:
                parent_table, parent_values, parent_key = spec.parent(model)
                if not _insert(tx, parent_table, parent_values, parent_key):
                    self._check_parent(tx, parent_table, parent_values, parent_key)
            if _insert(tx, spec.table, values, spec.key):
                return Stored(duplicate=False, payload_sha256=sha)
            existing = tx.execute(
                text(
                    f"SELECT payload_sha256 FROM tia.{spec.table} WHERE "  # noqa: S608 - colonnes des SPECS
                    + " AND ".join(f"{name} = :{name}" for name in spec.key)
                ),
                {name: values[name] for name in spec.key},
            ).first()
            if existing is None or existing.payload_sha256 != sha:
                raise RecordConflictError(f"{spec.table} : clé déjà enregistrée avec un autre contenu")
            return Stored(duplicate=True, payload_sha256=sha)

    @staticmethod
    def _check_parent(tx: Connection, table: str, values: Mapping[str, Any], key: tuple[str, ...]) -> None:
        row = (
            tx.execute(
                text(f"SELECT * FROM tia.{table} WHERE " + " AND ".join(f"{k} = :{k}" for k in key)),  # noqa: S608 - SPECS
                {k: values[k] for k in key},
            )
            .mappings()
            .one()
        )
        if any(row[name] != value for name, value in values.items()):
            raise RecordConflictError(f"{table} : identifiant déjà utilisé par un autre objet")

    @staticmethod
    def _check_ledger_link(tx: Connection, entry: LedgerEntry) -> None:
        if chain_hash(entry) != entry.hash:
            raise RecordIntegrityError("entrée comptable : empreinte invalide")
        tx.execute(
            text("SELECT pg_advisory_xact_lock(:k)"), {"k": advisory_key("ledger", entry.account_ref, entry.mandate_id)}
        )
        head = tx.execute(
            text(
                "SELECT seq, hash, entry_id FROM tia.ledger_entries WHERE account_ref = :a AND mandate_id = :m "
                "ORDER BY seq DESC LIMIT 1"
            ),
            {"a": entry.account_ref, "m": entry.mandate_id},
        ).first()
        if head is not None and head.entry_id == entry.entry_id:
            return  # réécriture de la tête : l'idempotence est vérifiée par l'empreinte
        expected_seq, expected_prev = (0, GENESIS) if head is None else (int(head.seq) + 1, str(head.hash))
        if entry.seq != expected_seq or entry.prev_hash != expected_prev:
            already = tx.execute(
                text("SELECT 1 FROM tia.ledger_entries WHERE entry_id = :e"), {"e": entry.entry_id}
            ).first()
            if already is None:
                raise RecordIntegrityError(
                    f"registre comptable {entry.account_ref}/{entry.mandate_id} : attendu seq {expected_seq}"
                )

    def get[T: ContractModel](self, cls: type[T], **key: Any) -> T | None:
        spec = SPECS[cls]
        names = spec.key or tuple(key)
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    f"SELECT payload, payload_sha256 FROM tia.{spec.table} WHERE "  # noqa: S608 - colonnes des SPECS
                    + " AND ".join(f"{name} = :{name}" for name in names)
                ),
                {name: key[name] for name in names},
            ).first()
        return None if row is None else _load(cls, row.payload, row.payload_sha256, spec.table)

    def command_using(
        self, *, intent_id: UUID, risk_decision_id: UUID, compliance_decision_id: UUID, connection: Connection
    ) -> UUID | None:
        """Commande d'ouverture ayant déjà consommé cette intention ou l'une de ces décisions (jalon 1.6)."""
        row = connection.execute(
            text(
                "SELECT command_id FROM tia.order_commands WHERE intent_id = :i OR risk_decision_id = :r "
                "OR compliance_decision_id = :c ORDER BY command_id LIMIT 1"
            ),
            {"i": intent_id, "r": risk_decision_id, "c": compliance_decision_id},
        ).first()
        return None if row is None else UUID(str(row.command_id))

    def position_closes(
        self, account_ref: str, position_ticket: int, *, connection: Connection
    ) -> tuple[ManagementCommand | DamagedClose, ...]:
        """Toutes les fermetures, complètes ou partielles, signées pour cette position, dans l'ordre de leur date
        signée, quel qu'en soit le motif. Aucune limite : cette date vient d'une horloge qui peut reculer, et une
        fermeture sans issue sortirait d'une liste bornée. Le ticket se lit dans le contenu signé, revérifié contre son
        empreinte.

        Celles signées sous un ticket que la base connaît pour cet identifiant (``tia.position_tickets``) y sont aussi :
        une demande faite sous l'ancien ticket trouve la fermeture signée sous le nouveau. Si le numéro donné n'est pas
        l'identifiant de la position cherchée, l'appelant écarte celles d'un autre ticket.

        **Une ligne abîmée n'arrête pas la lecture des autres** (``DamagedClose``). Elle est rendue pour toute position
        du compte : elle vise peut-être celle-ci, et l'appelant en juge. La base compare chaque texte à son empreinte,
        puis essaie de le lire avant d'y chercher un numéro : une conversion directe échouerait pour tout le compte.

        Prend d'abord un verrou consultatif par compte et ticket, tenu jusqu'à la fin de la transaction fournie : deux
        appelants qui lisent puis écrivent une fermeture du même ticket passent l'un après l'autre, et le second lit ce
        que le premier a validé (instruction distincte du verrou, sous ``READ COMMITTED``)."""
        key = advisory_key("tia.position_closes", account_ref, str(position_ticket))
        connection.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})
        rows = connection.execute(
            text(
                "SELECT command_id, symbol, expires_at, payload, payload_sha256, ticket FROM ("
                "SELECT command_id, symbol, created_at, expires_at, payload, payload_sha256, "
                "encode(sha256(convert_to(payload, 'UTF8')), 'hex') = payload_sha256 AS unchanged, "
                "CASE WHEN pg_input_is_valid(payload, 'jsonb') "
                "THEN CASE WHEN pg_input_is_valid(payload::jsonb ->> 'position_ticket', 'bigint') "
                "THEN (payload::jsonb ->> 'position_ticket')::bigint END END AS ticket "
                "FROM tia.management_commands WHERE account_ref = :a AND action IN ('CLOSE', 'PARTIAL_CLOSE')"
                ") AS closes WHERE unchanged IS NOT TRUE OR ticket IS NULL OR ticket = ANY (ARRAY("
                "SELECT CAST(:t AS bigint) UNION SELECT position_ticket FROM tia.position_tickets "
                "WHERE account_ref = :a AND position_identifier = :t)) "
                "ORDER BY created_at, command_id"
            ),
            {"a": account_ref, "t": position_ticket},
        ).all()
        return tuple(_close(row, account_ref) for row in rows)

    def damaged_closes(self, account_ref: str) -> tuple[DamagedClose, ...]:
        """Toutes les fermetures abîmées du compte, sans demander de fermeture. Chacune se juge comme dans
        ``position_closes`` : une seule règle, donc une seule réponse. Un texte intact que le contrat refuse y est donc
        aussi, alors qu'une fermeture demandée pour une autre position ne le rend pas. Relit toutes les fermetures du
        compte : à demander rarement."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT command_id, symbol, expires_at, payload, payload_sha256, "
                    "CASE WHEN pg_input_is_valid(payload, 'jsonb') "
                    "THEN CASE WHEN pg_input_is_valid(payload::jsonb ->> 'position_ticket', 'bigint') "
                    "THEN (payload::jsonb ->> 'position_ticket')::bigint END END AS ticket "
                    "FROM tia.management_commands WHERE account_ref = :a AND action IN ('CLOSE', 'PARTIAL_CLOSE') "
                    "ORDER BY created_at, command_id"
                ),
                {"a": account_ref},
            ).all()
        read = (_close(row, account_ref) for row in rows)
        return tuple(one for one in read if isinstance(one, DamagedClose))

    def cancellations(self, account_ref: str) -> tuple[ManagementCommand, ...]:
        """Toutes les annulations d'ordres en attente signées pour ce compte, dans l'ordre de leur date signée."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT payload, payload_sha256 FROM tia.management_commands "
                    "WHERE account_ref = :a AND action = 'CANCEL_PENDING' ORDER BY created_at, command_id"
                ),
                {"a": account_ref},
            ).all()
        return tuple(_load(ManagementCommand, row.payload, row.payload_sha256, "management_commands") for row in rows)

    def position_tickets(
        self, account_ref: str, position_identifier: int, position_ticket: int, *, connection: Connection
    ) -> PositionTickets:
        """Retient que cette position porte aujourd'hui ce ticket, et rend tous ses numéros connus de la base (ADR 0048,
        amendement 2). À n'appeler que si les deux numéros diffèrent, sous le verrou de l'identifiant
        (``position_closes``). S'écrit dans la transaction fournie, donc avec la commande signée ou pas du tout.

        Un ticket déjà écrit pour une autre position ne retient aucune sortie : les deux paires se gardent, et
        ``shared`` le dit à l'appelant, qui alerte."""
        given = {"a": account_ref, "t": position_ticket, "i": position_identifier}
        connection.execute(
            text(
                "INSERT INTO tia.position_tickets (account_ref, position_ticket, position_identifier) "
                "VALUES (:a, :t, :i) ON CONFLICT (account_ref, position_ticket, position_identifier) DO NOTHING"
            ),
            given,
        )
        rows = connection.execute(
            text(
                "SELECT position_ticket, position_identifier FROM tia.position_tickets "
                "WHERE account_ref = :a AND (position_identifier = :i OR position_ticket = :t)"
            ),
            given,
        ).all()
        return PositionTickets(
            numbers=frozenset(int(number) for row in rows for number in (row.position_ticket, row.position_identifier)),
            shared=any(int(row.position_identifier) != position_identifier for row in rows),
        )

    def intent_history(self, account_ref: str, *, since: datetime, now: datetime) -> IntentRecords:
        """Intentions du compte créées depuis ``since`` **ou** encore valables à ``now``, dans l'ordre de création, et
        celles qu'une commande d'ouverture a consommées. Une seule requête : les deux viennent du même instantané.
        ``EXISTS`` ne dédouble jamais une intention. Chaque contenu est revérifié contre son empreinte, et une
        intention qui ne nomme pas le compte lu est une incohérence (``RecordIntegrityError``)."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT t.payload, t.payload_sha256, "
                    "EXISTS (SELECT 1 FROM tia.order_commands o WHERE o.intent_id = t.intent_id) AS commanded "
                    "FROM tia.trade_intents t WHERE t.account_ref = :a AND (t.created_at >= :s OR t.expires_at > :n) "
                    "ORDER BY t.created_at, t.intent_id"
                ),
                {"a": account_ref, "s": since, "n": now},
            ).all()
        intents = tuple(_load(TradeIntent, row.payload, row.payload_sha256, "trade_intents") for row in rows)
        if any(intent.account_ref != account_ref for intent in intents):
            raise RecordIntegrityError(f"trade_intents : intention d'un autre compte lue pour {account_ref}")
        commanded = frozenset(intent.intent_id for intent, row in zip(intents, rows, strict=True) if row.commanded)
        return IntentRecords(intents=intents, commanded=commanded)

    def live_intents(self, account_ref: str, *, now: datetime) -> tuple[TradeIntent, ...]:
        """Intentions du compte encore valables à ``now``, dans l'ordre de création. Ne lit que ``trade_intents`` :
        c'est la relecture du producteur, sous un rôle qui ne lit pas les commandes (migration 0014). Chaque contenu est
        revérifié contre son empreinte, et une intention d'un autre compte est une incohérence."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT payload, payload_sha256 FROM tia.trade_intents WHERE account_ref = :a AND expires_at > :n "
                    "ORDER BY created_at, intent_id"
                ),
                {"a": account_ref, "n": now},
            ).all()
        intents = tuple(_load(TradeIntent, row.payload, row.payload_sha256, "trade_intents") for row in rows)
        if any(intent.account_ref != account_ref for intent in intents):
            raise RecordIntegrityError(f"trade_intents : intention d'un autre compte lue pour {account_ref}")
        return intents

    def symbol_spec_as_of(self, account_ref: str, symbol: str, at: datetime) -> SymbolSpec | None:
        """Dernière spécification relevée au plus tard à ``at`` : jamais une valeur relevée après (anticipation)."""
        with self._engine.connect() as connection:
            row = connection.execute(
                text(
                    "SELECT payload, payload_sha256 FROM tia.symbol_specs WHERE account_ref = :a AND symbol = :s "
                    "AND captured_at <= :at ORDER BY captured_at DESC LIMIT 1"
                ),
                {"a": account_ref, "s": symbol, "at": at},
            ).first()
        return None if row is None else _load(SymbolSpec, row.payload, row.payload_sha256, "symbol_specs")

    def calendar_as_of(self, at: datetime, start: datetime, end: datetime) -> list[CalendarEvent]:
        """Événements prévus entre ``start`` et ``end``, dans la dernière version relevée au plus tard à ``at`` : une
        valeur publiée (``actual``) ou révisée après ``at`` n'est jamais visible."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT DISTINCT ON (value_id) payload, payload_sha256 FROM tia.calendar_events "
                    "WHERE captured_at <= :at AND event_time_utc >= :start AND event_time_utc < :end "
                    "ORDER BY value_id, captured_at DESC"
                ),
                {"at": at, "start": start, "end": end},
            ).all()
        events = [_load(CalendarEvent, row.payload, row.payload_sha256, "calendar_events") for row in rows]
        return sorted(events, key=lambda event: (event.time_utc, event.value_id))

    def ledger(self, account_ref: str, mandate_id: str) -> list[LedgerEntry]:
        """Chaîne comptable complète, revérifiée (séquence, chaînage, empreintes)."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                text(
                    "SELECT payload, payload_sha256 FROM tia.ledger_entries WHERE account_ref = :a AND mandate_id = :m "
                    "ORDER BY seq"
                ),
                {"a": account_ref, "m": mandate_id},
            ).all()
        entries = [_load(LedgerEntry, row.payload, row.payload_sha256, "ledger_entries") for row in rows]
        prev = GENESIS
        for position, entry in enumerate(entries):
            if entry.seq != position or entry.prev_hash != prev or chain_hash(entry) != entry.hash:
                raise RecordIntegrityError(f"registre comptable {account_ref}/{mandate_id} : rompu à {position}")
            prev = entry.hash
        return entries


def _load[T: ContractModel](cls: type[T], payload: str, sha: str, table: str) -> T:
    if hashlib.sha256(payload.encode("utf-8")).hexdigest() != sha:
        raise RecordIntegrityError(f"{table} : contenu différent de son empreinte")
    model = cls.model_validate(json.loads(payload))
    if payload_of(model)[1] != sha:
        raise RecordIntegrityError(f"{table} : contenu non canonique")
    return model


def _close(row: Any, account_ref: str) -> ManagementCommand | DamagedClose:
    """Un texte illisible, changé, refusé par le contrat ou sans numéro de position lisible en base donne la même
    réponse : seules ses colonnes comptent."""
    if row.ticket is not None:
        with suppress(RecordIntegrityError, ValueError):  # ``ValidationError`` et ``JSONDecodeError`` en sont
            return _load(ManagementCommand, row.payload, row.payload_sha256, "management_commands")
    unchanged = hashlib.sha256(row.payload.encode("utf-8")).hexdigest() == row.payload_sha256
    return DamagedClose(
        command_id=UUID(str(row.command_id)),
        account_ref=account_ref,
        symbol=row.symbol,
        expires_at=row.expires_at,
        only_from_its_position=unchanged and row.ticket is not None,
    )
