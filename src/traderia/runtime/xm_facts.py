"""Les faits du courtier pour juger une entrée XM (ADR 0058, § 5 et 8).

La passe est celle de la simulation (``BrokerFactsReader``) : même ordre, mêmes conversions. Cinq choses s'ajoutent.

- **Elle lit par ``AccountReads``** : aucun ordre à portée, et le compte est toujours celui déclaré.
- **Une lecture faite pour l'entrée seule ne coûte pas la session** (``entry_reads``) : ratée, c'est un fait manquant,
  et la fermeture due part sans attendre une reconnexion.
- **La passe finit par relire le compte** (``attest``). Dans le bloc ci-dessus, plus rien ne juge le terminal. Session
  perdue ou renouvelée, autre compte : aucun fait n'est rendu, même si tous ont été lus.
- **Aucune lecture n'échappe à ``Interruptions``**, fonctions reçues comprises. ``BrokerFactsReader`` et le juge
  rattrapent les erreurs : une base ou un terminal perdus passeraient pour un simple fait manquant.
- **Tout se lit avant de réclamer l'intention** (``prepare``). Une intention réclamée a toujours une issue écrite : un
  quota occupé la ferait perdre. Elle attend donc dans la file. Le juge ne reçoit que ces faits-là, une seule fois. Pas
  prêts, il n'en reçoit aucun (``FactsNotReadyError``) : il n'exige pas toutes les marges, et une partie des faits
  pourrait lui suffire.

**Pourquoi des faits lus d'avance.** Une lecture ordinaire laisse deux places aux sorties : chacune attend donc environ
0,3 seconde. Avec les caractéristiques et les deux marges de chaque symbole, la passe dépasserait le bloc bref, et
aucune entrée ne serait jugée. Ces faits se lisent donc un symbole par passage, seulement quand une intention attend, et
gardent l'heure d'avant leur lecture : le juge refuse les trop vieux. ``control_service.xm_symbol_turns`` dit lequel
relire. Une session renouvelée les efface.

**Limites.** Un compte changé puis revenu dans la même session ne se verrait pas sur un fait lu d'avance. Si le levier
baisse, la marge reste trop basse tant que ce fait est permis. Plusieurs intentions publiées ensemble se jugent l'une
après l'autre, chacune sur sa propre passe, car la première change l'exposition : dans une rafale, les dernières
finissent refusées.

L'envoi ne reprend rien d'ici : il relit le prix, les caractéristiques et le mode d'exécution.

Le bloc bref ne raccourcit pas une lecture longue : l'historique du compte se relit en entier. Sa durée se mesure en
démo, et une fenêtre plus courte est due avant le premier ordre XM.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Protocol

from traderia.control_service.ports import BrokerFacts
from traderia.control_service.xm_entry_wait import Prepared
from traderia.control_service.xm_symbol_turns import SymbolTurns
from traderia.core.contracts import TradingMode
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import BrokerError, BrokerTick, Clock
from traderia.mt5.account_reads import AccountReads
from traderia.mt5.errors import ErrorKind, Mt5Error
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.mt5.timestamps import TimestampNormalizer
from traderia.mt5.translate import CommandResolver
from traderia.observability.logging import get_logger

from .broker import BrokerFactsReader, OtherAccountsProvider, ServerClockProvider, SymbolReading
from .xm_interruptions import Interruptions

_log = get_logger(__name__)


class FactsNotReadyError(BrokerError):
    """Le juge demande des faits que ``prepare`` n'a pas donnés pour ce compte et ce symbole."""


class Prices(Protocol):
    """``GuardedPrices`` : la seule porte vers un prix."""

    def last_tick(self, symbol: str) -> BrokerTick: ...

    def just_read(self, symbol: str, within: timedelta) -> BrokerTick | None: ...

    def forget_prices(self) -> None: ...


class _NotedReads:
    """``FactsSource`` : les lectures vérifiées du compte, chacune entourée. ``busy`` : le quota en a refusé une.
    ``stopped`` : le terminal a échoué, et le bloc des lectures d'une entrée est arrêté."""

    def __init__(self, reads: AccountReads, prices: Prices, watch: Interruptions) -> None:
        self.busy: bool = False
        self.stopped: bool = False

        def noted[**P, T](call: Callable[P, T]) -> Callable[P, T]:
            watched = watch.noted(call)

            def run(*args: P.args, **kwargs: P.kwargs) -> T:
                try:
                    return watched(*args, **kwargs)
                except QuotaBusyError:
                    self.busy = True
                    raise
                except Mt5Error as error:
                    self.stopped = self.stopped or error.kind is ErrorKind.TRANSIENT
                    raise

            return run

        self.data_origin: DataOrigin = reads.data_origin
        self.open_orders = noted(reads.open_orders)
        self.account_info = noted(reads.account_info)
        self.terminal_info = noted(reads.terminal_info)
        self.positions = noted(reads.positions)
        self.history_deals = noted(reads.history_deals)
        self.symbol_info = noted(reads.symbol_info)
        self.last_tick = noted(prices.last_tick)
        self.calc_margin = noted(reads.calc_margin)
        self.attest = noted(reads.attest)

    def begin(self) -> None:
        self.busy = self.stopped = False


@dataclass(frozen=True, slots=True)
class _Ready:
    """Les faits lus avant de réclamer l'intention."""

    asked: tuple[str, str | None]  # compte, symbole
    epoch: int
    facts: BrokerFacts


class XmFacts:
    """``BrokerFactsPort`` pour le juge d'une entrée, et lui seul. Un seul fil : celui du connecteur."""

    def __init__(
        self,
        reads: AccountReads,
        *,
        watch: Interruptions,
        brief: Callable[[], AbstractContextManager[None]],
        entry_reads: Callable[[], AbstractContextManager[None]],
        prices: Prices,
        price_interval: timedelta,
        turns: SymbolTurns,
        held: Callable[[], frozenset[str]],
        clock: Clock,
        normalizer: TimestampNormalizer,
        resolve_command: CommandResolver,
        guardian_magic: int | None,
        server_clock: ServerClockProvider | None,
        other_accounts: OtherAccountsProvider | None,
    ) -> None:
        """``watch`` : celui de la file des intentions, jamais un autre. ``brief`` : un bloc bref où ``prices`` n'en
        ouvre pas un second. ``entry_reads`` : ``Mt5Broker.entry_reads``, donné à part, car ``AccountReads`` n'offre que
        des lectures. ``price_interval`` : l'écart imposé entre deux lectures d'un même prix. ``held`` : les symboles
        des positions et des ordres vus par la boucle. ``server_clock`` rend un échantillon gardé en mémoire : elle
        n'ouvre aucun bloc et ne lit pas le terminal. Les autres : comme ``BrokerFactsReader``."""
        self._reads = reads
        self._source = _NotedReads(reads, prices, watch)
        self._cut = watch.cut
        self._brief, self._entry_reads = brief, entry_reads
        self._prices, self._price_interval = prices, price_interval
        self._turns, self._held, self._clock = turns, held, clock
        self._epoch = 0
        self._kept: dict[str, SymbolReading] = {}  # vaut tant que ``turns`` le dit assez jeune
        self._met: frozenset[str] = frozenset()  # les symboles vus par la passe
        self._ready: _Ready | None = None
        self._reader = BrokerFactsReader(
            account_ref=reads.account_ref,
            broker=self._source,
            clock=clock,
            mode=TradingMode.DEMO,
            normalizer=normalizer,
            resolve_command=watch.noted(resolve_command),
            guardian_magic=guardian_magic,
            server_clock=None if server_clock is None else watch.noted(server_clock),
            other_accounts=None if other_accounts is None else watch.noted(other_accounts),
            entry_reads=entry_reads,
            known=self._known,
        )

    # --- avant de réclamer une intention

    def prepare(self, symbol: str) -> Prepared:
        """Lit ce qu'il faut pour juger une intention sur ce symbole, sans la réclamer. À faire à chaque passage où elle
        attend, dans le même appel d'``Interruptions`` que le jugement."""
        self._ready = None
        account_ref, epoch = self._reads.account_ref, self._session()
        wanted = self._held() | {symbol}
        if not self._turns.room(wanted):
            return self._too_many(wanted)
        late = self._turns.due(wanted)
        if late is not None:
            return self._read_again(late)
        facts = self._pass(account_ref, symbol, epoch)
        if facts is None:
            return Prepared.QUOTA_BUSY
        if not self._turns.room(self._met):
            return self._too_many(self._met)
        if self._turns.due(self._met, passed=True) is not None:
            return Prepared.READING
        self._ready = _Ready((account_ref, symbol), epoch, facts)
        return Prepared.READY

    def drop(self) -> None:
        """L'étape est finie, jugée ou non : ces faits ne servent à aucune autre intention."""
        self._ready = None

    def kept(self, symbol: str) -> SymbolReading | None:
        """Lu d'avance dans cette session, et assez jeune. Pour le refus selon le mode d'exécution, avant de juger ;
        jamais pour un envoi. N'interroge pas le terminal."""
        same = self._reads.session_epoch == self._epoch
        return self._kept.get(symbol) if same and self._turns.fresh(symbol) else None

    # --- pendant le jugement

    def broker_facts(self, account_ref: str, symbol: str | None, others: frozenset[str]) -> BrokerFacts:
        """N'interroge pas le terminal. Une session perdue ou renouvelée depuis ``prepare`` lève et se note."""
        ready, self._ready = self._ready, None
        if ready is None or ready.asked != (account_ref, symbol):
            raise FactsNotReadyError("faits du courtier pas prêts : aucun n'est donné")
        if self._reads.session_epoch != ready.epoch:
            self._source.attest(ready.epoch)
        return replace(ready.facts, other_accounts=self._reader.read_others(others))

    # --- lectures

    def _session(self) -> int:
        """Le numéro de la session, pris avant toute lecture. Sans session, refuse sans rien demander au terminal."""
        epoch = self._reads.session_epoch
        if not epoch:
            self._source.attest(epoch)
        if epoch != self._epoch:
            self._turns.forget()
            self._prices.forget_prices()
            self._epoch = epoch
        return epoch

    def _too_many(self, symbols: frozenset[str]) -> Prepared:
        _log.error("xm_facts.too_many_symbols", account_ref=self._reads.account_ref, symbols=len(symbols))
        return Prepared.TOO_MANY_SYMBOLS

    def _pass(self, account_ref: str, symbol: str, epoch: int) -> BrokerFacts | None:
        """``None`` : le quota a refusé une lecture. Ce n'est pas un fait manquant."""
        self._source.begin()
        self._met = frozenset()
        try:
            with self._brief():
                facts = self._reader.broker_facts(account_ref, symbol, frozenset())
                if self._source.busy:
                    return None
                self._source.attest(epoch)
        except QuotaBusyError:
            return None
        return facts

    def _read_again(self, symbol: str) -> Prepared:
        """Le prix, les caractéristiques, puis la marge d'un lot à ce prix. Tout ou rien : une lecture ratée ne garde
        ni la nouvelle, ni l'ancienne. Coupée par le terminal ou la base, elle n'est pas un échec du symbole : elle se
        refait dès la reprise, même si la session garde son numéro."""
        self._turns.begin(symbol)
        self._source.begin()
        at = self._clock.now()
        try:
            with self._brief(), self._entry_reads():
                tick = self._price(symbol)
                seen = None if tick is None else self._reader.read_symbol(symbol, tick, at)
        finally:  # une base perdue sort d'ici par son erreur
            unfinished = self._source.busy or self._cut()
            if unfinished:
                self._turns.put_off(symbol)
        if unfinished:
            return Prepared.QUOTA_BUSY if self._source.busy else Prepared.READING
        if seen is not None and seen.spec is not None and seen.margins is not None:
            self._kept[symbol] = seen
            self._turns.done(symbol)
        return Prepared.READING

    def _known(self, symbol: str) -> SymbolReading:
        """Pour la passe : ce qui a été lu d'avance, au prix de maintenant."""
        self._met |= {symbol}
        tick, kept = self._price(symbol), self.kept(symbol)
        if kept is None:
            return SymbolReading(at=self._clock.now(), spec=None, tick=tick, margins=None)
        return replace(kept, tick=tick)

    def _price(self, symbol: str) -> BrokerTick | None:
        """Rien si le bloc est arrêté : le demander mettrait ce symbole en pause, sans que le terminal ait répondu."""
        if self._source.stopped:
            return None
        return self._prices.just_read(symbol, self._price_interval) or self._reader.read_tick(symbol)


__all__ = ["FactsNotReadyError", "Prepared", "Prices", "XmFacts"]
