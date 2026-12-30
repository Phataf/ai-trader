"""Signature des sorties protectrices : fermer, réduire ou annuler sans décision de risque (ADR 0022, ADR 0023).

Une sortie protectrice (stop absent, règle de détention, échéance d'un ordre en attente, protection du Risk Engine)
ne passe pas par une intention : le contrat interdit toute décision de risque ou de conformité hors du motif
``INTENT``. L'émetteur est donc seul à borner ce qu'une telle sortie peut faire :

- il ne signe que les couples (motif, action) de ``ADMITTED_ACTIONS``, table fermée, jamais un déplacement de stop.
  ``INTENT`` (ADR 0039) n'y est pas ;
- sous l'arrêt d'urgence (ADR 0052), il signe en plus la fermeture entière d'une position ou l'annulation d'un ordre,
  motif ``KILL_SWITCH``, seulement si l'appelant lui donne l'arrêt copié en base (``stop_id``). Sans lui, ce motif est
  refusé, comme avant ;
- la commande est bâtie sur la position ou l'ordre **relu** : côté, volume et stop courant viennent de la lecture,
  jamais du carnet ni de la demande. La passerelle relit de toute façon avant l'envoi et refuse un écart ;
- une réduction est bornée au volume relu, arrondie vers le bas au pas de la fiche du symbole lue, et doit laisser un
  volume nul ou au moins égal au minimum ;
- une fermeture n'est jamais signée de nouveau à l'aveugle : dans la transaction qui l'écrirait, l'émetteur relit en
  base les dernières fermetures signées pour cette position, quel qu'en soit le motif, et leur état. Il ne signe que si
  la règle ``next_step`` demande une nouvelle commande, pour la suite entière comme pour chacune : une horloge qui
  recule change leur ordre, pas leur issue. Un état absent ou illisible refuse, sans jamais se résoudre avec le temps ;
  une fermeture jamais remise n'est remplacée qu'une fois ``EXPIRED`` écrit au journal. La lecture des positions doit
  avoir commencé après la dernière issue. La base fait foi, jamais la mémoire ni le carnet : un redémarrage
  n'oublie rien, et un verrou par position empêche deux émetteurs de signer à la fois ;
- **la position se reconnaît à ses deux numéros** (ADR 0048, amendement 2). Les fermetures se cherchent sous son
  identifiant, puis sous chaque ticket qu'elle a porté : quand le courtier a changé son ticket, la base retient la
  paire, dans la même transaction. Le carnet y ajoute les numéros d'une position disparue qui est peut-être celle-ci
  (``DoubtingNoter``) : il ne peut que faire refuser, jamais faire signer ;
- **une fermeture signée dont le texte est abîmé en base** ne retient que les positions qu'elle peut viser. Finie au
  journal des commandes, elle ne retient rien. Sinon, une position part seulement si la ligne vise autre chose : une
  autre position d'après le carnet ou, si le carnet ne la connaît pas, un autre symbole. Dans le doute, rien ne se
  signe. L'alerte nomme la commande, et ``damaged`` ferme les entrées tant qu'une ligne reste abîmée. La même règle dit
  quelles positions ouvertes elle retient (``held_by_damage``) : l'alerte et le refus ne peuvent pas se contredire ;
- tout autre cas est refusé **avant la signature**, sous un code fermé (``ExitRefusal``), et la sortie reste due.

La commande est signée par la clé active du même trousseau que les entrées (ADR 0023 : aucune clé nouvelle), vit
``command_ttl_seconds``, et s'écrit en base dans une seule transaction avant tout envoi (la passerelle exige
``PENDING`` au journal). Elle se note ensuite au carnet des sorties (positions seulement), puis s'audite par
identifiants et codes fermés. Un échec du carnet ou de l'audit est journalisé et ne retient jamais la sortie ; un
échec de la signature ou de la base n'émet rien, et la sortie reste due chez l'appelant, qui suit ``next_step``.

**Limites.** Chaque essai est une commande nouvelle, sous un nouvel identifiant. Une base indisponible
lève : rien n'est signé, et la sortie reste due. L'état des commandes vient d'un port (``ReadCommand``), que
seul le journal durable de la passerelle remplira. Le garde ne porte que sur les fermetures : une annulation d'ordre
refusée se redemande au passage suivant du décideur, et ne peut rien ouvrir. Une commande que le contrat
refuse à sa construction lève ``ValidationError`` comme une signature en échec : rien n'est signé, écrit, noté ni
audité, et la sortie reste due chez l'appelant. Aucun décideur n'appelle encore cet émetteur.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Protocol, runtime_checkable
from uuid import UUID

from sqlalchemy import Connection, Engine

from traderia.control.commands import AccountBinding, CommandSettings
from traderia.control.exit_book import ExitBookError, ExitStoreError
from traderia.control.exits import (
    CommandReading,
    ExitDuty,
    ExitStep,
    IssuedExit,
    PositionsReading,
    ReadCommand,
    next_step,
)
from traderia.control.keys import HmacKeyRing
from traderia.control.position_identity import PositionNumbers, numbers_of
from traderia.control.risk.sizing import floor_to_step
from traderia.core.contracts import ManagementCommand, SymbolSpec, TradingMode
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import BrokerOrder, BrokerPosition
from traderia.core.signing import SignatureError
from traderia.observability.logging import get_logger
from traderia.storage.audit import AuditLog
from traderia.storage.db.records import ContractStore, DamagedClose

_log = get_logger(__name__)

_R = ManagementReason
_A = ManagementAction

ADMITTED_ACTIONS: Final[Mapping[ManagementReason, frozenset[ManagementAction]]] = MappingProxyType(
    {
        _R.MISSING_STOP: frozenset({_A.CLOSE}),
        _R.HOLDING_RULE: frozenset({_A.CLOSE}),
        _R.PENDING_EXPIRY: frozenset({_A.CANCEL_PENDING}),
        _R.RISK_ENGINE: frozenset({_A.CLOSE, _A.PARTIAL_CLOSE}),
    }
)
"""Seuls couples (motif, action) qu'une sortie protectrice peut signer. Jamais ``MOVE_STOP`` : aucune voie sans
décision ne touche un stop."""


_UNDER_THE_STOP: Final = frozenset({_A.CLOSE, _A.CANCEL_PENDING})
"""Ce que le motif ``KILL_SWITCH`` signe, avec l'arrêt copié en base."""

_CLOSES: Final = frozenset({_A.CLOSE, _A.PARTIAL_CLOSE})
_PERHAPS_SENT: Final = frozenset({CommandStatus.SENDING, CommandStatus.SENT, CommandStatus.UNKNOWN})


class ExitRefusal(StrEnum):
    """Codes fermés d'un refus de l'émetteur, audités tels quels."""

    ACCOUNT_NOT_BOUND = "account_not_bound"
    MODE_NOT_ALLOWED = "mode_not_allowed"
    REASON_NOT_ADMITTED = "reason_not_admitted"
    ACTION_NOT_ADMITTED = "action_not_admitted"
    PARAMETERS_INVALID = "parameters_invalid"
    TARGET_GONE = "target_gone"
    PREVIOUS_UNSETTLED = "previous_unsettled"
    SPEC_MISSING = "spec_missing"
    VOLUME_BELOW_MINIMUM = "volume_below_minimum"
    VOLUME_NOT_BELOW_HELD = "volume_not_below_held"
    REMAINDER_BELOW_MINIMUM = "remainder_below_minimum"


class ExitRefusedError(Exception):
    """Aucune commande n'est signée pour cette sortie ; elle reste due."""

    def __init__(self, code: ExitRefusal) -> None:
        super().__init__(code.value)
        self.code = code


@dataclass(frozen=True, slots=True, kw_only=True)
class ExitRequest:
    """Ce que le décideur demande. Ni côté, ni volume détenu, ni stop : ils viennent de la relecture."""

    account_ref: str
    reason: ManagementReason
    action: ManagementAction
    position_ticket: int | None = None
    order_ticket: int | None = None
    close_volume_lots: Decimal | None = None  # réduction seulement (PARTIAL_CLOSE)


class ExitNoter(Protocol):
    """Le carnet des sorties, réduit à la note d'une commande émise (``ExitBook.issued``)."""

    def issued(self, account_ref: str, position_ticket: int, command: IssuedExit, *, now: datetime) -> object: ...


@runtime_checkable
class DoubtingNoter(ExitNoter, Protocol):
    """Un carnet qui dit aussi sous quels numéros une position lue a peut-être déjà reçu une fermeture
    (``ExitBook.may_be``). Le carnet vivant l'est toujours (``runtime.exit_sending.BookNoter``)."""

    def may_be(
        self, account_ref: str, position: PositionNumbers, read: Iterable[PositionNumbers]
    ) -> frozenset[int]: ...


@runtime_checkable
class KnowingNoter(ExitNoter, Protocol):
    """Un carnet qui dit aussi pour quelle position une commande a été notée (``ExitBook.aimed_at``)."""

    def aimed_at(self, account_ref: str, command_id: UUID) -> frozenset[int]: ...


@runtime_checkable
class ReadsTogether(Protocol):
    """Un ``ReadCommand`` qui lit aussi plusieurs commandes en une fois, sur la connexion de l'appelant."""

    def many(
        self, command_ids: Iterable[UUID], *, connection: Connection | None = None
    ) -> Mapping[UUID, CommandReading]: ...


def _check_parameters(request: ExitRequest) -> None:
    on_order = request.action is _A.CANCEL_PENDING
    if on_order and (request.order_ticket is None or request.position_ticket is not None):
        raise ExitRefusedError(ExitRefusal.PARAMETERS_INVALID)
    if not on_order and (request.position_ticket is None or request.order_ticket is not None):
        raise ExitRefusedError(ExitRefusal.PARAMETERS_INVALID)
    if request.action is _A.PARTIAL_CLOSE:
        if request.close_volume_lots is None or request.close_volume_lots <= 0:
            raise ExitRefusedError(ExitRefusal.PARAMETERS_INVALID)
    elif request.close_volume_lots is not None:
        raise ExitRefusedError(ExitRefusal.PARAMETERS_INVALID)


def _check_admitted(request: ExitRequest, binding: AccountBinding, stop_id: UUID | None) -> None:
    if request.account_ref != binding.account_ref:
        raise ExitRefusedError(ExitRefusal.ACCOUNT_NOT_BOUND)
    if binding.mode is not TradingMode.DEMO:
        raise ExitRefusedError(ExitRefusal.MODE_NOT_ALLOWED)
    under_the_stop = request.reason is _R.KILL_SWITCH and stop_id is not None
    actions = _UNDER_THE_STOP if under_the_stop else ADMITTED_ACTIONS.get(request.reason)
    if actions is None:
        raise ExitRefusedError(ExitRefusal.REASON_NOT_ADMITTED)
    if request.action not in actions:
        raise ExitRefusedError(ExitRefusal.ACTION_NOT_ADMITTED)
    _check_parameters(request)


def _reduction(requested: Decimal, held: BrokerPosition, spec: SymbolSpec | None, account_ref: str) -> Decimal:
    """Volume à fermer : borné au volume relu, arrondi vers le bas au pas lu ; le reste est nul ou au moins le
    minimum. Sans la fiche de ce symbole sur ce compte, aucun pas ni minimum : refus."""
    if spec is None or spec.symbol != held.symbol or spec.account_ref != account_ref:
        raise ExitRefusedError(ExitRefusal.SPEC_MISSING)
    volume = floor_to_step(min(requested, held.volume), spec.volume_step)
    if volume < spec.volume_min:
        raise ExitRefusedError(ExitRefusal.VOLUME_BELOW_MINIMUM)
    if volume >= held.volume:
        raise ExitRefusedError(ExitRefusal.VOLUME_NOT_BELOW_HELD)
    if held.volume - volume < spec.volume_min:
        raise ExitRefusedError(ExitRefusal.REMAINDER_BELOW_MINIMUM)
    return volume


def _target(
    request: ExitRequest,
    positions: Sequence[BrokerPosition],
    orders: Sequence[BrokerOrder],
    spec: SymbolSpec | None,
) -> dict[str, object]:
    """Champs de la cible, tels que relus."""
    if request.action is _A.CANCEL_PENDING:
        order = next((o for o in orders if o.ticket == request.order_ticket), None)
        if order is None:
            raise ExitRefusedError(ExitRefusal.TARGET_GONE)
        return {"symbol": order.symbol, "order_ticket": order.ticket}
    held = next((p for p in positions if p.ticket == request.position_ticket), None)
    if held is None:
        raise ExitRefusedError(ExitRefusal.TARGET_GONE)
    fields: dict[str, object] = {
        "symbol": held.symbol,
        "position_ticket": held.ticket,
        "position_side": held.side,
        "position_volume_lots": held.volume,
        "current_stop_loss": held.stop_loss,
    }
    if request.action is _A.PARTIAL_CLOSE:
        if request.close_volume_lots is None:  # déjà refusé par _check_parameters ; dit ici pour le typage
            raise ExitRefusedError(ExitRefusal.PARAMETERS_INVALID)
        fields["close_volume_lots"] = _reduction(request.close_volume_lots, held, spec, request.account_ref)
    return fields


def assemble_exit_command(
    request: ExitRequest,
    *,
    positions: Sequence[BrokerPosition],
    orders: Sequence[BrokerOrder],
    spec: SymbolSpec | None,
    binding: AccountBinding,
    keyring: HmacKeyRing,
    now: datetime,
    settings: CommandSettings,
    command_id_factory: Callable[[], UUID] = uuid7,
    stop_id: UUID | None = None,
) -> ManagementCommand:
    """Commande de gestion signée pour une sortie protectrice, ou ``ExitRefusedError`` avant toute signature.
    ``stop_id`` : l'arrêt d'urgence copié en base ; seul le motif ``KILL_SWITCH`` le cite."""
    _check_admitted(request, binding, stop_id)
    target = _target(request, positions, orders, spec)
    command_id = command_id_factory()
    command = ManagementCommand.model_validate(
        {
            "command_id": command_id,
            "reason": request.reason,
            "kill_switch_command_id": stop_id if request.reason is _R.KILL_SWITCH else None,
            "created_at": now,
            "expires_at": now + timedelta(seconds=settings.command_ttl_seconds),
            "account_ref": binding.account_ref,
            "mode": binding.mode,
            "expected_login": binding.expected_login,
            "expected_server": binding.expected_server,
            "action": request.action,
            "max_deviation_points": settings.max_deviation_points,
            "magic": binding.magic,
            "comment": order_comment(command_id),
            "key_id": keyring.active_key_id,
            **target,
        }
    )
    return keyring.sign(command)


class CitingIssuer:
    """L'émetteur d'un arrêt d'urgence (``ExitIssuer.citing``)."""

    def __init__(self, issuer: ExitIssuer, stop_id: UUID) -> None:
        self._issuer = issuer
        self._stop_id = stop_id

    def issue(
        self,
        request: ExitRequest,
        *,
        positions: Sequence[BrokerPosition],
        orders: Sequence[BrokerOrder],
        spec: SymbolSpec | None,
        positions_as_of: datetime,
        now: datetime,
    ) -> ManagementCommand:
        return self._issuer.issue(
            request,
            positions=positions,
            orders=orders,
            spec=spec,
            positions_as_of=positions_as_of,
            now=now,
            stop_id=self._stop_id,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class _Signed:
    """Ce que la base garde de déjà signé pour une position."""

    closes: tuple[ManagementCommand, ...]  # les siennes, dans l'ordre de leur date signée
    damaged: tuple[DamagedClose, ...]  # celles du compte dont le texte ne dit plus la position
    sought: frozenset[int]  # tous ses numéros


def _target_ids(request: ExitRequest) -> dict[str, int]:
    tickets = {"position_ticket": request.position_ticket, "order_ticket": request.order_ticket}
    return {name: ticket for name, ticket in tickets.items() if ticket is not None}


class ExitIssuer:
    """Émet les sorties protectrices : refus audité, ou commande signée, écrite, notée au carnet, auditée."""

    def __init__(
        self,
        engine: Engine,
        *,
        audit: AuditLog,
        book: ExitNoter,
        read: ReadCommand,
        keyring: HmacKeyRing,
        binding: AccountBinding,
        settings: CommandSettings,
        command_id_factory: Callable[[], UUID] = uuid7,
    ) -> None:
        self._engine = engine
        self._store = ContractStore(engine)
        self._audit = audit
        self._book = book
        self._told_shared: set[tuple[str, PositionNumbers]] = set()
        self._damaged: dict[UUID, DamagedClose] = {}
        self._looked = False
        self._read = read
        self._keyring = keyring
        self._binding = binding
        self._settings = settings
        self._command_id_factory = command_id_factory

    @property
    def damaged(self) -> frozenset[UUID]:
        """Fermetures signées abîmées en base, à la dernière lecture. Aucune entrée ne doit partir."""
        return frozenset(self._damaged)

    def look(self, damaged: Iterable[DamagedClose]) -> None:
        """Ce que la base dit sans qu'une fermeture soit demandée (``ContractStore.damaged_closes``). La première fois,
        la fin s'écrit même si rien n'est abîmé : une réparation faite pendant l'arrêt n'a été vue par personne, et
        l'alerte du programme précédent durerait sans fin."""
        found = {one.command_id: one for one in damaged}
        if not (found or self._damaged or self._looked):
            _log.info("management_command_record_restored", account_ref=self._binding.account_ref)
        self._looked = True
        self._tell_damaged(self._binding.account_ref, found)

    def held_by_damage(self, positions: Iterable[BrokerPosition]) -> frozenset[int]:
        """Les tickets, parmi ces positions lues, qu'aucune fermeture ne peut quitter : une fermeture abîmée et sans
        issue vise peut-être chacun. Jamais envoyée, elle ne retient rien ici : elle expire en une minute au plus."""
        unsettled = [one for one in self._damaged.values() if self._without_outcome(one)]
        if not unsettled:
            return frozenset()
        read = tuple(positions)
        numbers = frozenset(numbers_of(one) for one in read)
        held = set[int]()
        for one in read:
            mine = numbers_of(one)
            sought = frozenset({mine.ticket, mine.identifier})
            if isinstance(self._book, DoubtingNoter):
                sought |= self._book.may_be(self._binding.account_ref, mine, numbers)
            if any(not self._elsewhere(close, sought, one.symbol) for close in unsettled):
                held.add(one.ticket)
        return frozenset(held)

    def _without_outcome(self, close: DamagedClose) -> bool:
        """Envoyée peut-être, ou d'un état que le journal ne dit pas. Une lecture en échec lève : rien ne se conclut."""
        outcome = self._read(close.command_id)
        return outcome is None or outcome.status in _PERHAPS_SENT

    def issue(
        self,
        request: ExitRequest,
        *,
        positions: Sequence[BrokerPosition],
        orders: Sequence[BrokerOrder],
        spec: SymbolSpec | None,
        positions_as_of: datetime,
        now: datetime,
        stop_id: UUID | None = None,
    ) -> ManagementCommand:
        """``positions_as_of`` : début de la lecture des positions, comparé à l'issue des fermetures précédentes."""
        try:
            _check_admitted(request, self._binding, stop_id)  # avant d'ouvrir une transaction
            with self._engine.begin() as tx:  # écrite avant tout envoi : la passerelle exige PENDING au journal
                reading = PositionsReading(
                    at=positions_as_of,
                    tickets=frozenset(p.ticket for p in positions),
                    numbers=frozenset(numbers_of(p) for p in positions),
                )
                symbol = next((p.symbol for p in positions if p.ticket == request.position_ticket), None)
                self._check_previous(request, reading, symbol=symbol, now=now, connection=tx)
                command = assemble_exit_command(
                    request,
                    positions=positions,
                    orders=orders,
                    spec=spec,
                    binding=self._binding,
                    keyring=self._keyring,
                    now=now,
                    settings=self._settings,
                    command_id_factory=self._command_id_factory,
                    stop_id=stop_id,
                )
                self._store.put(command, connection=tx)
        except ExitRefusedError as refused:
            self._refused(request, refused.code)
            raise
        except SignatureError as error:
            _log.critical(
                "management_command_signing_failed",
                account_ref=request.account_ref,
                reason=request.reason.value,
                action=request.action.value,
                error_type=type(error).__name__,
            )
            raise
        _log.info(
            "management_command_issued",
            command_id=str(command.command_id),
            account_ref=command.account_ref,
            reason=command.reason.value,
            action=command.action.value,
        )
        if command.position_ticket is not None:
            self._noted(command, command.position_ticket, now)
        self._issued(command, request)
        return command

    def citing(self, stop_id: UUID) -> CitingIssuer:
        """Le même émetteur, pour les fermetures de cet arrêt d'urgence, déjà copié en base."""
        return CitingIssuer(self, stop_id)

    def _check_previous(
        self,
        request: ExitRequest,
        positions: PositionsReading,
        *,
        symbol: str | None,
        now: datetime,
        connection: Connection,
    ) -> None:
        """Refuse une fermeture tant qu'une de celles déjà signées pour cette position peut encore agir, ou que son
        issue est inconnue. Une seule règle, celle du suivi des sorties (``next_step``) : aucune copie ici. La suite
        entière règle l'attente entre deux essais ; chaque fermeture est aussi jugée seule, car leur ordre vient d'une
        date signée. Une fermeture abîmée qui vise peut-être cette position se juge seule aussi : elle n'allonge pas
        l'attente d'une autre."""
        ticket = request.position_ticket
        if request.action not in _CLOSES or ticket is None:
            return
        held = next((numbers for numbers in positions.numbers if numbers.ticket == ticket), None)
        if held is None:
            raise ExitRefusedError(ExitRefusal.TARGET_GONE)
        found = self._signed_closes(request.account_ref, held, positions.numbers, connection=connection)
        signed, unsure = found.closes, self._may_aim_at(found, symbol)
        seen = self._outcomes((*signed, *unsure), connection=connection)
        if any(positions.at <= outcome.at <= now for outcome in seen.values()):  # un instant futur : ``next_step``
            raise ExitRefusedError(ExitRefusal.PREVIOUS_UNSETTLED)
        issued = tuple(IssuedExit(command_id=c.command_id, expires_at=c.expires_at) for c in signed)
        alone = (*issued[:-1], *(IssuedExit(command_id=c.command_id, expires_at=c.expires_at) for c in unsure))
        for commands in (issued, *((one,) for one in alone)):
            duty = ExitDuty(
                account_ref=request.account_ref, position_ticket=ticket, reason=request.reason, commands=commands
            )
            if next_step(duty, positions=positions, read=seen.get, now=now).step is not ExitStep.ISSUE:
                raise ExitRefusedError(ExitRefusal.PREVIOUS_UNSETTLED)

    def _may_aim_at(self, found: _Signed, symbol: str | None) -> tuple[DamagedClose, ...]:
        """Les fermetures abîmées qui visent peut-être cette position."""
        return tuple(one for one in found.damaged if not self._elsewhere(one, found.sought, symbol))

    def _elsewhere(self, one: DamagedClose, sought: frozenset[int], symbol: str | None) -> bool:
        """Le carnet dit pour quelle position elle a été notée ; il ne dit pas ce qu'elle est devenue. S'il ne la
        connaît pas : une fermeture ne peut rien sur un autre symbole."""
        noted = (
            self._book.aimed_at(one.account_ref, one.command_id)
            if isinstance(self._book, KnowingNoter)
            else frozenset[int]()
        )
        return noted.isdisjoint(sought) if noted else one.symbol != symbol

    def _tell_damaged(self, account_ref: str, damaged: dict[UUID, DamagedClose]) -> None:
        """``damaged`` : toutes celles du compte, avec celles que la lecture faite ne pouvait pas rendre
        (``_out_of_sight``). L'alerte finit seulement quand il n'en reste aucune."""
        for one in sorted(damaged.keys() - self._damaged.keys()):
            _log.critical("management_command_record_damaged", account_ref=account_ref, command_id=str(one))
        if self._damaged and not damaged:
            _log.warning("management_command_record_restored", account_ref=account_ref)
        self._damaged = damaged

    def _out_of_sight(self) -> dict[UUID, DamagedClose]:
        """Celles qu'une demande de fermeture ne rend que pour leur propre position. Leur absence n'y prouve donc rien :
        elles ne finissent qu'à la relecture du compte entier (``look``), et retiennent jusque-là comme les autres."""
        return {key: one for key, one in self._damaged.items() if one.only_from_its_position}

    def _signed_closes(
        self, account_ref: str, held: PositionNumbers, read: frozenset[PositionNumbers], *, connection: Connection
    ) -> _Signed:
        """Les fermetures signées pour cette position sous tous ses numéros, dans l'ordre de leur date signée. Le verrou
        de l'identifiant se prend le premier : deux demandes sous deux tickets s'attendent.

        Pour l'identifiant, la base rend aussi les fermetures signées sous les autres tickets connus : elles comptent
        toutes, même si la position lue ne montre aucun changement. Pour un autre numéro, seules comptent celles signées
        sous lui : il est peut-être l'identifiant d'une autre position, dont les fermetures ne retiennent rien ici."""
        found, damaged, sought = dict[UUID, ManagementCommand](), dict[UUID, DamagedClose](), set[int]()

        def seek(numbers: frozenset[int]) -> None:
            for number in sorted(numbers - sought):
                sought.add(number)
                whole = number == held.identifier
                for close in self._store.position_closes(account_ref, number, connection=connection):
                    if isinstance(close, DamagedClose):
                        damaged[close.command_id] = close
                    elif whole or close.position_ticket == number:
                        found[close.command_id] = close

        seek(frozenset({held.identifier}))
        if held.renumbered:
            known = self._store.position_tickets(account_ref, held.identifier, held.ticket, connection=connection)
            if known.shared:
                self._tell_shared(account_ref, held)
            seek(known.numbers)
        if isinstance(self._book, DoubtingNoter):
            seek(self._book.may_be(account_ref, held, read))
        every = self._out_of_sight() | damaged
        self._tell_damaged(account_ref, every)
        closes = tuple(sorted(found.values(), key=lambda command: (command.created_at, command.command_id)))
        return _Signed(closes=closes, damaged=tuple(every.values()), sought=frozenset(sought))

    def _tell_shared(self, account_ref: str, held: PositionNumbers) -> None:
        """La base connaît ce ticket pour une autre position : impossible chez MetaTrader 5, donc à regarder. La sortie
        n'attend pas pour autant, sauf si une fermeture signée sous l'un de ces numéros est sans issue."""
        if (account_ref, held) in self._told_shared:
            return
        self._told_shared.add((account_ref, held))
        _log.critical(
            "management_command_ticket_of_another_position", account_ref=account_ref, position_ticket=held.ticket
        )

    def _outcomes(
        self, signed: Sequence[ManagementCommand | DamagedClose], *, connection: Connection
    ) -> dict[UUID, CommandReading]:
        """L'état de chaque fermeture déjà signée. **Une seule lecture, sur la connexion qui signe**, si le journal le
        sait : lues une par une ailleurs, elles laissaient cette transaction sans instruction un temps qui grandit à
        chaque échec, et la base coupe la signature au bout de ``LONGEST_IDLE``."""
        read = self._read
        if not signed or not isinstance(read, ReadsTogether):
            return {command.command_id: self._outcome(command, read) for command in signed}
        found: Mapping[UUID, CommandReading] | None = None

        def together(command_id: UUID) -> CommandReading | None:
            nonlocal found
            if found is None:
                found = read.many([command.command_id for command in signed], connection=connection)
            return found.get(command_id)

        return {command.command_id: self._outcome(command, together) for command in signed}

    @staticmethod
    def _outcome(command: ManagementCommand | DamagedClose, read: ReadCommand) -> CommandReading:
        """État d'une fermeture déjà écrite en base. Elle en a toujours un : absent ou illisible, il refuse. Jamais
        remise, elle refuse aussi, même échue : une horloge reculée la laisserait partir. Seul ``EXPIRED``, écrit au
        journal et définitif, prouve le contraire."""
        try:
            outcome = read(command.command_id)
        except Exception as error:  # signalé ci-dessous, jamais silencieux ; sans état lisible, rien ne se signe
            _log.critical(
                "management_command_previous_unreadable",
                command_id=str(command.command_id),
                account_ref=command.account_ref,
                position_ticket=command.position_ticket if isinstance(command, ManagementCommand) else None,
                error_type=type(error).__name__,
            )
            raise ExitRefusedError(ExitRefusal.PREVIOUS_UNSETTLED) from error
        if outcome is None or outcome.status is CommandStatus.PENDING:
            raise ExitRefusedError(ExitRefusal.PREVIOUS_UNSETTLED)
        return outcome

    def _noted(self, command: ManagementCommand, position_ticket: int, now: datetime) -> None:
        """Une note en échec ne retient pas la sortie : la commande est en base, la passerelle peut l'envoyer."""
        noted = IssuedExit(command_id=command.command_id, expires_at=command.expires_at)
        try:
            self._book.issued(command.account_ref, position_ticket, noted, now=now)
        except (ExitStoreError, ExitBookError) as error:
            _log.critical(
                "management_command_book_failed",
                command_id=str(command.command_id),
                account_ref=command.account_ref,
                position_ticket=position_ticket,
                error_type=type(error).__name__,
            )

    def _issued(self, command: ManagementCommand, request: ExitRequest) -> None:
        payload: dict[str, object] = {
            "command_id": str(command.command_id),
            "account_ref": command.account_ref,
            "mode": command.mode.value,
            "reason": command.reason.value,
            "action": command.action.value,
            **_target_ids(request),
            "key_id": command.key_id,
        }
        try:
            self._audit.record(
                "ORDER", "management_command.issued", subject_id=str(command.command_id), payload=payload
            )
        except Exception as error:  # signalé ci-dessous, jamais silencieux ; une sortie n'attend jamais son audit
            _log.error(
                "management_command_issue_audit_failed",
                command_id=str(command.command_id),
                account_ref=command.account_ref,
                error_type=type(error).__name__,
            )

    def _refused(self, request: ExitRequest, code: ExitRefusal) -> None:
        _log.warning(
            "management_command_refused",
            code=code.value,
            account_ref=request.account_ref,
            reason=request.reason.value,
            action=request.action.value,
        )
        payload: dict[str, object] = {
            "code": code.value,
            "account_ref": request.account_ref,
            "mode": self._binding.mode.value,
            "reason": request.reason.value,
            "action": request.action.value,
            **_target_ids(request),
        }
        try:
            self._audit.record("ORDER", "management_command.refused", payload=payload)
        except Exception as error:  # signalé ci-dessous, jamais silencieux ; le refus tient
            _log.error(
                "management_command_refusal_audit_failed",
                code=code.value,
                account_ref=request.account_ref,
                error_type=type(error).__name__,
            )
