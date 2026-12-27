"""Le programme de démarrage du service XM en développement : les huit étapes, dans l'ordre (ADR 0058, § 7).

1. ``SCOPE`` : courtier factice, lectures du même objet, compte simulé, base d'essai sous ses deux rôles ;
2. ``READ_LOCK`` : aucune autre lecture MetaTrader 5 sur ce poste ;
3. ``DECLARATION`` : heure du serveur et numéro du programme ;
4. ``DATABASE`` : version du schéma, limites de durée des deux connexions, limites du connecteur ;
5. ``TERMINAL`` : ouvert, seul et réservé. Rien n'est encore pris en base ;
6. ``LEASE`` : compte reconnu par la base, puis bail ;
7. ``CONNECTION`` : **un seul essai**. Le terminal montre le compte attendu ;
8. ``ASSEMBLY`` : chaque pièce parle du compte, de l'heure et du numéro déclarés, et aucune ne manque.

Au premier refus, tout est rendu, l'écran dit quoi faire, et l'erreur remonte. Rien n'est réessayé.

**À l'arrêt comme au refus** : connexion, bail, lectures, puis terminal en dernier. Le terminal reste réservé tant
qu'une lecture peut encore y parler.

Ce module ne lance rien et ne lit ni fichier de comptes, ni secret : tout lui est donné. Il n'ouvre ni ne ferme les
connexions à la base. L'écran dit toujours de regarder le terminal (``control_service.xm_start_refusal``).
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from traderia.config.accounts import SimulatedAccountConfig
from traderia.control.keys import HmacKeyRing
from traderia.control.kill_switch import KillSwitch
from traderia.control_service.xm_declaration import XmDeclaration, require_declaration
from traderia.control_service.xm_start import GiveBack, StartStep, Taking
from traderia.control_service.xm_start_refusal import refusal_words
from traderia.core.contracts.compliance import ReconnectPolicy
from traderia.core.ports import Clock
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.guardian_bridge import HeartbeatWriter
from traderia.storage.db.disposable import DisposableFacts

from .xm_alerts import XmAlerts
from .xm_assembly import Awaited, ControlSide, World, XmRules, assemble
from .xm_connection import DevelopmentSession, XmConnection
from .xm_scope import XmGround, open_development
from .xm_service import Machine, Pacing, XmService, machine, start
from .xm_stores import LeasedSide


class StartLock(Protocol):
    """Un verrou du poste. ``take`` lève s'il est tenu ailleurs, et ne garde alors rien."""

    def take(self) -> object: ...

    def give_back(self) -> object: ...


class ControlDatabase(Protocol):
    """``ControlBase``."""

    def facts(self) -> DisposableFacts | None: ...

    def require(self) -> None: ...

    def side(
        self,
        *,
        account: SimulatedAccountConfig,
        magic: int,
        keyring: HmacKeyRing,
        kill_switch: KillSwitch,
        clock: Clock,
    ) -> ControlSide: ...

    def knows_open(self, account_ref: str) -> bool: ...


class ExecutionDatabase(Protocol):
    """``ExecutionBase``."""

    def facts(self) -> DisposableFacts | None: ...

    def require(self) -> None: ...

    def side(self, *, account_ref: str, clock: Clock) -> LeasedSide: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class StartParts:
    """Tout ce que le démarrage emploie. Rien n'est facultatif, et rien n'a de valeur par défaut.

    - ``readings``, ``terminal`` : les deux verrous du poste ;
    - ``connector_limits`` : lève si les limites du connecteur manquent ou sont trop longues ;
    - ``recognise`` : lève si la base ne reconnaît pas ce compte (ADR 0055) ;
    - ``alerts_file`` : le fichier du chien de garde. Absent, le service démarre, entrées fermées ;
    - ``screen`` : montre au propriétaire, ligne par ligne, pourquoi le service n'a pas démarré."""

    broker: FakeBroker
    readings: StartLock
    terminal: StartLock
    control: ControlDatabase
    execution: ExecutionDatabase
    connector_limits: Callable[[], object]
    recognise: Callable[[str], object]
    policy: ReconnectPolicy
    rng: random.Random
    keyring: HmacKeyRing
    kill_switch: KillSwitch
    writer: HeartbeatWriter
    alerts_file: Path
    rules: XmRules
    world: World
    awaited: Awaited
    pacing: Pacing
    sleep: Callable[[float], None]
    screen: Callable[[tuple[str, ...]], object]


class _Locks:
    """Les deux verrous du poste, rendus ensemble : les lectures, puis le terminal, même si rendre les lectures
    échoue."""

    def __init__(self, readings: StartLock, terminal: StartLock) -> None:
        self._readings = readings
        self._terminal = terminal
        self._terminal_taken = False

    def take_readings(self) -> None:
        self._readings.take()

    def take_terminal(self) -> None:
        self._terminal.take()
        self._terminal_taken = True

    def give_back(self) -> None:
        try:
            self._readings.give_back()
        finally:
            if self._terminal_taken:
                self._terminal.give_back()


class _Start:
    """Un démarrage. Chaque étape garde ce que les suivantes emploient."""

    _session: DevelopmentSession
    _ground: XmGround
    _leased: LeasedSide
    _connection: XmConnection

    def __init__(self, declared: XmDeclaration, parts: StartParts) -> None:
        self._declared = declared
        self._parts = parts
        self._ref = declared.account.account_ref
        self._locks = _Locks(parts.readings, parts.terminal)
        self._step = StartStep.SCOPE
        self._scope_open = False

    def run(self) -> XmService:
        started = False
        try:
            service = start(
                self._takings(),
                self._build,
                account_ref=self._ref,
                pacing=self._parts.pacing,
                sleep=self._parts.sleep,
            )
            started = True
            return service
        finally:  # une interruption au clavier laisse aussi le compte sans surveillance
            if not started:
                self._say_refused()

    def _takings(self) -> tuple[Taking, ...]:
        """Le terminal n'a pas de geste à lui : ``_Locks`` le rend après les lectures."""
        return (
            self._taking(StartStep.SCOPE, self._open_scope),
            self._taking(StartStep.READ_LOCK, self._locks.take_readings, self._locks.give_back),
            self._taking(StartStep.DECLARATION, lambda: require_declaration(self._declared)),
            self._taking(StartStep.DATABASE, self._check_bases),
            self._taking(StartStep.TERMINAL, self._locks.take_terminal),
            self._taking(StartStep.LEASE, self._take_lease, self._give_back_lease),
            self._taking(StartStep.CONNECTION, self._connect, self._disconnect),
        )

    def _taking(self, step: StartStep, take: Callable[[], object], give_back: GiveBack | None = None) -> Taking:
        def noted() -> None:
            self._step = step
            take()

        return Taking(step, noted, give_back)

    # --- les étapes

    def _open_scope(self) -> None:
        self._session = DevelopmentSession(self._parts.broker, account=self._declared.account)
        self._ground = open_development(
            orders=self._parts.broker,
            reads=self._session.reads,
            control=self._parts.control.facts(),
            execution=self._parts.execution.facts(),
            account=self._declared.account,
        )
        self._scope_open = True

    def _check_bases(self) -> None:
        self._parts.control.require()
        self._parts.execution.require()
        self._parts.connector_limits()

    def _take_lease(self) -> None:
        self._parts.recognise(self._ref)
        self._leased = self._parts.execution.side(account_ref=self._ref, clock=self._parts.world.clock)
        self._leased.side.lease.acquire()

    def _give_back_lease(self) -> None:
        self._leased.release()

    def _connect(self) -> None:
        self._connection = XmConnection(
            self._ground,
            self._session,
            policy=self._parts.policy,
            monotonic=self._parts.world.monotonic,
            sleep=self._parts.sleep,
            rng=self._parts.rng,
        )
        proven = False
        try:
            self._connection.open(max_wait_seconds=0)
            proven = True
        finally:
            if not proven:  # la connexion a pu s'ouvrir, et le compte se refuser ensuite
                self._disconnect()

    def _disconnect(self) -> None:
        self._connection.close()

    def _build(self) -> Machine:
        self._step = StartStep.ASSEMBLY
        parts, world = self._parts, self._parts.world
        self._require_one_account()
        alerts = XmAlerts(
            parts.alerts_file,
            account_ref=self._ref,
            data_origin=self._ground.reads.data_origin,
            clock=world.clock,
            monotonic=world.monotonic,
        )
        assembled = assemble(
            self._ground,
            session=self._session,
            connection=self._connection,
            control=parts.control.side(
                account=self._declared.account,
                magic=self._declared.magic,
                keyring=parts.keyring,
                kill_switch=parts.kill_switch,
                clock=world.clock,
            ),
            execution=self._leased.side,
            keyring=parts.keyring,
            kill_switch=parts.kill_switch,
            alerts=alerts,
            rules=parts.rules,
            world=world,
            awaited=parts.awaited,
        )
        return machine(
            assembled,
            account_ref=self._ref,
            kill_switch=parts.kill_switch,
            writer=parts.writer,
            alerts=alerts,
            clock=world.clock,
        )

    def _require_one_account(self) -> None:
        """Les pièces construites ailleurs parlent toutes de la déclaration. Avec deux numéros, nos positions
        passeraient pour étrangères, et personne ne les fermerait."""
        normalizer, account = self._parts.awaited.normalizer, self._declared.account
        checks = (
            (self._parts.rules.magic == self._declared.magic, "numéro du programme différent de celui déclaré"),
            (normalizer.account_ref == account.account_ref, "heure d'un autre compte"),
            (normalizer.convention.value == self._declared.hour, "convention d'heure différente de celle déclarée"),
            (self._parts.writer.files.login == account.login, "signe de vie d'un autre compte"),
        )
        if refusals := [reason for same, reason in checks if not same]:
            raise ValueError("pièces du service : " + " ; ".join(refusals))

    # --- l'écran

    def _say_refused(self) -> None:
        """Tout est déjà rendu. Une base refusée à la première étape ne se lit pas : elle n'est peut-être pas la
        nôtre."""
        known_open = False
        try:
            known_open = self._scope_open and self._parts.control.knows_open(self._ref)
        finally:
            self._parts.screen(refusal_words(self._step, known_open=known_open))


def start_xm(declared: XmDeclaration, parts: StartParts) -> XmService:
    """Le service prêt à marcher ; ``run`` porte ensuite la boucle, et rend tout à la fin."""
    return _Start(declared, parts).run()


__all__ = ["ControlDatabase", "ExecutionDatabase", "StartLock", "StartParts", "start_xm"]
