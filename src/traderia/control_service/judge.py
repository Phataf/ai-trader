"""Jugement d'une intention d'entrée, jusqu'aux deux décisions (jalon 1.7).

Une seule passe : lire, mettre le registre virtuel à jour, puis juger. Aucune attente, aucune commande émise.

- **Ordre des lectures** : le courtier (ordres en attente, puis positions, puis transactions), puis les entrées sans
  issue **au début** de cette lecture, puis le reste.
- **Fait manquant** : il garde son sens. Si une règle sait le nommer, il lui parvient absent et elle refuse. Sinon rien
  n'est jugé (``NotJudged``). Aucun des deux ne ressemble à « rien d'ouvert ».
- **Registre** : la seule chose écrite. Un jugement qui échoue ensuite n'a rien à défaire : le suivant relit le registre
  et n'ajoute que ce qui manque encore.
- **Heure du jugement** : après la dernière étape, écriture comprise. L'âge d'une lecture part de sa propre heure.

Limite : deux jugements simultanés peuvent voir la même place libre. L'émission devra revérifier sous un verrou par
compte. Entre deux jugements, ``traderia.control_service.refresh`` relève le plus haut et le verrou de perte.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from traderia.control.compliance.assemble import ComplianceReadings, RestingReading, compliance_context
from traderia.control.compliance.engine import ComplianceEngine
from traderia.control.compliance.instruments import DeclaredInstruments
from traderia.control.compliance.ports import BudgetAvailabilityPort
from traderia.control.compliance.rules import RestingOpening
from traderia.control.readings import account_refusal
from traderia.control.risk.assemble import (
    ExposureReading,
    PendingOrder,
    RiskReadings,
    StrategyReading,
    risk_context,
)
from traderia.control.risk.engine import DEFAULT_SETTINGS, RiskEngine, RiskInputUnavailableError
from traderia.control.risk.rules import RiskSettings
from traderia.control_service.gathering import need, read
from traderia.control_service.ledger import LedgerFacts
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
    StrategyStatusPort,
    SymbolFacts,
)
from traderia.control_service.register import RegisterKeeper
from traderia.control_service.startup import ServiceAccounts, UnexpectedAccountError
from traderia.core.contracts import RateLimitPolicy, TradeIntent
from traderia.core.ports import Clock
from traderia.core.provenance import EnvironmentKind
from traderia.observability.logging import get_logger

_log = get_logger(__name__)
N = NotJudgedCode
_NO_SYMBOL: Final = SymbolFacts(spec=None, tick=None, margins=None)


@dataclass(frozen=True, slots=True, kw_only=True)
class JudgeSettings:
    """Donnés par la configuration.

    ``risk`` : **le même objet** que celui des fermetures du mandat (``MandateExits``). Sinon, une heure réglée plus tôt
    le vendredi fermerait les positions et laisserait encore entrer. ``None`` vaut les réglages par défaut, **en
    simulation seulement** ; ailleurs, l'oubli refuse la construction."""

    environment: EnvironmentKind
    policy: RateLimitPolicy
    risk: RiskSettings | None = None

    def __post_init__(self) -> None:
        if self.risk is None and self.environment is not EnvironmentKind.SIMULATION:
            raise ValueError("réglages du risque non donnés : les entrées ne suivraient pas ceux des fermetures")

    @property
    def risk_settings(self) -> RiskSettings:
        return DEFAULT_SETTINGS if self.risk is None else self.risk


class EntryJudge:
    """Ne connaît que les entrées. Il ne partage avec les sorties ni verrou, ni file, ni fil."""

    def __init__(
        self,
        *,
        accounts: ServiceAccounts,
        broker: BrokerFactsPort,
        control: ControlFactsPort,
        statuses: StrategyStatusPort,
        horizons: HorizonPort,
        owner_keys: Mapping[str, Ed25519PublicKey],
        register: RegisterKeeper,
        budget: BudgetAvailabilityPort,
        clock: Clock,
        settings: JudgeSettings,
        instruments: DeclaredInstruments,
    ) -> None:
        """``instruments`` n'a pas de valeur par défaut : un câblage oublié échoue ici, jamais en silence.
        ``DeclaredInstruments`` seulement : la comparaison par nom n'est pas acceptée."""
        self._accounts = accounts
        self._broker = broker
        self._control = control
        self._statuses = statuses
        self._horizons = horizons
        self._owner_keys = owner_keys
        self._register = register
        self._clock = clock
        self._settings = settings
        self._instruments = instruments
        self._risk = RiskEngine()
        self._compliance = ComplianceEngine(budget=budget)
        self.log = JudgementLog()

    @property
    def risk_settings(self) -> RiskSettings:
        """Ceux que chaque jugement emploie : un assemblage les compare à ceux des fermetures."""
        return self._settings.risk_settings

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
        ref, limits = intent.account_ref, self._register.limits
        try:
            others = self._accounts.others(ref)
        except UnexpectedAccountError as error:
            raise JudgementStoppedError(N.ACCOUNT_UNEXPECTED) from error

        broker = need(
            read(ReadPiece.BROKER, lambda: self._broker.broker_facts(ref, intent.symbol, others)), ReadPiece.BROKER
        )
        resting = need(broker.resting, ReadPiece.RESTING_ORDERS)
        account = need(broker.account, ReadPiece.ACCOUNT)
        deals = need(broker.deals, ReadPiece.DEALS)
        unsettled = need(
            read(ReadPiece.UNSETTLED_ENTRIES, lambda: self._control.unsettled_entries(ref, as_of=resting.started_at)),
            ReadPiece.UNSETTLED_ENTRIES,
        )
        exits = need(
            read(ReadPiece.EXITS_DUE, lambda: self._control.exits_due(ref, as_of=resting.started_at)),
            ReadPiece.EXITS_DUE,
        )
        wanted = frozenset({intent.symbol, *(p.symbol for p in account.positions), *(o.symbol for o in resting.orders)})
        control = need(read(ReadPiece.CONTROL, lambda: self._control.control_facts(intent, wanted)), ReadPiece.CONTROL)
        owners = need(control.command_owners, ReadPiece.COMMAND_OWNERS)
        mandate = control.mandate
        if mandate is None:
            raise JudgementStoppedError(N.MANDATE_MISSING)
        strategy = self._strategy(intent)
        mandate_id = mandate.mandate.mandate_id
        symbols, measures = broker.symbols or {}, control.measures or {}
        update = self._register.update(
            LedgerFacts(
                mandate=mandate.mandate,
                account=account,
                resting=resting.orders,
                deals=deals,
                owners=owners,
                symbols=symbols,
                measures=measures,
            ),
            refusal=lambda now: account_refusal(intent, ref, account, now, limits),
            rewrite_after=None,
        )

        now = self._clock.now()
        judged = symbols.get(intent.symbol, _NO_SYMBOL)
        try:
            context = risk_context(
                intent,
                RiskReadings(
                    mandate=mandate,
                    ledger=update.reading,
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
                        exits_due=exits,
                    ),
                    measures=measures.get(intent.symbol),
                    margin=(judged.margins or {}).get(intent.side),
                    server_clock=broker.server_clock,
                ),
                now=now,
                environment=self._settings.environment,
                limits=limits,
                settings=self._settings.risk_settings,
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
                    resting=RestingReading(
                        orders=tuple(RestingOpening(symbol=o.symbol, side=o.side) for o in resting.orders),
                        listed_at=resting.started_at,
                    ),
                    unsettled=unsettled,
                ),
                now=now,
                policy=self._settings.policy,
                expected_others=others,
                limits=limits,
                instruments=self._instruments,
            ),
        )
        if self._register.lock_seen(ref, mandate_id) and not update.reading.state.entries_locked_by_loss_budget:
            # vu par la mise à jour pendant ce jugement, qui n'en a pas tenu compte
            unwritten = self._register.lock_unwritten(ref, mandate_id)
            raise JudgementStoppedError(N.LOSS_LOCK_UNWRITTEN if unwritten else N.READING_OUTDATED)
        return Judged(account_ref=ref, risk=risk, compliance=compliance)

    def _strategy(self, intent: TradeIntent) -> StrategyReading:
        """Statut et horizon illisibles restent absents : leurs règles refusent."""
        strategy_id, version = intent.source.strategy_id, intent.source.strategy_version
        return StrategyReading(
            strategy_id=strategy_id,
            version=version,
            status=read(
                ReadPiece.STRATEGY_STATUS,
                lambda: self._statuses.verified_status(strategy_id, version, self._owner_keys),
            ),
            registered_horizon=read(ReadPiece.HORIZON, lambda: self._horizons.registered_horizon(strategy_id, version)),
        )
