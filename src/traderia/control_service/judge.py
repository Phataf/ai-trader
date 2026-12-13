"""Jugement d'une intention d'entrée, jusqu'aux deux décisions (jalon 1.7).

Une seule passe : lire, calculer le registre virtuel, l'enregistrer, puis juger. Aucune attente, aucun nouvel essai,
aucune commande émise.

- **Ordre des lectures** : le courtier (ordres en attente, puis positions, puis transactions), puis les entrées sans
  issue **au début** de cette lecture, puis le reste.
- **Fait manquant** : il garde son sens. Si une règle sait le nommer, il lui parvient absent et elle refuse. Sinon rien
  n'est jugé (``NotJudged``). Aucun des deux ne ressemble à « rien d'ouvert ».
- **Registre** : la seule chose écrite. Un jugement qui échoue ensuite n'a rien à défaire : le suivant relit le registre
  et n'ajoute que ce qui manque encore.
- **Heure du jugement** : après la dernière étape, écriture comprise. L'âge d'une lecture part de sa propre heure.

Limites : le plus haut et le verrou du budget de perte ne se relèvent qu'aux jugements. Deux jugements simultanés
peuvent voir la même place libre : l'émission devra revérifier sous un verrou par compte.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Final

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from traderia.control.compliance.assemble import ComplianceReadings, compliance_context
from traderia.control.compliance.engine import ComplianceEngine
from traderia.control.compliance.ports import BudgetAvailabilityPort
from traderia.control.readings import account_refusal
from traderia.control.risk.assemble import (
    ExposureReading,
    PendingOrder,
    RiskAssemblyLimits,
    RiskReadings,
    StrategyReading,
    risk_context,
)
from traderia.control.risk.engine import RiskEngine, RiskInputCode, RiskInputUnavailableError
from traderia.control_service.ledger import LedgerFacts, LedgerStep, ledger_step
from traderia.control_service.outcomes import (
    Judged,
    Judgement,
    JudgementLog,
    JudgementStoppedError,
    NotJudged,
    NotJudgedCode,
    ReadPiece,
)
from traderia.control_service.ports import (
    BrokerFactsPort,
    ControlFactsPort,
    HorizonPort,
    RegisterConflictError,
    RegisterPort,
    SymbolFacts,
)
from traderia.control_service.startup import ServiceAccounts, UnexpectedAccountError
from traderia.core.contracts import RateLimitPolicy, TradeIntent
from traderia.core.ports import Clock, StatusJournalPort
from traderia.core.provenance import EnvironmentKind
from traderia.cycles.schedule import CycleCalendar
from traderia.observability.logging import get_logger

_log = get_logger(__name__)
N = NotJudgedCode
_NO_SYMBOL: Final = SymbolFacts(spec=None, tick=None, margins=None)


@dataclass(frozen=True, slots=True, kw_only=True)
class JudgeSettings:
    """Donnés par la configuration : aucun n'a de valeur par défaut."""

    environment: EnvironmentKind
    limits: RiskAssemblyLimits
    policy: RateLimitPolicy
    calendar: CycleCalendar


def _need[T](value: T | None, piece: ReadPiece) -> T:
    if value is None:
        raise JudgementStoppedError(N.READ_FAILED, piece)
    return value


def _read[T](piece: ReadPiece, reading: Callable[[], T]) -> T | None:
    try:
        return reading()
    except Exception as error:  # journalisée par son seul type : une lecture en échec est un fait manquant
        _log.error("control_reading_failed", piece=piece.value, error_type=type(error).__name__)
        return None


class EntryJudge:
    """Ne connaît que les entrées. Il ne partage avec les sorties ni verrou, ni file, ni fil."""

    def __init__(
        self,
        *,
        accounts: ServiceAccounts,
        broker: BrokerFactsPort,
        control: ControlFactsPort,
        statuses: StatusJournalPort,
        horizons: HorizonPort,
        owner_keys: Mapping[str, Ed25519PublicKey],
        register: RegisterPort,
        budget: BudgetAvailabilityPort,
        clock: Clock,
        settings: JudgeSettings,
    ) -> None:
        self._accounts = accounts
        self._broker = broker
        self._control = control
        self._statuses = statuses
        self._horizons = horizons
        self._owner_keys = owner_keys
        self._register = register
        self._clock = clock
        self._settings = settings
        self._risk = RiskEngine()
        self._compliance = ComplianceEngine(budget=budget)
        self.log = JudgementLog()

    def judge(self, intent: TradeIntent) -> Judgement:
        result: Judgement
        try:
            result = self._judge(intent)
        except JudgementStoppedError as stop:
            result = NotJudged(intent.account_ref, intent.intent_id, stop.code, stop.cause)
        except Exception as error:  # journalisée par son seul type, puis comptée à part : jamais un refus de risque
            _log.error("entry_judgement_error", intent_id=str(intent.intent_id), error_type=type(error).__name__)
            result = NotJudged(intent.account_ref, intent.intent_id, N.SERVICE_ERROR)
        self.log.record(result)
        return result

    def _judge(self, intent: TradeIntent) -> Judged:
        ref, limits = intent.account_ref, self._settings.limits
        try:
            others = self._accounts.others(ref)
        except UnexpectedAccountError as error:
            raise JudgementStoppedError(N.ACCOUNT_UNEXPECTED) from error

        broker = _need(
            _read(ReadPiece.BROKER, lambda: self._broker.broker_facts(ref, intent.symbol, others)), ReadPiece.BROKER
        )
        resting = _need(broker.resting, ReadPiece.RESTING_ORDERS)
        account = _need(broker.account, ReadPiece.ACCOUNT)
        deals = _need(broker.deals, ReadPiece.DEALS)
        unsettled = _need(
            _read(ReadPiece.UNSETTLED_ENTRIES, lambda: self._control.unsettled_entries(ref, as_of=resting.started_at)),
            ReadPiece.UNSETTLED_ENTRIES,
        )
        wanted = frozenset({intent.symbol, *(p.symbol for p in account.positions), *(o.symbol for o in resting.orders)})
        control = _need(
            _read(ReadPiece.CONTROL, lambda: self._control.control_facts(intent, wanted)), ReadPiece.CONTROL
        )
        owners = _need(control.command_owners, ReadPiece.COMMAND_OWNERS)
        mandate = control.mandate
        if mandate is None:
            raise JudgementStoppedError(N.MANDATE_MISSING)
        strategy = self._strategy(intent)
        mandate_id = mandate.mandate.mandate_id
        register = _need(
            _read(ReadPiece.REGISTER, lambda: self._register.register(ref, mandate_id)), ReadPiece.REGISTER
        )

        now = self._clock.now()
        refusal = account_refusal(intent, ref, account, now, limits)
        if refusal is not None:  # avant toute écriture
            raise JudgementStoppedError(N.RISK_INPUT_UNKNOWN, RiskInputCode(f"POSITIONS_{refusal}"))
        symbols, measures = broker.symbols or {}, control.measures or {}
        step = ledger_step(
            LedgerFacts(
                mandate=mandate.mandate,
                account=account,
                resting=resting.orders,
                deals=deals,
                owners=owners,
                symbols=symbols,
                measures=measures,
                register=register,
            ),
            now=now,
            calendar=self._settings.calendar,
            limits=limits,
        )
        self._record(step)

        now = self._clock.now()
        judged = symbols.get(intent.symbol, _NO_SYMBOL)
        try:
            context = risk_context(
                intent,
                RiskReadings(
                    mandate=mandate,
                    ledger=step.reading,
                    spec=judged.spec,
                    tick=judged.tick,
                    kill_switch=control.kill_switch,
                    integrity=control.integrity,
                    strategy=strategy,
                    calendar=control.calendar,
                    exposure=ExposureReading(
                        account=account,
                        pending_orders=tuple(PendingOrder(ticket=o.ticket, comment=o.comment) for o in resting.orders),
                        listed_at=resting.started_at,
                        unsettled=unsettled,
                    ),
                    measures=measures.get(intent.symbol),
                    margin=(judged.margins or {}).get(intent.side),
                    server_clock=broker.server_clock,
                ),
                now=now,
                environment=self._settings.environment,
                limits=limits,
            )
            risk = self._risk.evaluate(intent, context)
        except RiskInputUnavailableError as error:
            raise JudgementStoppedError(N.RISK_INPUT_UNKNOWN, error.code) from error
        compliance = self._compliance.evaluate(
            intent,
            compliance_context(
                intent,
                ComplianceReadings(
                    risk_decision=risk,
                    spec=judged.spec,
                    tick=judged.tick,
                    account=account,
                    other_accounts=broker.other_accounts,
                    history=control.history,
                ),
                now=now,
                policy=self._settings.policy,
                expected_others=others,
                limits=limits,
            ),
        )
        return Judged(account_ref=ref, risk=risk, compliance=compliance)

    def _strategy(self, intent: TradeIntent) -> StrategyReading:
        """Statut et horizon illisibles restent absents : leurs règles refusent."""
        strategy_id, version = intent.source.strategy_id, intent.source.strategy_version
        return StrategyReading(
            strategy_id=strategy_id,
            version=version,
            status=_read(
                ReadPiece.STRATEGY_STATUS,
                lambda: self._statuses.verified_status(strategy_id, version, self._owner_keys),
            ),
            registered_horizon=_read(
                ReadPiece.HORIZON, lambda: self._horizons.registered_horizon(strategy_id, version)
            ),
        )

    def _record(self, step: LedgerStep) -> None:
        if not step.to_record:
            return
        try:
            self._register.record(step.added, step.reading.state)
        except RegisterConflictError as error:
            raise JudgementStoppedError(N.REGISTER_CONFLICT) from error
        except Exception as error:  # écrit ou non : le prochain jugement relira le registre
            _log.error("register_write_failed", error_type=type(error).__name__)
            raise JudgementStoppedError(N.REGISTER_WRITE_FAILED) from error
