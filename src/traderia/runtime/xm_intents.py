"""La file des intentions d'un compte XM : prendre, juger, signer, envoyer (ADR 0058, § 8).

Branchement seulement. Le jugement, la signature, les preuves d'audit et l'envoi sont les mêmes pièces que pour la
simulation. Du dehors vers le dedans : garde des interruptions, refus qui ne demandent aucun fait, intentions d'avant le
démarrage, ordres au marché seulement, prix en pause, mode d'exécution, juge.

**Ses faits d'abord, puis l'intention.** Une intention réclamée a toujours une issue écrite. ``NextIntent`` regarde donc
celle de tête, lit ses faits, un symbole par passage, et la laisse dans la file tant qu'ils manquent
(``xm_entry_wait`` borne cette attente). Le regard, les lectures, la réclamation et le jugement se font dans le même
appel : une coupure notée pendant les lectures ne laisse rien réclamer. Les faits lus ne servent qu'à cet appel.

**Une coupure ne passe jamais pour un refus.** Le juge et ``SignedEntrySender`` rattrapent toute erreur et en font une
lecture en échec : la boucle croirait la base ou le terminal présents. ``Interruptions`` note donc ce que chaque port a
levé (``runtime.xm_interruptions``), sans rien changer à l'erreur. Deux effets :

- dès qu'une interruption est notée, la garde rend ``READ_FAILED`` à la place d'un jugement : rien ne se signe, même si
  tous les faits semblent réunis ;
- l'appel finit en levant la plus grave : un arrêt complet, puis la base perdue, puis le terminal perdu.

**Une panne imprévue du juge** (``SERVICE_ERROR``) écrit son issue comme un autre refus, puis lève
``UnforeseenJudgementError`` : la boucle verrouille les entrées, et les fermetures continuent. Devant un arrêt complet,
c'est lui qui remonte.

**Une trace due s'écrit même quand les entrées sont fermées** : ``take`` n'est alors pas appelé. ``EntryDesk`` donne
donc à l'assemblage les deux places du même objet, ``intents`` et ``register``.

**L'audit n'est pas entouré.** Une trace due écrit d'abord l'audit, puis l'issue, dans la même base. Quand elle tombe
après le jugement, c'est donc l'audit qui échoue, et l'issue ne s'essaie pas : l'étape rend ``FAILED``, sans nommer la
coupure. Rien ne part et la trace reste due. L'étape suivante, qui lit la base, dit la coupure.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from typing import Final
from uuid import UUID

from sqlalchemy import Engine

from traderia.control.commands import AccountBinding, CommandSettings
from traderia.control.entry_proofs import EntryProofs, OutcomeStore
from traderia.control.issuance import CommandIssuer
from traderia.control.keys import HmacKeyRing
from traderia.control.risk.rules import RiskSettings
from traderia.control_service.earlier_intents import EarlierIntents
from traderia.control_service.judge import EntryJudge
from traderia.control_service.loop import Intake
from traderia.control_service.outcomes import Judged, Judgement, NotJudged, NotJudgedCode, ReadPiece
from traderia.control_service.simulated_entries import MarketEntriesOnly
from traderia.control_service.xm_entry_refusals import BoundedEntriesOnly, FactlessRefusals, PricedEntriesOnly
from traderia.control_service.xm_entry_wait import EntryWait
from traderia.control_service.xm_loop import ServiceHaltError
from traderia.core.contracts import SymbolSpec, TradeIntent
from traderia.core.contracts.enums import OrderType
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger
from traderia.storage.audit import AuditLog
from traderia.storage.db.entry_outcomes import EntryOutcomeError
from traderia.storage.db.queues import QueueError

from .entry_sending import SignedEntrySender
from .xm_assembly import EntryWay
from .xm_failures import KNOWN
from .xm_interruptions import WORST_FIRST, Interruptions
from .xm_next_intent import ChosenQueue, EntryFacts, NextIntent, WaitingQueue

_log = get_logger(__name__)

_EXPECTED: Final[tuple[type[Exception], ...]] = (*KNOWN, EntryOutcomeError, QueueError, *WORST_FIRST)


class UnforeseenJudgementError(RuntimeError):
    """Le juge a rencontré une panne que rien n'attendait. L'issue de l'intention est écrite, ou due."""


@dataclass(frozen=True, slots=True, kw_only=True)
class IntentStores:
    """Ce que ``tia_control`` prête aux entrées d'un compte."""

    queue: WaitingQueue
    engine: Engine
    audit: AuditLog
    outcomes: OutcomeStore


@dataclass(frozen=True, slots=True, kw_only=True)
class IntentSettings:
    """Lus dans les fichiers versionnés, sans valeur par défaut. ``longest_wait`` et ``validity_left`` : la fin de
    l'attente des faits (``EntryWait``)."""

    worker: str
    sweep_period: timedelta
    commands: CommandSettings
    longest_wait: timedelta
    validity_left: timedelta


class _NotedOutcomes:
    def __init__(self, outcomes: OutcomeStore, watch: Interruptions) -> None:
        self.settled = watch.noted(outcomes.settled)
        self.unresolved = watch.noted(outcomes.unresolved)
        self.record = watch.noted(outcomes.record)


class _NotedIssuer:
    def __init__(self, issuer: CommandIssuer, watch: Interruptions) -> None:
        self.issue = watch.noted(issuer.issue)


class XmIntents:
    """``facts`` construit ``XmFacts`` avec les lectures de ``EntryWay`` et ce même ``Interruptions``. ``judge``
    construit le juge avec ces faits-là, les réglages de ``EntryWay.risk``, et des lectures passées par
    ``Interruptions.noted`` : une lecture qu'il n'entoure pas se perdrait comme un simple fait manquant."""

    def __init__(
        self,
        way: EntryWay,
        *,
        account_ref: str,
        stores: IntentStores,
        settings: IntentSettings,
        facts: Callable[[EntryWay, Interruptions], EntryFacts],
        judge: Callable[[EntryWay, EntryFacts, Interruptions], EntryJudge],
        keyring: HmacKeyRing,
        binding: AccountBinding,
        clock: Clock,
        monotonic: Callable[[], float],
    ) -> None:
        self._way = way
        self._ref = account_ref
        self._watch = Interruptions(way.failures)
        self._broken = False
        self._facts = facts(way, self._watch)
        self._judge = judge(way, self._facts, self._watch)
        outcomes = _NotedOutcomes(stores.outcomes, self._watch)
        issuer = CommandIssuer(
            stores.engine,
            audit=stores.audit,
            keyring=keyring,
            binding=binding,
            settings=settings.commands,
            outcomes=outcomes,
        )
        proofs = EntryProofs(
            account_ref=account_ref, audit=stores.audit, outcomes=outcomes, keep=issuer.keep_decisions, clock=clock
        )
        self._settled = proofs.settled
        self._refusals = self._judged_by(partial(proofs.waiting_before, clock.now()), clock)
        self._wait = EntryWait(
            account_ref=account_ref,
            longest=settings.longest_wait,
            left=settings.validity_left,
            clock=clock,
            monotonic=monotonic,
        )
        queue = ChosenQueue(stores.queue, self._watch)
        self._next = NextIntent(
            account_ref=account_ref,
            first=queue.first,
            choose=queue.choose,
            nothing_to_read=self._nothing_to_read,
            prepare=self._facts.prepare,
            cut=self._watch.cut,
            wait=self._wait,
        )
        self._sender = SignedEntrySender(
            account_ref=account_ref,
            queue=queue,
            worker=settings.worker,
            judge=self._guarded,
            issuer=_NotedIssuer(issuer, self._watch),
            send=way.send,
            clock=clock,
            proofs=proofs,
            sweep_period=settings.sweep_period,
        )

    @property
    def risk_settings(self) -> RiskSettings:
        """Ceux du juge, jamais une copie : l'assemblage les compare à ceux des fermetures."""
        return self._judge.risk_settings

    def take(self) -> Intake:
        return self._run(self._taken)

    def _taken(self) -> Intake:
        """La trace due d'abord : tant qu'elle manque, rien ne se lit et rien ne se réclame."""
        if not self._sender.settle():
            return Intake.FAILED
        try:
            answer = self._next.look()
            return self._sender.take() if answer is None else answer
        finally:
            self._facts.drop()

    def settle(self) -> bool:
        """Écrit la trace due et inscrit les intentions perdues, sans rien réclamer. Appelé à chaque passage, entrées
        fermées comprises : l'attente d'une intention sait ainsi quel temps ne compte pas."""
        self._wait.new_pass()
        return self._run(self._sender.settle)

    # --- jugement

    def _nothing_to_read(self, wanted: TradeIntent) -> bool:
        """Elle sera refusée, ou seulement acquittée, quels que soient les faits du courtier. Chaque cas a son refus
        dans ``_judged_by``, sous sa propre cause."""
        return (
            self._refusals.why(wanted) is not None
            or wanted.order_type is not OrderType.MARKET
            or self._way.paused(wanted.symbol)
            or self._settled(wanted.intent_id)
        )

    def _judged_by(self, waiting: Callable[[], frozenset[UUID] | None], clock: Clock) -> FactlessRefusals:
        judge, log = self._judge, self._judge.log
        bounded = BoundedEntriesOnly(judge.judge, log, spec=self._spec)
        priced = PricedEntriesOnly(bounded.judge, log, paused=self._way.paused)
        market = MarketEntriesOnly(priced.judge, log, NotJudgedCode.ORDER_TYPE_NOT_HANDLED)
        earlier = EarlierIntents(market.judge, waiting=waiting)
        return FactlessRefusals(earlier.judge, log, account_ref=self._ref, clock=clock, held=earlier.holds)

    def _spec(self, symbol: str) -> SymbolSpec | None:
        """Celles que ``prepare`` a lues. N'interroge pas le terminal : l'envoi, lui, les relit."""
        kept = self._facts.kept(symbol)
        if kept is None or kept.spec is None:
            _log.warning("xm_intents.spec_missing", account_ref=self._ref)
            return None
        try:
            return self._way.spec(kept.spec, kept.at)
        except ValueError as error:
            _log.warning("xm_intents.spec_unread", account_ref=self._ref, error_type=type(error).__name__)
            return None

    def _guarded(self, intent: TradeIntent) -> Judgement:
        """La couche la plus extérieure : une interruption notée empêche elle-même la signature."""
        judged = self._refusals.judge(intent)
        if isinstance(judged, NotJudged) and judged.code is NotJudgedCode.SERVICE_ERROR:
            self._broken = True
        worst = self._watch.worst()
        if isinstance(judged, Judged) and worst is not None:
            _log.warning(
                "xm_intents.judgement_withdrawn",
                account_ref=self._ref,
                intent_id=str(intent.intent_id),
                error_type=type(worst).__name__,
            )
            return NotJudged(intent.account_ref, intent.intent_id, NotJudgedCode.READ_FAILED, ReadPiece.BROKER)
        return judged

    # --- interruptions

    def _run[T](self, act: Callable[[], T]) -> T:
        self._watch.begin()
        self._broken = False
        try:
            done = act()
        except Exception as error:  # toujours relevée, sous son nom ou sous celui de l'interruption
            self._watch.note(error)
            worst = self._watch.worst()
            unforeseen = not isinstance(error, _EXPECTED)
            if worst is None or worst is error or (unforeseen and not isinstance(worst, ServiceHaltError)):
                raise
            raise worst from error
        worst = self._watch.worst()
        if self._broken and not isinstance(worst, ServiceHaltError):
            raise UnforeseenJudgementError("panne imprévue pendant un jugement")
        if worst is not None:
            raise worst
        return done


class EntryDesk:
    """Pour ``Awaited`` : ``intents=desk`` et ``register=desk.register``. La trace due s'écrit au pas du registre, à
    chaque passage. Puis le registre se met à jour, même si cette trace manque encore."""

    def __init__(self, build: Callable[[EntryWay], XmIntents], register: Callable[[], bool]) -> None:
        self._build, self._register = build, register
        self._made: XmIntents | None = None

    def __call__(self, way: EntryWay) -> XmIntents:
        if self._made is not None:
            raise RuntimeError("une seule file des intentions par service")
        self._made = self._build(way)
        return self._made

    def register(self) -> bool:
        if self._made is None:
            raise RuntimeError("file des intentions pas encore construite")
        settled = self._made.settle()
        return self._register() and settled


__all__ = ["EntryDesk", "IntentSettings", "IntentStores", "Interruptions", "UnforeseenJudgementError", "XmIntents"]
