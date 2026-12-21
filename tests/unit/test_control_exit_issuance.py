"""Signataire des sorties protectrices (``control/exit_issuance.py``). Sans décision de risque, l'émetteur est seul à
borner ce qu'une sortie peut faire. Il ne signe que les couples d'une table fermée, toujours sur la position ou
l'ordre **relu**, jamais un déplacement de stop. Tout le reste est refusé avant la signature, sous un code fermé.

La commande s'écrit en base avant tout envoi, puis se note au carnet des sorties, puis s'audite par identifiants
seulement. Un échec du carnet ou de l'audit n'empêche jamais une sortie de partir. La base est remplacée par un
magasin en mémoire ; la partie PostgreSQL est dans ``tests/integration/test_pg_exit_issuance.py``."""

from __future__ import annotations

import dataclasses
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, NoReturn, cast

import pytest
from sqlalchemy import Engine
from structlog.testing import capture_logs

from tests.factories import NOW, symbol_spec
from tests.unit.test_control_commands import BINDING, RING, SETTINGS
from traderia.control import exit_issuance
from traderia.control.exit_book import ExitBookError, ExitStoreError
from traderia.control.exit_issuance import (
    ADMITTED_ACTIONS,
    ExitIssuer,
    ExitRefusal,
    ExitRefusedError,
    ExitRequest,
    assemble_exit_command,
)
from traderia.control.exits import IssuedExit
from traderia.control.keys import HmacKeyRing
from traderia.core.contracts import ManagementCommand, SymbolSpec, TradingMode
from traderia.core.contracts.base import ContractModel
from traderia.core.contracts.enums import ManagementAction, ManagementReason, Side
from traderia.core.ids import order_comment
from traderia.core.ports import (
    BrokerOrder,
    BrokerOrderType,
    BrokerPosition,
    FillingPolicy,
    FixedClock,
    OrderState,
    TimePolicy,
)
from traderia.core.signing import SignatureError
from traderia.storage.audit import AuditLog, verify_audit

R = ManagementReason
A = ManagementAction
D = Decimal
AT = NOW + timedelta(seconds=1)
POSITION, ORDER = 501, 601
TABLE = {
    R.MISSING_STOP: frozenset({A.CLOSE}),
    R.HOLDING_RULE: frozenset({A.CLOSE}),
    R.PENDING_EXPIRY: frozenset({A.CANCEL_PENDING}),
    R.RISK_ENGINE: frozenset({A.CLOSE, A.PARTIAL_CLOSE}),
}
ADMITTED = [(reason, action) for reason, actions in TABLE.items() for action in sorted(actions)]
REFUSED = [(reason, action) for reason in R for action in A if (reason, action) not in ADMITTED]
REFUSAL_CODES = {refusal.value for refusal in ExitRefusal}


def held(*, volume: str = "0.05", stop: str | None = "1990.00", symbol: str = "XAUUSD") -> BrokerPosition:
    return BrokerPosition(
        ticket=POSITION,
        identifier=POSITION,
        symbol=symbol,
        side=Side.BUY,
        volume=D(volume),
        open_price=D("2000.00"),
        current_price=D("2001.00"),
        stop_loss=None if stop is None else D(stop),
        take_profit=None,
        open_time_msc=0,
        magic=BINDING.magic,
        comment="",
        profit=D(0),
        swap=D(0),
        reason_raw=0,
    )


def resting(*, symbol: str = "XAUUSD") -> BrokerOrder:
    return BrokerOrder(
        ticket=ORDER,
        symbol=symbol,
        order_type=BrokerOrderType.BUY_LIMIT,
        state=OrderState.PLACED,
        volume_initial=D("0.02"),
        volume_current=D("0.02"),
        price_open=D("1995.00"),
        stop_loss=D("1985.00"),
        take_profit=None,
        setup_time_msc=0,
        done_time_msc=None,
        time_policy=TimePolicy.GTC,
        expiration=None,
        filling=FillingPolicy.IOC,
        magic=BINDING.magic,
        comment="",
        position_ticket=None,
        reason_raw=3,
    )


def spec(**over: Any) -> SymbolSpec:
    return symbol_spec(**{"volume_min": D("0.01"), "volume_step": D("0.01"), **over})


def request(reason: ManagementReason, action: ManagementAction, **over: Any) -> ExitRequest:
    """Requête bien formée pour le couple : ticket de position, ou d'ordre pour une annulation, et un volume pour une
    réduction."""
    base: dict[str, Any] = {"account_ref": BINDING.account_ref, "reason": reason, "action": action}
    if action is A.CANCEL_PENDING:
        base["order_ticket"] = ORDER
    else:
        base["position_ticket"] = POSITION
    if action is A.PARTIAL_CLOSE:
        base["close_volume_lots"] = D("0.02")
    return ExitRequest(**{**base, **over})


def assemble(
    the_request: ExitRequest,
    *,
    positions: tuple[BrokerPosition, ...] | None = None,
    orders: tuple[BrokerOrder, ...] | None = None,
    the_spec: SymbolSpec | None = None,
    keyring: HmacKeyRing = RING,
    binding: Any = BINDING,
) -> ManagementCommand:
    return assemble_exit_command(
        the_request,
        positions=(held(),) if positions is None else positions,
        orders=(resting(),) if orders is None else orders,
        spec=spec() if the_spec is None else the_spec,
        binding=binding,
        keyring=keyring,
        now=AT,
        settings=SETTINGS,
    )


def refusal(the_request: ExitRequest, **readings: Any) -> ExitRefusal:
    with pytest.raises(ExitRefusedError) as refused:
        assemble(the_request, **readings)
    return refused.value.code


class CountingRing(HmacKeyRing):
    """Trousseau réel qui compte ses signatures : un refus doit tomber avant toute signature."""

    def __init__(self) -> None:
        super().__init__(RING.active_key_id, {RING.active_key_id: secrets.token_bytes(32)})
        self.signed = 0

    def sign[M: ContractModel](self, model: M) -> M:
        self.signed += 1
        return super().sign(model)


# --- table fermée ----------------------------------------------------------------------------------------------------


def test_the_admitted_table_is_closed_and_never_moves_a_stop() -> None:
    assert dict(ADMITTED_ACTIONS) == TABLE
    assert all(A.MOVE_STOP not in actions for actions in ADMITTED_ACTIONS.values())
    assert R.INTENT not in ADMITTED_ACTIONS
    assert R.KILL_SWITCH not in ADMITTED_ACTIONS


def test_a_request_carries_no_stop_and_nothing_read_from_the_book() -> None:
    """Côté, volume et stop viennent toujours de la relecture : la requête n'en porte aucun, ni de nouveau stop."""
    fields = {field.name for field in dataclasses.fields(ExitRequest)}
    assert fields == {"account_ref", "reason", "action", "position_ticket", "order_ticket", "close_volume_lots"}


@pytest.mark.parametrize(("reason", "action"), ADMITTED)
def test_each_admitted_pair_is_signed(reason: ManagementReason, action: ManagementAction) -> None:
    command = assemble(request(reason, action))
    RING.verify(command)
    assert (command.reason, command.action) == (reason, action)
    assert command.key_id == RING.active_key_id
    assert command.comment == order_comment(command.command_id)
    assert command.created_at == AT
    assert command.expires_at == AT + timedelta(seconds=SETTINGS.command_ttl_seconds)
    assert (command.account_ref, command.mode, command.magic) == (BINDING.account_ref, BINDING.mode, BINDING.magic)
    assert (command.expected_login, command.expected_server) == (BINDING.expected_login, BINDING.expected_server)
    assert command.max_deviation_points == SETTINGS.max_deviation_points
    assert command.new_stop_loss is None
    no_decision = (command.management_intent_id, command.risk_decision_id, command.compliance_decision_id)
    assert no_decision == (None, None, None)
    assert command.kill_switch_command_id is None


@pytest.mark.parametrize(("reason", "action"), REFUSED)
def test_every_other_pair_is_refused_before_signing(reason: ManagementReason, action: ManagementAction) -> None:
    ring = CountingRing()
    with pytest.raises(ExitRefusedError) as refused:
        assemble(request(reason, action), keyring=ring)
    expected = (
        ExitRefusal.REASON_NOT_ADMITTED if reason in (R.INTENT, R.KILL_SWITCH) else ExitRefusal.ACTION_NOT_ADMITTED
    )
    assert refused.value.code is expected
    assert ring.signed == 0


def test_an_admitted_pair_signs_once() -> None:
    ring = CountingRing()
    assemble(request(R.HOLDING_RULE, A.CLOSE), keyring=ring)
    assert ring.signed == 1


# --- construit sur la relecture --------------------------------------------------------------------------------------


def test_a_close_takes_side_volume_and_stop_from_the_reread_position() -> None:
    command = assemble(request(R.HOLDING_RULE, A.CLOSE), positions=(held(volume="0.07", stop="1980.50"),))
    assert (command.position_ticket, command.order_ticket, command.symbol) == (POSITION, None, "XAUUSD")
    assert (command.position_side, command.position_volume_lots) == (Side.BUY, D("0.07"))
    assert command.current_stop_loss == D("1980.50")
    assert command.close_volume_lots is None


def test_a_position_without_stop_is_closed_as_read() -> None:
    command = assemble(request(R.MISSING_STOP, A.CLOSE), positions=(held(stop=None),))
    assert command.current_stop_loss is None
    assert command.position_volume_lots == D("0.05")


def test_a_cancel_targets_the_reread_order_and_describes_no_position() -> None:
    command = assemble(request(R.PENDING_EXPIRY, A.CANCEL_PENDING), orders=(resting(symbol="EURUSD"),))
    assert (command.order_ticket, command.position_ticket, command.symbol) == (ORDER, None, "EURUSD")
    described = (command.position_side, command.position_volume_lots, command.current_stop_loss)
    assert described == (None, None, None)


@pytest.mark.parametrize("action", [A.CLOSE, A.PARTIAL_CLOSE])
def test_a_position_gone_from_the_reread_is_refused(action: ManagementAction) -> None:
    assert refusal(request(R.RISK_ENGINE, action), positions=()) is ExitRefusal.TARGET_GONE


def test_an_order_gone_from_the_reread_is_refused() -> None:
    assert refusal(request(R.PENDING_EXPIRY, A.CANCEL_PENDING), orders=()) is ExitRefusal.TARGET_GONE


@pytest.mark.parametrize(
    ("reason", "action", "over"),
    [
        (R.HOLDING_RULE, A.CLOSE, {"position_ticket": None}),
        (R.HOLDING_RULE, A.CLOSE, {"order_ticket": ORDER}),
        (R.HOLDING_RULE, A.CLOSE, {"close_volume_lots": D("0.01")}),
        (R.PENDING_EXPIRY, A.CANCEL_PENDING, {"order_ticket": None}),
        (R.PENDING_EXPIRY, A.CANCEL_PENDING, {"position_ticket": POSITION}),
        (R.RISK_ENGINE, A.PARTIAL_CLOSE, {"close_volume_lots": None}),
        (R.RISK_ENGINE, A.PARTIAL_CLOSE, {"close_volume_lots": D("0")}),
        (R.RISK_ENGINE, A.PARTIAL_CLOSE, {"close_volume_lots": D("-0.01")}),
    ],
)
def test_parameters_that_do_not_fit_the_action_are_refused(
    reason: ManagementReason, action: ManagementAction, over: dict[str, Any]
) -> None:
    assert refusal(request(reason, action, **over)) is ExitRefusal.PARAMETERS_INVALID


# --- compte et mode --------------------------------------------------------------------------------------------------


def test_another_account_than_the_bound_one_is_refused() -> None:
    the_request = request(R.HOLDING_RULE, A.CLOSE, account_ref="xm-demo-b")
    assert refusal(the_request) is ExitRefusal.ACCOUNT_NOT_BOUND


def test_a_real_binding_is_refused_before_signing() -> None:
    ring = CountingRing()
    real = dataclasses.replace(BINDING, mode=TradingMode.REAL)
    with pytest.raises(ExitRefusedError) as refused:
        assemble(request(R.HOLDING_RULE, A.CLOSE), binding=real, keyring=ring)
    assert refused.value.code is ExitRefusal.MODE_NOT_ALLOWED
    assert ring.signed == 0


# --- réduction partielle ---------------------------------------------------------------------------------------------


def partial(volume: str) -> ExitRequest:
    return request(R.RISK_ENGINE, A.PARTIAL_CLOSE, close_volume_lots=D(volume))


def test_a_reduction_is_rounded_down_to_the_step_of_the_symbol_read() -> None:
    command = assemble(partial("0.037"), positions=(held(volume="0.05"),))
    assert command.close_volume_lots == D("0.03")
    assert command.position_volume_lots == D("0.05")


def test_a_reduction_uses_the_step_read_never_a_constant() -> None:
    the_spec = spec(volume_min=D("0.1"), volume_step=D("0.1"))
    command = assemble(partial("0.25"), positions=(held(volume="0.5"),), the_spec=the_spec)
    assert command.close_volume_lots == D("0.2")


def test_a_reduction_is_capped_at_the_reread_volume_and_then_refused_if_it_takes_everything() -> None:
    assert refusal(partial("0.08"), positions=(held(volume="0.05"),)) is ExitRefusal.VOLUME_NOT_BELOW_HELD
    assert refusal(partial("0.05"), positions=(held(volume="0.05"),)) is ExitRefusal.VOLUME_NOT_BELOW_HELD


def test_a_reduction_below_the_minimum_after_rounding_is_refused() -> None:
    the_spec = spec(volume_min=D("0.02"), volume_step=D("0.01"))
    assert refusal(partial("0.019"), the_spec=the_spec) is ExitRefusal.VOLUME_BELOW_MINIMUM


def test_a_reduction_that_leaves_less_than_the_minimum_is_refused() -> None:
    """A1 : minimum 0,02, pas 0,01, position 0,03, réduction de 0,02. Les deux bornes passent, mais il resterait
    0,01, sous le minimum : le courtier refuserait, et la sortie resterait due pour rien."""
    the_spec = spec(volume_min=D("0.02"), volume_step=D("0.01"))
    the_refusal = refusal(partial("0.02"), positions=(held(volume="0.03"),), the_spec=the_spec)
    assert the_refusal is ExitRefusal.REMAINDER_BELOW_MINIMUM


def test_a_reduction_that_leaves_exactly_the_minimum_passes() -> None:
    the_spec = spec(volume_min=D("0.02"), volume_step=D("0.01"))
    command = assemble(partial("0.02"), positions=(held(volume="0.04"),), the_spec=the_spec)
    assert command.close_volume_lots == D("0.02")


@pytest.mark.parametrize("volume", ["0.01", "0.02", "0.03", "0.04", "0.049", "0.05", "0.06", "1"])
def test_a_signed_reduction_never_reaches_the_reread_volume(volume: str) -> None:
    try:
        command = assemble(partial(volume), positions=(held(volume="0.05"),))
    except ExitRefusedError:
        return
    assert command.close_volume_lots is not None
    assert command.position_volume_lots == D("0.05")
    assert command.close_volume_lots < D("0.05")


MISSING_SPECS = {"absent": None, "other_symbol": {"symbol": "EURUSD"}, "other_account": {"account_ref": "xm-demo-b"}}


@pytest.mark.parametrize("case", sorted(MISSING_SPECS))
def test_a_reduction_without_the_symbol_read_is_refused(case: str) -> None:
    """Sans la fiche de ce symbole sur ce compte, aucun pas ni minimum : la réduction est refusée, la sortie reste
    due. Le décideur peut redemander une fermeture complète."""
    over = MISSING_SPECS[case]
    with pytest.raises(ExitRefusedError) as refused:
        assemble_exit_command(
            partial("0.02"),
            positions=(held(),),
            orders=(),
            spec=None if over is None else spec(**over),
            binding=BINDING,
            keyring=RING,
            now=AT,
            settings=SETTINGS,
        )
    assert refused.value.code is ExitRefusal.SPEC_MISSING


def test_a_full_close_needs_no_symbol_read() -> None:
    command = assemble_exit_command(
        request(R.HOLDING_RULE, A.CLOSE),
        positions=(held(),),
        orders=(),
        spec=None,
        binding=BINDING,
        keyring=RING,
        now=AT,
        settings=SETTINGS,
    )
    assert command.position_volume_lots == D("0.05")


# --- émetteur : écriture, audit ---------------------------------------------------------------------------------------


class MemoryStore:
    def __init__(self, steps: list[str], *, fails: bool = False) -> None:
        self._steps = steps
        self._fails = fails
        self.stored: list[Any] = []

    def put(self, item: Any, *, connection: Any) -> None:
        if self._fails:
            raise RuntimeError("base indisponible")
        self._steps.append(f"put:{type(item).__name__}")
        self.stored.append(item)


class MemoryEngine:
    def __init__(self, steps: list[str]) -> None:
        self._steps = steps

    @contextmanager
    def begin(self) -> Iterator[object]:
        yield object()
        self._steps.append("commit")


class NotedAudit:
    def __init__(self, steps: list[str], log: AuditLog) -> None:
        self._steps = steps
        self._log = log

    def record(self, category: Any, action: str, **kwargs: Any) -> Any:
        self._steps.append(f"audit:{action}")
        return self._log.record(category, action, **kwargs)


class BrokenAudit:
    def record(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise OSError("journal d'audit indisponible")


class NotedBook:
    """Carnet des sorties réduit à ``issued`` : note l'appel, ou lève ``error``."""

    def __init__(self, steps: list[str], *, error: Exception | None = None) -> None:
        self._steps = steps
        self._error = error
        self.calls: list[tuple[str, int, IssuedExit, Any]] = []

    def issued(self, account_ref: str, position_ticket: int, command: IssuedExit, *, now: Any) -> object:
        if self._error is not None:
            raise self._error
        self._steps.append("book:issued")
        self.calls.append((account_ref, position_ticket, command, now))
        return object()


class FailingRing(HmacKeyRing):
    def __init__(self) -> None:
        super().__init__(RING.active_key_id, {RING.active_key_id: secrets.token_bytes(32)})

    def sign[M: ContractModel](self, model: M) -> NoReturn:
        raise SignatureError("signature impossible")


def issuer(
    monkeypatch: pytest.MonkeyPatch,
    steps: list[str],
    audit: Any,
    *,
    fails: bool = False,
    book: NotedBook | None = None,
    keyring: HmacKeyRing = RING,
) -> ExitIssuer:
    store = MemoryStore(steps, fails=fails)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: store)
    return ExitIssuer(
        cast(Engine, MemoryEngine(steps)),
        audit=audit,
        book=NotedBook(steps) if book is None else book,
        keyring=keyring,
        binding=BINDING,
        settings=SETTINGS,
    )


def issue(the_issuer: ExitIssuer, the_request: ExitRequest, **readings: Any) -> ManagementCommand:
    return the_issuer.issue(
        the_request,
        positions=readings.get("positions", (held(),)),
        orders=readings.get("orders", (resting(),)),
        spec=readings.get("spec", spec()),
        now=AT,
    )


def test_a_command_is_written_then_booked_then_audited(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    steps: list[str] = []
    log = AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")
    book = NotedBook(steps)
    command = issue(issuer(monkeypatch, steps, NotedAudit(steps, log), book=book), request(R.HOLDING_RULE, A.CLOSE))
    assert steps == ["put:ManagementCommand", "commit", "book:issued", "audit:management_command.issued"]
    noted = IssuedExit(command_id=command.command_id, expires_at=command.expires_at)
    assert book.calls == [(BINDING.account_ref, POSITION, noted, AT)]
    [event] = log.events()
    assert (event.category, event.action, event.subject_id) == (
        "ORDER",
        "management_command.issued",
        str(command.command_id),
    )
    assert event.payload == {
        "command_id": str(command.command_id),
        "account_ref": command.account_ref,
        "mode": command.mode.value,
        "reason": "HOLDING_RULE",
        "action": "CLOSE",
        "position_ticket": POSITION,
        "key_id": command.key_id,
    }
    assert verify_audit(tmp_path / "audit.jsonl").events == 1


def test_a_cancel_is_audited_with_its_order_ticket_and_not_booked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Le carnet suit des positions ; un ordre en attente annulé n'en est pas une."""
    steps: list[str] = []
    log = AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")
    command = issue(issuer(monkeypatch, steps, NotedAudit(steps, log)), request(R.PENDING_EXPIRY, A.CANCEL_PENDING))
    assert steps == ["put:ManagementCommand", "commit", "audit:management_command.issued"]
    [event] = log.events()
    assert set(event.payload) == {"command_id", "account_ref", "mode", "reason", "action", "order_ticket", "key_id"}
    assert event.payload["order_ticket"] == ORDER
    assert command.signature not in event.payload.values()  # ni signature, ni volume, ni prix, ni texte libre


def test_a_refusal_is_audited_under_a_closed_code_and_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    steps: list[str] = []
    log = AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")
    the_issuer = issuer(monkeypatch, steps, NotedAudit(steps, log))
    with pytest.raises(ExitRefusedError):
        issue(the_issuer, request(R.HOLDING_RULE, A.CLOSE), positions=())
    assert steps == ["audit:management_command.refused"]
    [event] = log.events()
    assert (event.category, event.action) == ("ORDER", "management_command.refused")
    assert event.payload == {
        "code": ExitRefusal.TARGET_GONE.value,
        "account_ref": BINDING.account_ref,
        "mode": BINDING.mode.value,
        "reason": "HOLDING_RULE",
        "action": "CLOSE",
        "position_ticket": POSITION,
    }
    assert event.payload["code"] in REFUSAL_CODES


def test_an_issue_audit_failure_is_reported_and_the_exit_still_leaves(monkeypatch: pytest.MonkeyPatch) -> None:
    steps: list[str] = []
    with capture_logs() as logs:
        command = issue(issuer(monkeypatch, steps, BrokenAudit()), request(R.MISSING_STOP, A.CLOSE))
    assert "commit" in steps
    assert command.reason is R.MISSING_STOP
    assert [log["event"] for log in logs] == ["management_command_issued", "management_command_issue_audit_failed"]
    failed = logs[1]
    assert failed["log_level"] == "error"
    assert set(failed) == {"event", "log_level", "command_id", "account_ref", "error_type"}
    assert failed["error_type"] == "OSError"
    assert all("indisponible" not in str(value) for value in failed.values())


def test_a_refusal_audit_failure_is_reported_and_the_refusal_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    steps: list[str] = []
    with capture_logs() as logs, pytest.raises(ExitRefusedError):
        issue(issuer(monkeypatch, steps, BrokenAudit()), request(R.INTENT, A.CLOSE))
    assert steps == []
    assert [log["event"] for log in logs] == ["management_command_refused", "management_command_refusal_audit_failed"]
    assert logs[1]["log_level"] == "error"
    assert all("indisponible" not in str(value) for value in logs[1].values())


@pytest.mark.parametrize("error", [ExitStoreError("journal des sorties indisponible"), ExitBookError("sortie fermée")])
def test_a_book_failure_is_reported_and_the_exit_still_leaves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, error: Exception
) -> None:
    """Règle d'``ExitRecovery`` : une écriture en échec ne retient pas la sortie. La commande est en base, donc la
    passerelle peut l'envoyer ; le carnet la reprendra à la réconciliation."""
    steps: list[str] = []
    log = AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")
    book = NotedBook(steps, error=error)
    with capture_logs() as logs:
        command = issue(issuer(monkeypatch, steps, NotedAudit(steps, log), book=book), request(R.HOLDING_RULE, A.CLOSE))
    assert steps == ["put:ManagementCommand", "commit", "audit:management_command.issued"]
    failed = [entry for entry in logs if entry["event"] == "management_command_book_failed"]
    assert len(failed) == 1
    assert failed[0]["log_level"] == "critical"
    assert set(failed[0]) == {"event", "log_level", "command_id", "account_ref", "position_ticket", "error_type"}
    assert failed[0]["command_id"] == str(command.command_id)
    assert failed[0]["error_type"] == type(error).__name__


def test_a_signing_failure_writes_nothing_and_is_critical(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Signataire indisponible : aucune commande, journal critique ; la sortie reste due chez l'appelant."""
    steps: list[str] = []
    log = AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")
    the_issuer = issuer(monkeypatch, steps, NotedAudit(steps, log), keyring=FailingRing())
    with capture_logs() as logs, pytest.raises(SignatureError):
        issue(the_issuer, request(R.MISSING_STOP, A.CLOSE))
    assert steps == []
    assert [entry["event"] for entry in logs] == ["management_command_signing_failed"]
    assert logs[0]["log_level"] == "critical"
    assert all("impossible" not in str(value) for value in logs[0].values())


def test_a_store_failure_leaves_nothing_issued(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    steps: list[str] = []
    log = AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")
    with pytest.raises(RuntimeError):
        issue(issuer(monkeypatch, steps, NotedAudit(steps, log), fails=True), request(R.HOLDING_RULE, A.CLOSE))
    assert "commit" not in steps
    assert "book:issued" not in steps
    assert [e.action for e in log.events()] == []  # aucune commande écrite, donc rien à envoyer ni à auditer


def test_each_attempt_gets_a_new_command_id(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    steps: list[str] = []
    log = AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")
    the_issuer = issuer(monkeypatch, steps, NotedAudit(steps, log))
    first = issue(the_issuer, request(R.HOLDING_RULE, A.CLOSE))
    second = issue(the_issuer, request(R.HOLDING_RULE, A.CLOSE))
    assert first.command_id != second.command_id
    assert first.comment != second.comment
