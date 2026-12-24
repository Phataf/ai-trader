"""Vues de la simulation (migration 0019) : chaque lecture confrontée au schéma réel et aux droits, sous ``tia_ui``.

Les données sont écrites par les écrivains du dépôt, sous les rôles des services. Une identité témoin, un ticket
témoin et un texte libre témoin sont posés dans les charges : aucun ne doit sortir d'une vue, d'une réponse ni de
l'API.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError
from typer.testing import CliRunner

from tests.control_service_support import deal
from tests.factories import NOW, command, intent
from tests.integration.pg_command_journal_support import journal
from tests.integration.pg_entry_outcomes_support import proven
from tests.pg_support import PgTestDatabase
from traderia.api.accounts import DeclaredAccounts
from traderia.api.app import API_PREFIX, create_app
from traderia.api.read import PgReadRepository
from traderia.api.schemas import Availability
from traderia.api.serve import ApiServeRefusedError
from traderia.api.simulation_chain import PgSimulationReads
from traderia.api.startup_rights import (
    SIMULATION_VIEW_MESSAGE,
    rights_deviations,
    rights_refusal,
    simulation_rights_deviations,
)
from traderia.api.views import Assembler
from traderia.cli import api as api_cli
from traderia.cli import app as cli
from traderia.cli.api import check_role
from traderia.core.contracts import (
    CheckResult,
    ComplianceDecision,
    ComplianceStatus,
    RiskDecision,
    RiskDecisionStatus,
)
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import migrate
from traderia.storage.db import roles as r
from traderia.storage.db.records import ContractStore

pytestmark = pytest.mark.integration

ACCOUNT = "sim-s01"
LOGIN, SERVER, TICKET = 87654321, "Fictif-Serveur 7", 424242424
FREE_TEXT = "TEXTE-LIBRE-TEMOIN"
WITNESSES = (str(LOGIN), "Fictif-Serveur", str(TICKET), FREE_TEXT)
VIEWS = tuple(r.UI_SIMULATION_VIEW_COLUMNS)
RULE = "risk.ledger.trades_per_day"

# Colonnes des tables que chaque vue lit, et elles seules. ``commands`` ne lit ni charge ni commentaire.
SOURCES: dict[str, dict[str, set[str]]] = {
    "ui_sim_intents": {"trade_intents": {"intent_id", "account_ref", "created_at", "symbol", "data_origin", "payload"}},
    "ui_sim_risk_decisions": {
        "risk_decisions": {"intent_id", "decided_at", "status", "payload"},
        "trade_intents": {"intent_id", "data_origin"},
    },
    "ui_sim_compliance_decisions": {
        "compliance_decisions": {"intent_id", "decided_at", "status", "payload"},
        "trade_intents": {"intent_id", "data_origin"},
    },
    "ui_sim_commands": {
        "order_commands": {"command_id", "intent_id", "created_at", "expires_at"},
        "trade_intents": {"intent_id", "data_origin"},
    },
    # par la vue des états (0018), pour sa règle : état absent si la tête et la dernière ligne ne concordent pas
    "ui_sim_executions": {"command_states": {"command_id", "kind", "data_origin", "status", "noted_at"}},
    "ui_sim_positions": {
        "deals": {"record_id", "account_ref", "position_ticket", "executed_at", "data_origin", "payload"}
    },
    "ui_sim_blocks": {
        "durable_blocks": {"account_ref", "kind", "posed_at", "first_seq", "last_seq"},
        "durable_readings": {"account_ref", "reading_seq", "data_origin"},
    },
}


class Seeded:
    approved: UUID
    refused: UUID
    command: UUID


def _seed(base: PgTestDatabase) -> Seeded:
    seeded = Seeded()
    strategy = ContractStore(base.as_role("tia_strategy"))
    control = ContractStore(base.as_role("tia_control"))
    execution = ContractStore(base.as_role("tia_exec"))
    wanted = intent(account_ref=ACCOUNT, rationale=FREE_TEXT)
    unwanted = intent(account_ref=ACCOUNT, rationale=FREE_TEXT, created_at=NOW + timedelta(seconds=1))
    strategy.put(wanted)
    strategy.put(unwanted)
    seeded.approved, seeded.refused = wanted.intent_id, unwanted.intent_id
    passed = CheckResult(rule_id="all-good", passed=True, detail=FREE_TEXT)
    failed = CheckResult(rule_id=RULE, passed=False, detail=FREE_TEXT)
    risk = RiskDecision(
        decision_id=uuid7(),
        intent_id=wanted.intent_id,
        decided_at=NOW,
        status=RiskDecisionStatus.APPROVED,
        mandate_id=ACCOUNT,
        mandate_version=1,
        volume_lots=Decimal("0.02"),
        risk_amount=Decimal("2.5"),
        risk_fraction=Decimal("0.02"),
        margin_required=Decimal("10"),
        ledger_equity_before=Decimal("100"),
        checks=(passed,),
    )
    compliance = ComplianceDecision(
        decision_id=uuid7(),
        intent_id=wanted.intent_id,
        decided_at=NOW,
        status=ComplianceStatus.ALLOWED,
        checks=(passed,),
    )
    rejected = RiskDecision(
        decision_id=uuid7(),
        intent_id=unwanted.intent_id,
        decided_at=NOW,
        status=RiskDecisionStatus.REJECTED,
        mandate_id=ACCOUNT,
        mandate_version=1,
        ledger_equity_before=Decimal("100"),
        checks=(passed, failed),
    )
    # Seconde décision de la même intention, postérieure à la commande : elle ne la décrit pas et ne multiplie rien.
    later = rejected.model_copy(
        update={"decision_id": uuid7(), "intent_id": wanted.intent_id, "decided_at": NOW + timedelta(seconds=3)}
    )
    for item in (risk, compliance, rejected, later):
        control.put(item)
    seeded.command = uuid7()
    order = command(
        command_id=seeded.command,
        comment=order_comment(seeded.command),
        intent_id=wanted.intent_id,
        risk_decision_id=risk.decision_id,
        compliance_decision_id=compliance.decision_id,
        account_ref=ACCOUNT,
        expected_login=LOGIN,
        expected_server=SERVER,
    )
    control.put(order)
    proven(base, order)  # sans sa preuve d'audit, une ouverture ne part pas (migration 0020)
    # L'issue comme le service l'écrit : par ``tia.move_command``, sous ``tia_exec``. Le motif est un témoin.
    connector = journal(base, ACCOUNT)
    connector.move(seeded.command, CommandStatus.PENDING, CommandStatus.SENDING, FREE_TEXT)
    connector.move(seeded.command, CommandStatus.SENDING, CommandStatus.FILLED, FREE_TEXT)
    own = {"account_ref": ACCOUNT, "login": LOGIN, "server": SERVER, "comment": FREE_TEXT}
    closed = own | {"position_ticket": TICKET}
    execution.put(deal(seeded.command, **closed, at=NOW, price=Decimal("4560"), commission=Decimal("-0.5")))
    execution.put(
        deal(
            None,
            **closed,
            at=NOW + timedelta(minutes=5),
            price=Decimal("4570"),
            profit=Decimal("20"),
            swap=Decimal("-0.1"),
        )
    )
    execution.put(deal(seeded.command, **own, position_ticket=TICKET + 1, at=NOW + timedelta(minutes=6)))
    with base.engine.begin() as connection:  # posé par l'administrateur : le publier demanderait une passe entière
        connection.execute(text("INSERT INTO tia.durable_reading_accounts (account_ref) VALUES (:a)"), {"a": ACCOUNT})
        connection.execute(
            text(
                "INSERT INTO tia.durable_blocks (account_ref, kind, first_seq, last_seq, posed_at, reason, "
                "committed_seq) VALUES (:a, 'LOSS_LOCK', 1, 1, :at, :reason, 1)"
            ),
            {"a": ACCOUNT, "at": NOW, "reason": FREE_TEXT},
        )
    return seeded


@pytest.fixture(scope="module")
def base(pg_db: PgTestDatabase) -> Iterator[tuple[PgTestDatabase, Seeded]]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database, _seed(database)


def rows(database: PgTestDatabase, view: str) -> list[dict[str, Any]]:
    with database.as_role(r.UI_ROLE).connect() as connection:
        return [dict(row) for row in connection.execute(text(f"SELECT * FROM tia.{view}")).mappings()]  # noqa: S608


@contextmanager
def operational(pg_db: PgTestDatabase, revision: str = "head") -> Iterator[Engine]:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, revision, environment_kind=EnvironmentKind.OPERATIONAL)
        yield engine


def ui_deviations(engine: Engine, reader: Any = rights_deviations) -> list[str]:
    with engine.connect() as connection:
        return list(reader(connection, r.UI_ROLE))


# --- schéma et droits ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("view", VIEWS)
def test_each_view_returns_exactly_the_listed_columns(base: tuple[PgTestDatabase, Seeded], view: str) -> None:
    with base[0].as_role(r.UI_ROLE).connect() as connection:
        found = tuple(connection.execute(text(f"SELECT * FROM tia.{view} LIMIT 0")).keys())  # noqa: S608
    assert found == r.UI_SIMULATION_VIEW_COLUMNS[view]


@pytest.mark.parametrize("view", VIEWS)
def test_each_view_reads_exactly_the_listed_source_columns(base: tuple[PgTestDatabase, Seeded], view: str) -> None:
    query = text(
        "SELECT DISTINCT t.relname, a.attname FROM pg_rewrite AS w "
        "JOIN pg_depend AS d ON d.classid = 'pg_rewrite'::regclass AND d.objid = w.oid "
        "JOIN pg_class AS t ON t.oid = d.refobjid AND t.relkind IN ('r', 'v') "
        "JOIN pg_attribute AS a ON a.attrelid = t.oid AND a.attnum = d.refobjsubid "
        "WHERE w.ev_class = CAST(:view AS regclass) AND d.refobjsubid > 0"
    )
    found: dict[str, set[str]] = {}
    with base[0].engine.connect() as connection:
        for table, column in connection.execute(query, {"view": f"tia.{view}"}):
            found.setdefault(str(table), set()).add(str(column))
    assert found == SOURCES[view]


def test_no_witness_leaves_a_view(base: tuple[PgTestDatabase, Seeded]) -> None:
    for view in VIEWS:
        found = rows(base[0], view)
        assert found, view  # sinon l'essai ne prouverait rien
        written = json.dumps(found, default=str)
        assert not [witness for witness in WITNESSES if witness in written], view


@pytest.mark.parametrize("view", VIEWS)
def test_no_other_role_reads_a_view(base: tuple[PgTestDatabase, Seeded], view: str) -> None:
    for role in (role for role in r.ALL_SERVICE_ROLES if role != r.UI_ROLE):
        with pytest.raises(DBAPIError) as caught, base[0].as_role(role).connect() as connection:
            connection.execute(text(f"SELECT count(*) FROM tia.{view}"))  # noqa: S608
        assert getattr(caught.value.orig, "sqlstate", None) == "42501", role


def test_on_a_simulation_base_only_the_simulation_api_may_start(base: tuple[PgTestDatabase, Seeded]) -> None:
    ui = base[0].as_role(r.UI_ROLE)
    assert ui_deviations(ui, simulation_rights_deviations) == []
    found = ui_deviations(ui)
    columns = [
        f"lecture en trop tia.{view}.{column}"
        for view, names in r.UI_SIMULATION_VIEW_COLUMNS.items()
        for column in names
    ]
    assert sorted(found) == sorted(columns + [f"table tia.{view}:SELECT" for view in VIEWS])
    assert SIMULATION_VIEW_MESSAGE in rights_refusal(found, r.UI_ROLE)
    with pytest.raises(ApiServeRefusedError, match="api serve-sim"):
        check_role(ui, r.UI_ROLE)


def test_on_an_operational_base_the_views_have_no_reader(pg_db: PgTestDatabase) -> None:
    with operational(pg_db) as engine, engine.connect() as connection:
        assert rights_deviations(connection, r.UI_ROLE) == []  # la liste de l'API du propriétaire est inchangée
        for view in VIEWS:
            for role in r.ALL_SERVICE_ROLES:
                assert not connection.execute(
                    text("SELECT has_any_column_privilege(:role, CAST(:view AS regclass), 'SELECT')"),
                    {"role": role, "view": f"tia.{view}"},
                ).scalar_one(), (role, view)


@pytest.mark.parametrize("revision", ["0016", "head"], ids=["at-0016", "at-head"])
def test_the_owner_api_starts_and_answers_on_an_operational_base(
    pg_db: PgTestDatabase, monkeypatch: pytest.MonkeyPatch, revision: str
) -> None:
    """Le chemin de ``api serve`` sous ``tia_ui`` : type de base, droits, application assemblée, sans lecteur de
    simulation. Seuls la connexion (aucun coffre) et l'écoute sont remplacés. La base du propriétaire reste à 0016."""
    served: list[FastAPI] = []
    with operational(pg_db, revision) as engine:
        base = PgTestDatabase(pg_db.settings, pg_db.password, str(engine.url.database), engine)
        ui = base.as_role(r.UI_ROLE)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT kind FROM tia.environment")).scalar_one() == "OPERATIONAL"
            found = connection.execute(
                text("SELECT relname FROM pg_class WHERE relnamespace = 'tia'::regnamespace AND relname = ANY (:n)"),
                {"n": list(VIEWS)},
            ).scalars()
            present = sorted(found)
            readable = [
                view
                for view in present
                if connection.execute(
                    text("SELECT has_any_column_privilege(:role, CAST(:view AS regclass), 'SELECT')"),
                    {"role": r.UI_ROLE, "view": f"tia.{view}"},
                ).scalar_one()
            ]
        expected = (migrate.head_revision(), sorted(VIEWS)) if revision == "head" else ("0016", [])
        assert (migrate.current_revision(engine), present) == expected
        assert readable == []  # tia_ui ne lit aucune des sept vues sur une base opérationnelle

        monkeypatch.setattr(api_cli, "connect", lambda *_args: ui)
        monkeypatch.setattr(api_cli, "run_server", lambda app, _plan: served.append(app))
        try:
            result = CliRunner().invoke(cli.app, ["api", "serve"])
            assert result.exit_code == 0, result.output
            (app,) = served
            client = TestClient(app, base_url="http://127.0.0.1:8765")
            health = client.get(f"{API_PREFIX}/ops/health")
            environment = client.get(f"{API_PREFIX}/environment")
            assert (health.status_code, environment.status_code) == (200, 200)
            assert environment.json()["environment"]["availability"] == "AVAILABLE"
            assert environment.json()["environment"]["kind"] == "OPERATIONAL"
        finally:
            ui.dispose()


def test_down_then_up_removes_and_restores_the_views(pg_db: PgTestDatabase) -> None:
    present = text("SELECT count(*) FROM pg_views WHERE schemaname = 'tia' AND viewname = ANY (:names)")
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        for revision, expected in (("0018", 0), ("head", len(VIEWS))):
            (migrate.downgrade if revision == "0018" else migrate.upgrade)(database.engine, revision)
            with database.engine.connect() as connection:
                assert connection.execute(present, {"names": list(VIEWS)}).scalar_one() == expected


# --- valeurs, puis l'écran comparé à la base ----------------------------------------------------------------------


def test_the_positions_are_one_line_each_with_the_net_of_a_closed_one(base: tuple[PgTestDatabase, Seeded]) -> None:
    found = sorted(rows(base[0], "ui_sim_positions"), key=lambda row: row["opened_at"])
    closed, opened = found
    assert (closed["account_ref"], closed["symbol"], closed["side"]) == (ACCOUNT, "XAUUSD", "BUY")
    assert (closed["volume_lots"], closed["entry_price"], closed["exit_price"]) == (
        Decimal("0.02"),
        Decimal("4560"),
        Decimal("4570"),
    )
    assert closed["net_profit"] == Decimal("19.4")  # résultat brut, commission, swap et frais
    assert closed["closed_at"] == NOW + timedelta(minutes=5)
    assert (opened["closed_at"], opened["exit_price"], opened["net_profit"]) == (None, None, None)


LINES = "DELETE FROM tia.command_transitions WHERE command_id = :c"


@pytest.mark.parametrize(
    "damage",
    [
        ("UPDATE tia.command_journal_heads SET last_seq = 3 WHERE command_id = :c",),  # la tête dit plus que les lignes
        (LINES,),  # lignes disparues, tête présente
    ],
    ids=["head-ahead", "lines-gone"],
)
def test_a_head_that_disagrees_gives_an_unknown_state_and_time(pg_db: PgTestDatabase, damage: tuple[str, ...]) -> None:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        seeded = _seed(database)
        _tamper(database, seeded.command, *damage)
        (found,) = rows(database, "ui_sim_executions")
        assert (found["command_id"], found["status"], found["reported_at"]) == (seeded.command, None, None)


def test_a_command_with_no_passage_has_no_outcome_row(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        seeded = _seed(database)
        _tamper(database, seeded.command, LINES, "DELETE FROM tia.command_journal_heads WHERE command_id = :c")
        assert rows(database, "ui_sim_executions") == []
        assert len(rows(database, "ui_sim_commands")) == 1


def _tamper(database: PgTestDatabase, command_id: UUID, *statements: str) -> None:
    with database.engine.begin() as connection:  # falsification : déclencheurs contournés
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        for statement in statements:
            connection.execute(text(statement), {"c": command_id})


def _served_chain(database: PgTestDatabase) -> dict[str, Any]:
    ui = database.as_role(r.UI_ROLE)
    api = Assembler(
        PgReadRepository(ui),
        FixedClock(NOW + timedelta(hours=1)),
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
        simulation_reads=PgSimulationReads(ui),
    )
    client = TestClient(create_app(api), base_url="http://127.0.0.1:8766")
    return dict(client.get(f"{API_PREFIX}/simulation-chain").json())


DAMAGE = "UPDATE tia.deals SET payload = 'illisible' WHERE executed_at = :at"


@pytest.mark.parametrize("minutes", [0, 5], ids=["entry", "exit"])
def test_a_damaged_leg_never_drops_nor_reopens_a_position(pg_db: PgTestDatabase, minutes: int) -> None:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        _seed(database)
        with database.engine.begin() as connection:  # charge abîmée : déclencheurs contournés
            connection.execute(text("SET LOCAL session_replication_role = replica"))
            connection.execute(text(DAMAGE), {"at": NOW + timedelta(minutes=minutes)})
        assert len(rows(database, "ui_sim_positions")) == 2  # aucune position ne disparaît
        served = _served_chain(database)
        assert served["availability"] == "AVAILABLE"
        (damaged,) = [item for item in served["positions"] if item["status"] is None]
        assert (damaged["volume_lots"], damaged["closed_at"], damaged["net_profit"]) == (None, None, None)


def test_a_damaged_transaction_without_a_position_makes_the_section_say_so(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        _seed(database)
        with database.engine.begin() as connection:
            connection.execute(text("SET LOCAL session_replication_role = replica"))
            connection.execute(text(DAMAGE), {"at": NOW})
            connection.execute(text("UPDATE tia.deals SET position_ticket = NULL WHERE executed_at = :at"), {"at": NOW})
        assert _served_chain(database)["availability"] == "UNAVAILABLE"


def test_the_screens_show_what_the_base_holds(base: tuple[PgTestDatabase, Seeded]) -> None:
    database, seeded = base
    ui = database.as_role(r.UI_ROLE)
    api = Assembler(
        PgReadRepository(ui),
        FixedClock(NOW + timedelta(hours=1)),
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
        simulation_reads=PgSimulationReads(ui),
    )
    client = TestClient(create_app(api), base_url="http://127.0.0.1:8766")

    chain = client.get(f"{API_PREFIX}/simulation-chain").json()
    assert chain["availability"] == "AVAILABLE"
    refused, approved = chain["chains"]
    assert (refused["intent"]["intent_id"], approved["intent"]["intent_id"]) == (
        str(seeded.refused),
        str(seeded.approved),
    )
    assert [rule["rule_id"] for rule in refused["risk"]["failed_rules"]] == [RULE]
    assert (refused["command"], refused["execution"]) == (None, None)
    assert len(rows(database, "ui_sim_commands")) == len(rows(database, "ui_sim_executions")) == 1
    assert (approved["risk"]["status"], approved["risk"]["risk_amount"]) == ("APPROVED", "2.5")
    assert approved["command"]["signed"] is None
    assert approved["execution"]["status"] == "FILLED"
    assert approved["execution"]["broker_ticket_present"] == "UNREAD"  # jamais « faux » par défaut
    assert approved["execution"]["fill_price"] is None
    # aucun battement du service de contrôle sur cette base : la position sans fermeture n'est pas confirmée ouverte
    assert [position["status"] for position in chain["positions"]] == ["UNCONFIRMED", "CLOSED"]

    incidents = client.get(f"{API_PREFIX}/incidents").json()
    assert (incidents["refusals_availability"], incidents["unrecorded_refusals"]) == ("AVAILABLE", 0)
    assert [(item["engine"], item["intent_id"]) for item in incidents["refusals"]] == [
        ("RISK", str(seeded.approved)),  # la décision tardive reste un refus, montré à part
        ("RISK", str(seeded.refused)),
    ]
    assert [(item["account_ref"], item["kind"]) for item in incidents["blocks"]] == [(ACCOUNT, "LOSS_LOCK")]
    assert incidents["blocks"][0]["provenance"]["origin"] == "UNKNOWN"  # lecture absente : origine non démontrée

    written = json.dumps([chain, incidents])
    assert not [witness for witness in WITNESSES if witness in written]
