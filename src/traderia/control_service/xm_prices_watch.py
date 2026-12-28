"""Les règles du prix d'un symbole pour le service XM : quand ne plus le demander, et quand le dire (ADR 0058, § 8).

Aucun prix ne se lit ici, et aucune erreur du connecteur n'y entre : ``runtime.xm_prices`` les traduit d'abord.

**La pause de prix.** Une erreur passagère fait tenir la session pour perdue. Si XM en rendait une à chaque prix qui
manque, chaque lecture coûterait une reconnexion : aucune fermeture ne partirait, et la limite des reconnexions
arrêterait tout le compte. Après une telle erreur, personne ne lit plus ce prix pendant ``PRICE_PAUSE_SECONDS`` : une
coupure au plus par symbole et par pause. **Au deuxième symbole en pause, tous les prix le sont** : sinon, cinq symboles
épuiseraient à eux seuls les cinq reconnexions permises. Les sorties partent, seules des entrées attendent. Un
redémarrage oublie les pauses : il coûte au plus deux coupures de plus.

**Ce qui se dit au propriétaire.** Un prix manqué est ordinaire : il s'écrit, sans alerte. ``xm_prices.lasting`` est
critique : ce symbole n'a aucun prix lisible depuis ``LASTING_SECONDS``, ou plus aucun prix ne se lit. Elle se répète
toutes les cinq minutes. ``xm_prices.back`` en dit la fin : un prix a été **relu** ; une pause qui expire n'en est pas
une. Un marché fermé à coup sûr ne compte pas. Si ce prix n'a pas été demandé pendant ce même temps, le compte repart :
un seul échec, puis des heures sans demande, ne sont pas une durée.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.core.ports import BrokerError, BrokerSymbolError, BrokerTick
from traderia.observability.logging import get_logger

PRICE_PAUSE_SECONDS: Final = 600  # cinq reconnexions sont permises par dix minutes (``config/compliance.yaml``)
PAUSES_FOR_ALL: Final = 2  # à partir de deux symboles en pause, plus aucun prix ne se lit
LASTING_SECONDS: Final = 600  # sans aucun prix lisible, sur un marché ouvert : le propriétaire doit le savoir

_log = get_logger(__name__)


class PricePausedError(BrokerError):
    """Le prix de ce symbole n'a pas été demandé : une lecture a fait tomber la session il y a peu. ``every`` : plus
    aucun prix ne se lit."""

    def __init__(self, *, every: bool) -> None:
        super().__init__("prix en pause : une lecture a fait tomber la session")
        self.every = every


def require_usable(tick: BrokerTick) -> None:
    """Un prix impossible n'est pas un prix : ``BrokerSymbolError``, comme pour un symbole qui n'en a pas."""
    finite = tick.bid.is_finite() and tick.ask.is_finite()
    if not finite or tick.time_msc <= 0 or tick.bid <= 0 or tick.ask < tick.bid:
        raise BrokerSymbolError("prix impossible : sans heure, nul, négatif, non fini ou croisé")


class PricePauses:
    """Un seul fil. ``monotonic`` : une horloge sans recul."""

    def __init__(self, *, account_ref: str, monotonic: Callable[[], float]) -> None:
        self._ref = account_ref
        self._monotonic = monotonic
        self._pauses: dict[str, float] = {}  # par symbole, l'instant de l'échec

    def paused(self, symbol: str) -> bool:
        """À demander avant toute entrée sur ce symbole."""
        self._end_the_old_ones()
        return symbol in self._pauses or self._every()

    def require_open(self, symbol: str) -> None:
        """À appeler avant chaque lecture d'un prix ; ``PricePausedError`` : ne pas lire."""
        if self.paused(symbol):
            raise PricePausedError(every=self._every())

    def begin(self, symbol: str, code: int) -> None:
        """Cette lecture vient de faire tomber la session. La pause se compte depuis l'échec, pas depuis la demande."""
        self._pauses[symbol] = self._monotonic()
        _log.warning(
            "price_pause.started",
            account_ref=self._ref,
            symbol=symbol,
            all_symbols=self._every(),
            pause_seconds=PRICE_PAUSE_SECONDS,
            code=code,
        )

    def _every(self) -> bool:
        return len(self._pauses) >= PAUSES_FOR_ALL

    def _end_the_old_ones(self) -> None:
        now = self._monotonic()
        for symbol, since in list(self._pauses.items()):
            if now - since >= PRICE_PAUSE_SECONDS:
                del self._pauses[symbol]
                _log.info("price_pause.ended", account_ref=self._ref, symbol=symbol, waited_seconds=int(now - since))


class MissingPrices:
    """Depuis quand un prix demandé manque, et faut-il le dire. Un seul fil."""

    def __init__(
        self, *, account_ref: str, market_closed: Callable[[str], bool], monotonic: Callable[[], float]
    ) -> None:
        """``market_closed`` : ce symbole ne cote pas en ce moment, **à coup sûr** ; au moindre doute, ``False``."""
        self._ref = account_ref
        self._market_closed = market_closed
        self._monotonic = monotonic
        self._alerts = RepeatedAlerts(monotonic)
        self._missing: dict[str, tuple[float, float]] = {}  # par symbole : premier et dernier échec de la suite

    def read(self, symbol: str) -> None:
        """Un prix a été lu."""
        self._missing.pop(symbol, None)
        self._alerts.over(_unusable(symbol))
        if self._alerts.over(_lasting(symbol)):
            _log.warning("xm_prices.back", account_ref=self._ref, symbol=symbol)

    def refused_by_the_contract(self, symbol: str) -> None:
        """Un prix lu, mais que le contrat refuse : il manque aussi."""
        if self._alerts.due(_unusable(symbol)):
            _log.warning("xm_prices.unusable", account_ref=self._ref, symbol=symbol)
        self.missed(symbol)

    def missed(self, symbol: str, *, every_paused: bool = False) -> None:
        """Un prix demandé et pas lu. ``every_paused`` : plus aucun prix ne se lit, ce qui se dit aussitôt. Marché
        fermé : le compte repart à l'ouverture."""
        if self._market_closed(symbol):
            self._missing.pop(symbol, None)
            return
        now = self._monotonic()
        first, last = self._missing.get(symbol, (now, now))
        if now - last >= LASTING_SECONDS:
            first = now
        self._missing[symbol] = (first, now)
        waited = now - first
        if (every_paused or waited >= LASTING_SECONDS) and self._alerts.due(_lasting(symbol)):
            _log.critical("xm_prices.lasting", account_ref=self._ref, symbol=symbol, waited_seconds=int(waited))


def _lasting(symbol: str) -> str:
    return f"xm_prices.lasting {symbol}"


def _unusable(symbol: str) -> str:
    return f"xm_prices.unusable {symbol}"


__all__ = [
    "LASTING_SECONDS",
    "PAUSES_FOR_ALL",
    "PRICE_PAUSE_SECONDS",
    "MissingPrices",
    "PricePausedError",
    "PricePauses",
    "require_usable",
]
