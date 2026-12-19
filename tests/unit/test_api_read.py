"""API de lecture (jalon 4.2) : états des données. Une panne, un objet absent ou une mesure ancienne ne deviennent
jamais une valeur, ni zéro, ni une provenance simulée ; seul un état reconnu, lu et frais est disponible."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, fields, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from traderia.api import read as r
from traderia.api.accounts import DeclaredAccounts, load_declared_accounts
from traderia.api.schemas import Availability, ChainState, ReportedStatus
from traderia.api.views import EXPECTED_SERVICES, Assembler, verify_chain
from traderia.core.ports import FixedClock
from traderia.storage.chained_log import GENESIS, record_hash
from traderia.storage.db import roles

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)


@dataclass
class FakeRepository:
    """Lectures brutes programmables ; une valeur ``Exception`` est levée à la lecture."""

    env: r.EnvironmentRow | Exception | None = field(
        default_factory=lambda: r.EnvironmentRow("SIMULATION", NOW - timedelta(days=3))
    )
    service_rows: Sequence[r.ServiceRow] | Exception = ()
    chain_streams: Sequence[r.ChainStream] | Exception = ()
    kill: r.KillSwitchRow | Exception | None = None
    queue_rows: Sequence[r.QueueRow] | Exception = field(
        default_factory=lambda: r.NotDeployedError("not_deployed", "42P01")
    )
    snapshots: Sequence[r.SnapshotRow] | Exception = ()
    clocks: Sequence[r.ClockRow] | Exception = ()

    @staticmethod
    def _give[T](value: T | Exception) -> T:
        if isinstance(value, Exception):
            raise value
        return value

    def environment(self) -> r.EnvironmentRow | None:
        return self._give(self.env)

    def services(self) -> Sequence[r.ServiceRow]:
        return self._give(self.service_rows)

    def chains(self) -> Sequence[r.ChainStream]:
        return self._give(self.chain_streams)

    def kill_switch(self) -> r.KillSwitchRow | None:
        return self._give(self.kill)

    def queue_summary(self) -> Sequence[r.QueueRow]:
        return self._give(self.queue_rows)

    def latest_snapshots(self) -> Sequence[r.SnapshotRow]:
        return self._give(self.snapshots)

    def latest_clocks(self) -> Sequence[r.ClockRow]:
        return self._give(self.clocks)


def assembler(repo: FakeRepository, declared: Callable[[], DeclaredAccounts] | None = None) -> Assembler:
    return Assembler(repo, FixedClock(NOW), declared or (lambda: DeclaredAccounts(Availability.NOT_DEPLOYED)))


UNAVAILABLE = r.ReadUnavailableError("OperationalError", "08006")


# --- environnement et base ----------------------------------------------------------------------------------------


def test_unreachable_database_is_unavailable_never_a_guessed_environment() -> None:
    response = assembler(FakeRepository(env=UNAVAILABLE)).environment()
    assert response.meta.database is Availability.UNAVAILABLE
    assert response.meta.environment is None
    assert response.environment.availability is Availability.UNAVAILABLE
    assert response.environment.expected_data_origin is None


def test_simulation_base_expects_simulated_rows() -> None:
    response = assembler(FakeRepository()).environment()
    assert response.environment.availability is Availability.AVAILABLE
    assert response.environment.expected_data_origin is not None
    assert response.environment.expected_data_origin.value == "SIMULATED"


def test_untyped_base_is_not_deployed() -> None:
    assert assembler(FakeRepository(env=None)).environment().environment.availability is Availability.NOT_DEPLOYED


# --- services -------------------------------------------------------------------------------------------------------


def test_no_heartbeat_row_means_not_deployed_for_every_expected_service() -> None:
    response = assembler(FakeRepository()).services()
    assert [s.service for s in response.services] == list(EXPECTED_SERVICES)
    assert "tia_ui" not in {s.service for s in response.services}
    for service in response.services:
        assert service.availability is Availability.NOT_DEPLOYED
        assert service.reported_status is None
        assert service.heartbeat_at is None


def test_failed_read_marks_every_service_unavailable_not_stopped() -> None:
    response = assembler(FakeRepository(service_rows=UNAVAILABLE)).services()
    assert {s.availability for s in response.services} == {Availability.UNAVAILABLE}
    assert all(s.reported_status is None for s in response.services)


def test_fresh_stale_and_unrecognized_heartbeats() -> None:
    rows = [
        r.ServiceRow("tia_exec", "running", NOW - timedelta(seconds=20), 4),
        r.ServiceRow("tia_control", "running", NOW - timedelta(minutes=10), 7),
        r.ServiceRow("tia_ops", "all good, server xm-01 login 1234", NOW - timedelta(seconds=5), 1),
        r.ServiceRow("tia_lab", "degraded", NOW + timedelta(minutes=5), 1),
    ]
    by_name = {s.service: s for s in assembler(FakeRepository(service_rows=rows)).services().services}
    assert by_name["tia_exec"].availability is Availability.AVAILABLE
    assert by_name["tia_exec"].reported_status is ReportedStatus.RUNNING
    assert by_name["tia_exec"].heartbeat_age_seconds == 20
    assert by_name["tia_control"].availability is Availability.STALE  # dernier état vert, mais trop ancien
    assert by_name["tia_ops"].availability is Availability.UNKNOWN
    assert by_name["tia_ops"].reported_status is ReportedStatus.UNRECOGNIZED  # texte libre jamais recopié
    assert by_name["tia_lab"].availability is Availability.UNKNOWN  # battement dans le futur : rien de démontré


def test_service_free_text_never_reaches_the_response() -> None:
    rows = [r.ServiceRow("tia_ops", "all good, server xm-01 login 1234", NOW, 1)]
    payload = assembler(FakeRepository(service_rows=rows)).services().model_dump_json()
    assert "xm-01" not in payload
    assert "1234" not in payload


# --- intégrité ------------------------------------------------------------------------------------------------------


def _chain(n: int) -> list[r.ChainRow]:
    rows, prev = [], GENESIS
    for seq in range(n):
        body = {"kind": "test", "n": seq}
        digest = record_hash(seq, prev, body)
        rows.append(r.ChainRow(seq, prev, digest, json.dumps(body), NOW - timedelta(minutes=n - seq)))
        prev = digest
    return rows


def test_chain_verification_detects_tampering_gaps_and_reordering() -> None:
    rows = _chain(4)
    assert verify_chain(rows, 4) is ChainState.VERIFIED
    tampered = [*rows[:2], r.ChainRow(2, rows[2].prev_hash, rows[2].hash, '{"kind":"edited","n":2}', NOW), rows[3]]
    assert verify_chain(tampered, 4) is ChainState.BROKEN
    assert verify_chain([rows[0], rows[2], rows[3]], 3) is ChainState.BROKEN
    assert verify_chain(rows[:3], 4) is ChainState.BROKEN  # ligne supprimée en fin de flux


def test_a_withheld_body_is_never_verified_and_still_checks_the_links() -> None:
    rows = _chain(4)
    withheld = [*rows[:2], replace(rows[2], body_json=None), rows[3]]
    assert verify_chain(withheld, 4) is ChainState.WITHHELD
    assert verify_chain([*withheld[:3], replace(rows[3], prev_hash="f" * 64)], 4) is ChainState.BROKEN
    edited = replace(rows[3], body_json='{"kind":"edited","n":3}')
    assert verify_chain([*withheld[:3], edited], 4) is ChainState.BROKEN  # une rupture prime sur un corps retenu


def test_integrity_states_without_any_invented_value() -> None:
    long_stream = r.ChainStream("audit_events", "long", 50_000, None, NOW)
    good = r.ChainStream("checkpoint_log", "audit", 4, tuple(_chain(4)), NOW - timedelta(minutes=1))
    response = assembler(FakeRepository(chain_streams=[long_stream, good])).integrity()
    by_stream = {c.stream: c for c in response.chains}
    assert by_stream["long"].state is ChainState.TOO_LONG
    assert by_stream["long"].availability is Availability.UNKNOWN  # jamais « vérifié » sans recalcul
    assert by_stream["audit"].state is ChainState.VERIFIED
    assert by_stream["audit"].availability is Availability.AVAILABLE
    assert response.kill_switch.availability is Availability.NOT_DEPLOYED
    assert response.kill_switch.level is None


def test_empty_journals_and_missing_queue_view_are_not_deployed_not_zero() -> None:
    response = assembler(FakeRepository()).integrity()
    assert response.chains == ()
    assert response.chains_availability is Availability.NOT_DEPLOYED
    assert response.queues.availability is Availability.NOT_DEPLOYED
    assert response.queues.queues == ()  # aucune file affichée à zéro quand la vue n'existe pas


def test_queue_view_permission_error_is_unavailable() -> None:
    denied = r.ReadUnavailableError("ProgrammingError", "42501")
    assert assembler(FakeRepository(queue_rows=denied)).integrity().queues.availability is Availability.UNAVAILABLE


def test_queue_aggregates_and_expired_lease() -> None:
    rows = [
        r.QueueRow("exec.commands", "claimed", 1, NOW, NOW, NOW - timedelta(seconds=30), 2),
        r.QueueRow("exec.commands", "ready", 3, NOW, NOW - timedelta(minutes=2), None, 0),
        r.QueueRow("ops.alerts", "dead", 2, NOW, NOW, None, 5),
    ]
    response = assembler(FakeRepository(queue_rows=rows)).integrity()
    by_queue = {q.queue: q for q in response.queues.queues}
    assert response.queues.availability is Availability.AVAILABLE
    assert by_queue["exec.commands"].ready == 3
    assert by_queue["exec.commands"].claimed == 1
    assert by_queue["exec.commands"].lease_expired is True
    assert by_queue["exec.commands"].oldest_ready_at == NOW - timedelta(minutes=2)
    assert by_queue["ops.alerts"].dead == 2
    assert by_queue["ops.alerts"].max_attempts_seen == 5
    assert by_queue["control.intents"].ready == 0  # file connue, vue lue sans ligne en attente : zéro mesuré


def test_unrecognized_kill_switch_level_is_unknown() -> None:
    kill = r.KillSwitchRow("pause; drop table", NOW, NOW)
    view = assembler(FakeRepository(kill=kill)).integrity().kill_switch
    assert view.availability is Availability.UNKNOWN
    assert view.level is None


# --- comptes --------------------------------------------------------------------------------------------------------


def _snapshot(ref: str, *, age: timedelta = timedelta(seconds=30), **changes: Any) -> r.SnapshotRow:
    row = r.SnapshotRow(
        account_ref=ref,
        captured_at=NOW - age,
        data_origin="SIMULATED",
        balance=Decimal("100.00"),
        equity=Decimal("101.25"),
        margin=Decimal("3.10"),
        free_margin=Decimal("98.15"),
        currency="USD",
        margin_mode="RETAIL_HEDGING",
        terminal_connected=True,
        trade_allowed=True,
        open_positions=1,
        server_time=NOW - age,
    )
    return replace(row, **changes)


def test_account_without_snapshot_shows_no_amount() -> None:
    declared = DeclaredAccounts(Availability.AVAILABLE, ())
    response = assembler(FakeRepository(snapshots=[_snapshot("xm-demo-a")]), lambda: declared).accounts()
    assert [a.account_ref for a in response.accounts] == ["xm-demo-a"]
    account = response.accounts[0]
    assert account.snapshot.availability is Availability.AVAILABLE
    assert account.snapshot.balance == "100.00"
    assert account.snapshot.source.data_origin is not None
    assert account.snapshot.source.data_origin.value == "SIMULATED"
    assert account.server_clock.availability is Availability.NOT_DEPLOYED
    assert account.server_clock.offset_seconds is None


def test_failed_snapshot_read_is_unavailable_and_carries_no_amount() -> None:
    response = assembler(FakeRepository(snapshots=UNAVAILABLE)).accounts()
    assert response.accounts == ()  # aucun compte déduit d'une lecture en échec


def test_stale_snapshot_and_missing_amount() -> None:
    old = _snapshot("xm-demo-a", age=timedelta(hours=2))
    unreadable = _snapshot("xm-demo-b", balance=None)  # la vue rend NULL pour tout montant inattendu
    by_ref = {a.account_ref: a for a in assembler(FakeRepository(snapshots=[old, unreadable])).accounts().accounts}
    assert by_ref["xm-demo-a"].snapshot.availability is Availability.STALE
    assert by_ref["xm-demo-a"].snapshot.balance == "100.00"  # valeur montrée, mais marquée périmée
    assert by_ref["xm-demo-b"].snapshot.availability is Availability.UNKNOWN
    assert by_ref["xm-demo-b"].snapshot.balance is None


@pytest.mark.parametrize(("value", "shown"), [("0", "0"), ("0E-8", "0.00000000"), ("1E+2", "100"), ("-1.50", "-1.50")])
def test_amounts_are_positional(value: str, shown: str) -> None:
    (account,) = (
        assembler(FakeRepository(snapshots=[_snapshot("xm-demo-a", margin=Decimal(value))])).accounts().accounts
    )
    assert account.snapshot.margin == shown
    assert account.snapshot.availability is Availability.AVAILABLE  # une marge nulle est une valeur, pas une absence


def test_snapshot_row_has_no_field_for_login_server_or_leverage() -> None:
    """La réduction se fait en base : l'API ne peut même plus recevoir ces champs."""
    assert tuple(f.name for f in fields(r.SnapshotRow)) == roles.UI_SNAPSHOT_COLUMNS
    assert {"login", "server", "leverage", "positions", "payload"}.isdisjoint(roles.UI_SNAPSHOT_COLUMNS)


def test_declared_accounts_keep_only_ref_approach_and_type(tmp_path: Path) -> None:
    path = tmp_path / "accounts.yaml"
    path.write_text(
        "accounts:\n"
        "  - account_ref: xm-demo-a\n    mode: DEMO\n    approach: DETERMINISTIC\n    login: 87654321\n"
        "    server: 'Broker-Demo 7'\n    terminal_path: 'C:\\\\x\\\\terminal64.exe'\n"
        "    account_type: ULTRA_LOW_STANDARD\n    secret_ref: xm-demo-a.password\n"
        "  - account_ref: xm-demo-r\n    mode: REAL\n    approach: HYBRID\n    account_type: STANDARD\n",
        encoding="utf-8",
    )
    declared = load_declared_accounts(path)
    assert declared.availability is Availability.AVAILABLE
    assert [a.account_ref for a in declared.accounts] == ["xm-demo-a"]  # l'entrée non démo est ignorée
    dumped = declared.accounts[0].model_dump_json()
    assert set(declared.accounts[0].model_dump()) == {"account_ref", "approach", "account_type", "account_type_status"}
    for forbidden in ("87654321", "Broker-Demo", "terminal64", "password"):
        assert forbidden not in dumped


def test_declared_accounts_absent_or_invalid(tmp_path: Path) -> None:
    assert load_declared_accounts(tmp_path / "absent.yaml").availability is Availability.NOT_DEPLOYED
    bad = tmp_path / "bad.yaml"
    bad.write_text("accounts:\n  - account_ref: NOT-VALID\n    mode: DEMO\n", encoding="utf-8")
    assert load_declared_accounts(bad).availability is Availability.UNAVAILABLE


class _LeakyDriverError(Exception):
    """Erreur de pilote dont le texte cite l'URL de connexion complète, secret compris."""

    sqlstate = "08001"


def test_a_driver_error_quoting_the_secret_leaves_only_its_class_and_sqlstate() -> None:
    """Non-divulgation indépendante de la longueur du secret : l'erreur de lecture ne garde aucun texte du pilote."""
    secret = "x"  # même un secret d'un caractère, que le filtre des journaux ne saurait pas masquer
    url = f"postgresql+psycopg://tia_ui:{secret}@127.0.0.1:5434/traderia_dev"

    class FailingEngine:
        def connect(self) -> Any:
            raise OperationalError(f"connection to {url} failed", None, _LeakyDriverError(url))

    repository = r.PgReadRepository(cast("Engine", FailingEngine()))
    with pytest.raises(r.ReadUnavailableError) as failed:
        repository.services()
    error = failed.value
    assert (error.kind, error.sqlstate) == ("OperationalError", "08001")
    for text in (str(error), repr(error), str(error.args)):
        assert url not in text
        assert "tia_ui:" not in text
        assert "traderia_dev" not in text
    assert error.__cause__ is None  # ``from None`` : la chaîne d'exceptions ne transporte pas l'erreur d'origine
    assert error.__suppress_context__
