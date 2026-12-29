"""Le prix d'un symbole pour le service XM : lu à un seul endroit. Son absence ne retient jamais une sortie (ADR 0058,
§ 8).

Deux pièces :

- ``GuardedPrices`` est la seule à demander un prix au terminal. Les sorties, les entrées et la sonde de l'heure passent
  par elle ;
- ``XmPrices`` lit pour une demande : elle rend un prix, daté ou non, ou dit qu'il n'y en a pas. Une fermeture part
  alors au prix de la position (``mt5.prepare``, ``close_at_last_price``) ; une entrée est refusée.

**Pas de prix, ou panne ?** Un symbole sans prix, un prix ou une heure impossibles, un prix que le contrat refuse, un
refus permanent du terminal ou un quota occupé valent « pas de prix ». Toute autre erreur remonte : rien ne part, et la
boucle la traite.

**Combien de temps se taire, et quand le dire au propriétaire** : ``control_service.xm_prices_watch``. Une lecture qui
fait tomber la session y commence une pause ; chaque prix manqué s'y compte. Un quota occupé ne compte pas : rien n'a
été demandé.

**Le quota.** La lecture se fait dans un bloc bref (``QuotaPatience.brief``), et elle seule : sans lui, la boucle
dormirait jusqu'à une minute avant une fermeture. Deux blocs ne s'emboîtent pas.

**Le prix qu'on vient de lire** (``just_read``) ne sert qu'aux faits d'une entrée : le même prix ne se demande qu'une
fois par seconde, et l'attente retiendrait une fermeture. Une fermeture et un envoi lisent toujours (``last_tick``).

Hypothèse H-XM-NO-PRICE-CODE (``docs/runbook/xm-facts.md``) : le code que rend XM quand un prix manque n'est pas connu.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from datetime import timedelta
from typing import Protocol

from pydantic import ValidationError

from traderia.control_service.xm_prices_watch import MissingPrices, PricePausedError, PricePauses, require_usable
from traderia.core.contracts import DataOrigin
from traderia.core.ports import BrokerSymbolError, BrokerTick
from traderia.mt5.errors import ErrorKind, Mt5Error
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.mt5.undated_prices import PriceSource, ReadPrice


class Reader(Protocol):
    """``mt5.undated_prices.PriceReader``."""

    def read(self, symbol: str) -> ReadPrice: ...


class GuardedPrices:
    """Un ``PriceSource`` : il se donne au ``PriceReader`` et à la sonde de l'heure à la place du courtier."""

    def __init__(
        self,
        source: PriceSource,
        *,
        account_ref: str,
        brief: Callable[[], AbstractContextManager[None]],
        monotonic: Callable[[], float],
    ) -> None:
        self._source = source
        self._brief = brief
        self._pauses = PricePauses(account_ref=account_ref, monotonic=monotonic)
        self._monotonic = monotonic
        self._hours: dict[str, int] = {}  # par symbole, l'heure brute du dernier prix lu
        self._just: dict[str, tuple[float, BrokerTick]] = {}  # par symbole, l'instant d'avant la lecture et le prix

    @property
    def data_origin(self) -> DataOrigin:
        return self._source.data_origin

    def last_tick(self, symbol: str) -> BrokerTick:
        self._just.pop(symbol, None)
        self._pauses.require_open(symbol)
        began = self._monotonic()
        try:
            with self._brief():
                tick = self._source.last_tick(symbol)
        except Mt5Error as error:
            if error.kind is ErrorKind.TRANSIENT:
                self._pauses.begin(symbol, error.code)
            raise
        require_usable(tick)
        self._hours[symbol] = tick.time_msc
        self._just[symbol] = (began, tick)
        return tick

    def just_read(self, symbol: str, within: timedelta) -> BrokerTick | None:
        """Le dernier prix, s'il a été lu depuis moins de ``within``. N'interroge pas le terminal."""
        if symbol not in self._just or self._pauses.paused(symbol):
            return None
        began, tick = self._just[symbol]
        return tick if self._monotonic() - began < within.total_seconds() else None

    def forget_prices(self) -> None:
        """La session a été renouvelée : aucun prix lu avant ne se reprend."""
        self._just.clear()

    @property
    def newest_msc(self) -> int | None:
        """L'heure brute du plus récent prix lu, pour la photographie du compte ; ``None`` si aucun. N'interroge pas le
        terminal. Chaque symbole ne garde que son dernier prix : une heure fausse part au prochain prix lu du même
        symbole. S'il n'est plus lu, elle reste jusqu'au redémarrage."""
        return max(self._hours.values(), default=None)

    def paused(self, symbol: str) -> bool:
        """À demander avant toute entrée sur ce symbole. N'interroge pas le terminal."""
        return self._pauses.paused(symbol)


class XmPrices:
    """``reader`` lit par un ``GuardedPrices``, jamais par le courtier."""

    def __init__(
        self,
        reader: Reader,
        *,
        account_ref: str,
        market_closed: Callable[[str], bool],
        monotonic: Callable[[], float],
    ) -> None:
        """``market_closed`` : ce symbole ne cote pas en ce moment, **à coup sûr** ; au moindre doute, ``False``."""
        self._reader = reader
        self._missing = MissingPrices(account_ref=account_ref, market_closed=market_closed, monotonic=monotonic)

    def read(self, symbol: str) -> ReadPrice:
        """``ReadPrice()``, sans prix daté ni prix sans heure : le symbole n'a pas de prix en ce moment."""
        try:
            price = self._reader.read(symbol)
        except QuotaBusyError:  # rien n'a été demandé : ni un prix, ni son absence
            return ReadPrice()
        except PricePausedError as paused:
            self._missing.missed(symbol, every_paused=paused.every)
            return ReadPrice()
        except BrokerSymbolError:
            self._missing.missed(symbol)
            return ReadPrice()
        except Mt5Error as error:
            self._missing.missed(symbol)
            if error.kind is ErrorKind.PERMANENT:
                return ReadPrice()
            raise
        except ValidationError:  # le contrat refuse ce prix : jamais une panne qui retiendrait une sortie
            self._missing.refused_by_the_contract(symbol)
            return ReadPrice()
        self._missing.read(symbol)
        return price


__all__ = ["GuardedPrices", "XmPrices"]
