"""Mettre à jour le registre virtuel : lire, calculer, enregistrer. Le jugement et la mise à jour sans intention
passent tous les deux par ici ; aucun autre code ne calcule un état.

- **Un verrou de perte ou un plus haut vu ne dépend d'aucune écriture.** Il est gardé en mémoire dès le calcul et entre
  dans tous les suivants. Tant que le registre ne porte pas ce verrou, rien n'est jugé (``LOSS_LOCK_UNWRITTEN``).
- **Deux écrivains, sans réservation.** Le second est refusé aussitôt, relit le registre une fois et recalcule sur la
  même lecture du courtier. Un second refus arrête, sans boucle. Le verrou interne ne protège que la mémoire : il n'est
  jamais tenu pendant une lecture ni une écriture, et aucune sortie ne le prend.

Limites. Un seul ``RegisterKeeper`` par processus, partagé : la mémoire d'un autre ne se voit pas. Si le processus
s'arrête avant l'écriture, le verrou vu est perdu. Un creux n'est vu que si son état a pu être calculé : ni entre deux
lectures, ni quand une lecture est refusée, ni quand une lecture plus récente est déjà enregistrée.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Lock
from typing import Final

from traderia.control.risk.assemble import LedgerReading, RiskAssemblyLimits
from traderia.control.risk.engine import RiskInputCode
from traderia.control_service.gathering import need, read
from traderia.control_service.ledger import LedgerFacts, LedgerStep, Seen, ledger_step
from traderia.control_service.outcomes import JudgementStoppedError, NotJudgedCode, ReadPiece
from traderia.control_service.ports import RegisterConflictError, RegisterPort
from traderia.core.contracts import Mandate, MandateLedgerState
from traderia.core.ports import Clock
from traderia.cycles.schedule import CycleCalendar
from traderia.observability.logging import get_logger

_log = get_logger(__name__)
N = NotJudgedCode
ATTEMPTS: Final = 2  # la seconde après une relecture du registre

type Key = tuple[str, str]  # compte, mandat
type Refusal = Callable[[datetime], str | None]
"""Pourquoi la lecture du compte n'est pas utilisable à cet instant ; ``None`` si elle l'est."""
type Marks = Callable[[Mandate, MandateLedgerState], object]
"""Ce dont tout changement entre deux états s'écrit aussitôt, pour qui relit ensuite les états."""


@dataclass(frozen=True, slots=True)
class RegisterUpdate:
    reading: LedgerReading
    written: bool


class RegisterKeeper:
    def __init__(
        self,
        *,
        port: RegisterPort,
        clock: Clock,
        calendar: CycleCalendar,
        limits: RiskAssemblyLimits,
        marks: Marks | None = None,
    ) -> None:
        self._port = port
        self._clock = clock
        self._calendar = calendar
        self.limits = limits
        self._marks = marks
        self._seen: dict[Key, Seen] = {}
        self._carried: set[Key] = set()  # verrous de perte que le registre porte
        self._memory = Lock()

    def update(self, facts: LedgerFacts, *, refusal: Refusal, rewrite_after: timedelta | None) -> RegisterUpdate:
        """``rewrite_after`` : âge du dernier état à partir duquel il est réécrit sans nouveauté ; ``None`` : à chaque
        nouvelle lecture."""
        key = (facts.account.account_ref, facts.mandate.mandate_id)
        try:
            for attempt in range(1, ATTEMPTS + 1):
                try:
                    return self._update(key, facts, refusal, rewrite_after)
                except RegisterConflictError as error:
                    _log.info("register_conflict", account_ref=key[0], mandate_id=key[1], attempt=attempt)
                    conflict = error
            raise JudgementStoppedError(N.REGISTER_CONFLICT) from conflict
        except JudgementStoppedError as stop:
            if not self.lock_unwritten(*key):
                raise
            _log.error(
                "loss_lock_unwritten",
                account_ref=key[0],
                mandate_id=key[1],
                code=stop.code.value,
                cause=None if stop.cause is None else stop.cause.value,
            )
            raise JudgementStoppedError(N.LOSS_LOCK_UNWRITTEN, stop.code) from stop

    def lock_unwritten(self, account_ref: str, mandate_id: str) -> bool:
        """Un verrou de perte a été vu, et le registre relu ne le porte pas encore."""
        with self._memory:
            return self._locked((account_ref, mandate_id)) and (account_ref, mandate_id) not in self._carried

    def lock_seen(self, account_ref: str, mandate_id: str) -> bool:
        """Un verrou de perte a été vu, inscrit ou non."""
        with self._memory:
            return self._locked((account_ref, mandate_id))

    def _update(
        self, key: Key, facts: LedgerFacts, refusal: Refusal, rewrite_after: timedelta | None
    ) -> RegisterUpdate:
        register = need(read(ReadPiece.REGISTER, lambda: self._port.register(*key)), ReadPiece.REGISTER)
        last = register.last_state
        if last is not None and last.entries_locked_by_loss_budget:
            self._carry(key)
        now = self._clock.now()
        refused = refusal(now)
        if refused is not None:  # avant toute écriture
            raise JudgementStoppedError(N.RISK_INPUT_UNKNOWN, RiskInputCode(f"POSITIONS_{refused}"))
        step = ledger_step(facts, register, seen=self._known(key), now=now, calendar=self._calendar, limits=self.limits)
        state = step.reading.state
        self._remember(key, state)
        written = _must_write(step, last, rewrite_after) or self._marked(facts.mandate, state, last)
        if written:
            self._record(step, last)
        if state.entries_locked_by_loss_budget:
            self._carry(key)
        return RegisterUpdate(step.reading, written)

    def _marked(self, mandate: Mandate, state: MandateLedgerState, last: MandateLedgerState | None) -> bool:
        if self._marks is None or last is None:
            return False
        return self._marks(mandate, state) != self._marks(mandate, last)

    def _record(self, step: LedgerStep, last: MandateLedgerState | None) -> None:
        try:
            self._port.record(step.added, step.reading.state, after=None if last is None else last.as_of)
        except RegisterConflictError:
            raise
        except Exception as error:  # écrit ou non : la prochaine lecture du registre le dira
            _log.error("register_write_failed", error_type=type(error).__name__)
            raise JudgementStoppedError(N.REGISTER_WRITE_FAILED) from error

    # --- mémoire ----------------------------------------------------------------------------------------------------

    def _known(self, key: Key) -> Seen:
        with self._memory:
            return self._seen.get(key, Seen())

    def _remember(self, key: Key, state: MandateLedgerState) -> None:
        with self._memory:
            self._seen[key] = self._seen.get(key, Seen()).with_state(state)

    def _carry(self, key: Key) -> None:
        with self._memory:
            self._carried.add(key)

    def _locked(self, key: Key) -> bool:
        return self._seen.get(key, Seen()).exhausted_at is not None


def _must_write(step: LedgerStep, last: MandateLedgerState | None, rewrite_after: timedelta | None) -> bool:
    state = step.reading.state
    if step.added or last is None:
        return True
    if (state.peak_performance_equity, state.loss_budget_exhausted_at) != (
        last.peak_performance_equity,
        last.loss_budget_exhausted_at,
    ):
        return True
    age = state.as_of - last.as_of
    return age > timedelta(0) if rewrite_after is None else age >= rewrite_after
