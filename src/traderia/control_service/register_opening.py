"""Ouvrir le registre virtuel d'un compte simulé neuf, une seule fois, au démarrage du service.

Sans ouverture, toute mise à jour et tout jugement s'arrêtent sur ``REGISTER_NOT_OPENED``. **Simulation seulement** :
rien n'est décidé pour un compte XM.

- **Capital** : celui du mandat signé, jamais le solde du courtier ni un réglage.
- **Déjà ouvert** : rien n'est écrit, et le courtier n'est pas lu. C'est vrai aussi d'un mandat expiré : un service
  relancé après l'échéance doit démarrer, car lui seul fermera les positions encore ouvertes. Un autre capital refuse.
- **Une session, un compte, un mandat** : le budget de perte est tenu par compte et par mandat. Un second mandat sur le
  même compte rendrait un budget neuf ; il refuse, que son propre registre soit ouvert ou non.
- **Compte neuf** : une position, un ordre, une transaction ou une commande d'entrée signée refuse. Un registre perdu ne
  se rouvre donc jamais à neuf.
- La première écriture et le premier état partent ensemble. Le calcul est celui de chaque mise à jour (``ledger_step``).

**Limite.** Deux ouvertures au même instant, sous deux mandats différents, ne s'excluent pas en base : le verrou du
registre porte sur le compte et le mandat. « Une session, un compte » couvre ce cas ; rien ici ne le vérifie.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from typing import Final

from traderia.control.readings import snapshot_refusal
from traderia.control.risk.assemble import RiskAssemblyLimits
from traderia.control_service.gathering import need, read
from traderia.control_service.ledger import LedgerFacts, Seen, current_window, ledger_step
from traderia.control_service.outcomes import JudgementStoppedError, NotJudgedCode, ReadPiece
from traderia.control_service.ports import (
    BrokerFactsPort,
    OpeningRegisterPort,
    RegisterConflictError,
    RegisterFacts,
    RegisterFactsPort,
    RegisterReading,
)
from traderia.core.contracts import AccountSnapshot, LedgerEntryKind, Mandate
from traderia.core.ports import Clock
from traderia.core.provenance import EnvironmentKind, environment_refusal
from traderia.cycles.deals import AccountKey, opening_entry
from traderia.cycles.schedule import CycleCalendar
from traderia.observability.logging import get_logger

_log = get_logger(__name__)
ATTEMPTS: Final = 2  # la seconde après une relecture du registre


class Opening(StrEnum):
    OPENED = "OPENED"
    ALREADY_OPEN = "ALREADY_OPEN"


class OpeningRefusal(StrEnum):
    """Que faire pour chacun : ``docs/runbook/boucle-simulee.md``."""

    MANDATE_MISSING = "MANDATE_MISSING"
    MANDATE_EXPIRED = "MANDATE_EXPIRED"
    OTHER_MANDATE = "OTHER_MANDATE"
    CAPITAL_DIFFERS = "CAPITAL_DIFFERS"
    REGISTER_DAMAGED = "REGISTER_DAMAGED"
    ACCOUNT_NOT_NEW = "ACCOUNT_NOT_NEW"
    READ_FAILED = "READ_FAILED"  # une lecture manque, ou celle du compte n'est pas utilisable
    CYCLE_REFUSED = "CYCLE_REFUSED"  # le premier cycle du mandat ne peut pas courir maintenant
    CONFLICT = "CONFLICT"
    WRITE_FAILED = "WRITE_FAILED"  # écrit ou non : la prochaine ouverture le saura


class OpeningEnvironmentError(ValueError):
    """Un registre ne s'ouvre ainsi que sur une base ``SIMULATION``."""


class RegisterOpeningRefusedError(Exception):
    """Aucun registre utilisable : le service ne démarre pas."""

    def __init__(self, code: OpeningRefusal, cause: NotJudgedCode | None = None) -> None:
        super().__init__(code.value)
        self.code, self.cause = code, cause


R = OpeningRefusal
Refused = RegisterOpeningRefusedError


class RegisterOpening:
    def __init__(
        self,
        *,
        environment: EnvironmentKind,
        registers: OpeningRegisterPort,
        broker: BrokerFactsPort,
        control: RegisterFactsPort,
        clock: Clock,
        calendar: CycleCalendar,
        limits: RiskAssemblyLimits,
    ) -> None:
        if environment is not EnvironmentKind.SIMULATION:
            raise OpeningEnvironmentError("ouverture d'un registre : base SIMULATION seulement")
        self._environment = environment
        self._registers = registers
        self._broker = broker
        self._control = control
        self._clock = clock
        self._calendar = calendar
        self._limits = limits

    def open(self, account_ref: str) -> Opening:
        try:
            outcome = self._open(account_ref)
        except RegisterOpeningRefusedError as refusal:
            cause = None if refusal.cause is None else refusal.cause.value
            _log.error("register_opening.refused", account_ref=account_ref, code=refusal.code.value, cause=cause)
            raise
        _log.info("register_opening.done", account_ref=account_ref, outcome=outcome.value)
        return outcome

    def _open(self, ref: str) -> Opening:
        for _ in range(ATTEMPTS):
            facts = self._read(ReadPiece.CONTROL, lambda: self._control.register_facts(ref, frozenset()))
            mandate = facts.mandate
            if mandate is None or ref not in mandate.account_refs:
                raise Refused(R.MANDATE_MISSING)
            if self._already_open(ref, mandate):
                return Opening.ALREADY_OPEN
            if facts.mandate_expired:
                raise Refused(R.MANDATE_EXPIRED)
            try:
                self._write_first(ref, mandate, facts)
            except RegisterConflictError:
                _log.info("register_opening.conflict", account_ref=ref)
                continue
            return Opening.OPENED
        raise Refused(R.CONFLICT)

    def _already_open(self, ref: str, mandate: Mandate) -> bool:
        known = self._read(ReadPiece.REGISTER, lambda: self._registers.mandates(ref))
        if known - {mandate.mandate_id}:
            raise Refused(R.OTHER_MANDATE)
        register = self._read(ReadPiece.REGISTER, lambda: self._registers.register(ref, mandate.mandate_id))
        if not register.entries:
            if register.last_state is not None:
                raise Refused(R.REGISTER_DAMAGED)
            return False
        first = register.entries[0]
        if first.kind is not LedgerEntryKind.OPENING_CAPITAL:
            raise Refused(R.REGISTER_DAMAGED)
        if first.amount != mandate.cycle.capital_reference:
            raise Refused(R.CAPITAL_DIFFERS)
        return True

    def _write_first(self, ref: str, mandate: Mandate, facts: RegisterFacts) -> None:
        account = self._new_account(ref, mandate, facts)
        now = self._clock.now()
        try:
            window = current_window(mandate, now=now, calendar=self._calendar)
            entry = opening_entry(
                mandate=mandate,
                account=AccountKey(ref, account.login, account.server, account.currency),
                window=window,
                opened_at=window.started_at,
                recorded_at=now,
            )
            step = ledger_step(
                LedgerFacts(mandate=mandate, account=account, resting=(), deals=(), owners={}, symbols={}, measures={}),
                RegisterReading(entries=(entry,), last_state=None),
                seen=Seen(),
                now=now,
                calendar=self._calendar,
                limits=self._limits,
            )
        except JudgementStoppedError as stop:
            raise Refused(R.CYCLE_REFUSED, stop.code) from stop
        try:
            self._registers.record((entry, *step.added), step.reading.state, after=None)
        except RegisterConflictError:
            raise
        except Exception as error:
            _log.error("register_opening.write_failed", account_ref=ref, error_type=type(error).__name__)
            raise Refused(R.WRITE_FAILED) from error

    def _new_account(self, ref: str, mandate: Mandate, facts: RegisterFacts) -> AccountSnapshot:
        """Une seule passe chez le courtier ; le compte n'est rendu que si rien ne montre qu'il a déjà vécu."""
        broker = self._read(ReadPiece.BROKER, lambda: self._broker.broker_facts(ref, None, frozenset()))
        try:
            resting = need(broker.resting, ReadPiece.RESTING_ORDERS).orders
            account = need(broker.account, ReadPiece.ACCOUNT)
            deals = need(broker.deals, ReadPiece.DEALS)
            owners = need(facts.command_owners, ReadPiece.COMMAND_OWNERS)
        except JudgementStoppedError as stop:
            raise Refused(R.READ_FAILED, stop.code) from stop
        unusable = environment_refusal(account.data_origin, self._environment) or snapshot_refusal(
            account,
            account_ref=ref,
            mode=mandate.mode,
            origin=account.data_origin,
            now=self._clock.now(),
            limits=self._limits,
            trading=False,
        )
        if unusable is not None:
            raise Refused(R.READ_FAILED, NotJudgedCode.RISK_INPUT_UNKNOWN)
        if account.positions or resting or deals or owners:
            raise Refused(R.ACCOUNT_NOT_NEW)
        return account

    def _read[T](self, piece: ReadPiece, reading: Callable[[], T]) -> T:
        try:
            return need(read(piece, reading), piece)
        except JudgementStoppedError as stop:
            raise Refused(R.READ_FAILED, stop.code) from stop
