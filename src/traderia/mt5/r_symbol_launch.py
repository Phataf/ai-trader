"""Lecture unique des caractéristiques d'exécution du compte de démo R : ``uv run --no-sync python -m
traderia.mt5.r_symbol_launch``.

Elle répond à une question avant tout ordre technique : comment R exécute-t-il ce symbole, avec quels volumes, à quelle
distance minimale d'un stop ? Le propriétaire la lance lui-même, par ``ops/windows/r-observation-launch.ps1``, jamais un
service ni une tâche planifiée. **Chaque lancement demande sa confirmation écrite du jour.**

Rien n'est écrit deux fois. Le rattachement, ses paliers et ses refus sont ceux de l'observation ; la porte du module
est celle de D12, réduite à six fonctions ; la configuration est lue comme pour B et C. Ce module n'ajoute que ceci :

- **le compte est R, et lui seul** : aucune option n'en nomme un autre ;
- **le symbole est celui déclaré pour R** (``config/demo/symbols.yaml``), après le constat du propriétaire. Non déclaré,
  inconnu, rendu sous un autre nom ou absent de l'écran : refus. Le programme n'ajoute jamais un symbole ;
- **six fonctions** (``MT5_FUNCTIONS``), dont deux ne servent qu'une fois : ``initialize`` et ``symbol_info``. Toute
  autre lève sans atteindre le module : ni ordre, ni essai d'ordre, ni prix, ni barre, ni position, ni historique ;
- **terminal et compte relus après la fiche** : un changement entre-temps la jette ;
- **aucune relance**. Un lancement qui a appelé MetaTrader (``mt5_called``) est consommé, même en échec.

Le rapport, un JSON sur la sortie standard, ne porte que le mode d'exécution, les volumes, la distance minimale d'un
stop et le niveau de gel (en points), les politiques de remplissage, les sens permis, les types d'ordres et les fins
d'ordre permis. Ni prix, ni montant, ni numéro de compte, ni serveur, ni solde. ``characteristics`` porte les valeurs
telles que rendues ; ``meaning`` nomme les cinq codes ; ``answers`` répond par oui, non ou inconnu aux quatre questions
d'un ordre limite. Ces réponses ne prouvent pas qu'XM accepterait cet ordre. Rien n'est deviné : un code absent
des tables s'écrit « inconnue » avec son nombre, une valeur illisible vaut ``null``, et ``complete`` est alors faux.
Code de sortie 0 si la fiche est lue, 1 sinon.

Ce rapport ne permet aucune entrée : le mode d'exécution se relit au démarrage du service et avant chaque entrée.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar, Final

from traderia.config import ConfigError
from traderia.config.symbols import EUR_USD, load_declared_symbols
from traderia.core.contracts import RateLimitPolicy
from traderia.core.contracts.enums import ExpirationMode, RequestCategory
from traderia.core.contracts.market import EXECUTION_MODE_BY_RAW, EXPIRATION_FLAGS, FILLING_FLAGS, decode_flags
from traderia.core.ports import Clock, SystemClock
from traderia.observability.logging import configure_logging

from .accounts import DemoAccountConfig
from .d12_launch import ForbiddenCallError, Gate, _plain, _raw_int
from .observation import Machine, Observation, ObservationStoppedError
from .observation_launch import (
    ACCOUNTS,
    COMPLIANCE,
    _configuration,
    _RefusedError,
    build_limiter,
    local_machine,
)
from .official import OfficialModuleUnavailableError, is_official_module, load_official_module
from .rate_limit import RateLimiter
from .read_lock import ReadLockRefusedError, held

__all__ = ["main"]

ACCOUNT_R: Final = "xm-demo-r"
"""Terminal des ordres techniques (même nom que ``ACCEPTANCE_ACCOUNT``, tenu par un essai)."""

MT5_FUNCTIONS: Final = ("initialize", "last_error", "terminal_info", "account_info", "symbol_info", "shutdown")
ONCE: Final = frozenset({"initialize", "symbol_info"})
FIELDS: Final = (
    "trade_exemode",
    "volume_min",
    "volume_max",
    "volume_step",
    "trade_stops_level",
    "trade_freeze_level",
    "filling_mode",
    "trade_mode",
    "order_mode",
    "expiration_mode",
)
TRADE_MODES: Final = {0: "DISABLED", 1: "LONG_ONLY", 2: "SHORT_ONLY", 3: "CLOSE_ONLY", 4: "FULL"}
"""``SYMBOL_TRADE_MODE`` : sens permis (constantes du paquet officiel)."""
ORDER_FLAGS: Final = (
    (1, "MARKET"),
    (2, "LIMIT"),
    (4, "STOP"),
    (8, "STOP_LIMIT"),
    (16, "SL"),
    (32, "TP"),
    (64, "CLOSE_BY"),
)
"""``SYMBOL_ORDER_MODE`` : drapeaux de la documentation de MQL5 (Symbol Properties). ``SL`` : un stop peut partir avec
l'ordre. Le paquet officiel ne les définit pas."""
NO_FLAG: Final = "aucun drapeau"
SCOPE: Final = (
    "faits du compte de démo R, lecture unique : ne vaut pour aucun autre compte, ne prouve aucune exécution et "
    "n'autorise aucun ordre"
)

type Report = dict[str, object]
type Checked = tuple[DemoAccountConfig, RateLimitPolicy, str]


def _forbidden(name: str) -> Callable[..., Any]:
    def call(*_args: object, **_kwargs: object) -> Any:
        raise ForbiddenCallError(name)

    return call


class RGate(Gate):
    """La porte de D12, réduite à ``MT5_FUNCTIONS`` ; une fonction de ``ONCE`` lève à son second appel."""

    __slots__ = ()

    def __getattr__(self, name: str) -> Callable[..., Any]:
        if name.startswith("__") or name in Gate.__slots__:
            raise AttributeError(name)
        if name not in MT5_FUNCTIONS:
            return _forbidden(name)
        call = super().__getattr__(name)

        def guarded(*args: Any, **kwargs: Any) -> Any:
            if name in ONCE and name in self.called:
                raise ForbiddenCallError(name)
            return call(*args, **kwargs)

        return guarded


class RObservation(Observation):
    """Le rattachement de l'observation, pour R seul, et une fiche de symbole. Aucun lot : sans référence d'historique,
    ``batch`` refuse."""

    ACCOUNTS: ClassVar[tuple[str, ...]] = (ACCOUNT_R,)

    def __init__(
        self,
        gate: RGate,
        config: DemoAccountConfig,
        limiter: RateLimiter,
        *,
        machine: Machine,
        clock: Clock,
        official: bool,
    ) -> None:
        super().__init__(gate, config, limiter, machine=machine, clock=clock, history_baseline=False, account=ACCOUNT_R)
        self._official = official  # la porte cache le module : la provenance se lit sur le module lui-même

    def _commitments_tier(self) -> None:
        """Ni positions ni ordres, comme D12 : ce palier ne fait aucun appel."""

    def characteristics(self, symbol: str) -> Report:
        self._require_not_stopped()
        return self._or_end(lambda: self._sheet(symbol))

    def _sheet(self, symbol: str) -> Report:
        if not self._open:
            raise ObservationStoppedError("NOT_OPEN")
        self._limiter.acquire(RequestCategory.INFO, None)
        info = self._market["symbol_info"](symbol)
        reason = _unusable(info, symbol)
        if reason is not None:
            raise ObservationStoppedError(reason, tier="symbole")
        found: Report = {field: _number(getattr(info, field, None)) for field in FIELDS}
        self._look(history=False)  # même terminal, même compte, trading algorithmique toujours coupé
        return found


def _unusable(info: object, symbol: str) -> str | None:
    if info is None:
        return "SYMBOL_UNKNOWN"
    if getattr(info, "name", None) != symbol:
        return "SYMBOL_OTHER_NAME"
    if getattr(info, "visible", None) is not True:
        return "SYMBOL_NOT_VISIBLE"
    return None


def _number(value: object) -> object:
    """Nombre tel que rendu ; ``None`` pour un booléen, un texte, un nombre non fini ou tout autre type."""
    plain = _plain(value)
    return None if isinstance(plain, bool | str) else plain


def _unknown(raw: object) -> str:
    return f"inconnue ({raw})"


def _named(raw: object, names: Mapping[int, str]) -> str | None:
    if raw is None:
        return None
    code = _raw_int(raw)
    return _unknown(raw) if code is None else names.get(code, _unknown(raw))


def _flags(raw: object, table: tuple[tuple[int, str], ...]) -> str | None:
    """Drapeaux nommés ; ceux que la table ne connaît pas sont comptés à part, jamais tus."""
    if raw is None:
        return None
    code = _raw_int(raw)
    if code is None or code < 0:
        return _unknown(raw)
    if code == 0:
        return NO_FLAG
    rest = code & ~sum(bit for bit, _ in table)
    return ", ".join([*decode_flags(code, table), *([_unknown(rest)] if rest else [])])


def _meaning(found: Report) -> Report:
    return {
        "trade_exemode": _named(found["trade_exemode"], EXECUTION_MODE_BY_RAW),
        "filling_mode": _flags(found["filling_mode"], FILLING_FLAGS),
        "trade_mode": _named(found["trade_mode"], TRADE_MODES),
        "order_mode": _flags(found["order_mode"], ORDER_FLAGS),
        "expiration_mode": _flags(found["expiration_mode"], EXPIRATION_FLAGS),
    }


def _holds(raw: object, table: tuple[tuple[int, str], ...], name: str) -> bool | None:
    """Ce drapeau est-il présent ? ``None`` : valeur illisible, ou zéro, que rend aussi un champ pas encore rempli."""
    code = _raw_int(raw)
    return None if code is None or code <= 0 else name in decode_flags(code, table)


def _answer(*conditions: bool | None) -> str:
    if False in conditions:
        return "non"
    return "inconnu" if None in conditions else "oui"


def _answers(found: Report) -> Report:
    """Un ordre limite, dans chaque sens ; un stop qui part avec un ordre ; une fin à une heure précise, tenue par le
    serveur. D'après les seuls réglages du symbole."""
    code = _raw_int(found["trade_mode"])
    side = None if code is None else TRADE_MODES.get(code)
    limit = _holds(found["order_mode"], ORDER_FLAGS, "LIMIT")
    return {
        "limit_buy": _answer(limit, None if side is None else side in {"LONG_ONLY", "FULL"}),
        "limit_sell": _answer(limit, None if side is None else side in {"SHORT_ONLY", "FULL"}),
        "stop_with_the_order": _answer(_holds(found["order_mode"], ORDER_FLAGS, "SL")),
        "end_at_an_exact_time": _answer(_holds(found["expiration_mode"], EXPIRATION_FLAGS, ExpirationMode.SPECIFIED)),
    }


def _checked(accounts: Path, compliance: Path) -> Checked:
    """Fichiers du poste, examinés avant le verrou : ce n'est pas une lecture MT5."""
    config, policy = _configuration(ACCOUNT_R, accounts, compliance)
    try:
        symbol = load_declared_symbols().name(ACCOUNT_R, EUR_USD)
    except ConfigError:
        raise _RefusedError("SYMBOLS_REFUSED") from None
    if symbol is None:
        raise _RefusedError("SYMBOL_NOT_DECLARED")
    return config, policy, symbol


def _clock() -> Clock:
    return SystemClock()


def _progress(observation: RObservation | None) -> Report:
    progress = None if observation is None else observation.progress
    return {
        "mt5_called": observation is not None and observation.called,
        "attached": progress is not None and progress.attached,
        "account_checked": progress is not None and progress.account_checked,
    }


def _refusal(*reasons: str) -> Report:
    """``data_origin`` nul : aucune donnée n'est rendue."""
    report: Report = {"result": "refus", "data_origin": None, "account": "compte de démo R", "scope": SCOPE}
    return report | {"palier": None, "reasons": list(reasons)}


def _read(checked: Checked) -> tuple[int, Report]:
    config, policy, symbol = checked
    observation: RObservation | None = None
    try:
        try:
            module = load_official_module()
        except OfficialModuleUnavailableError:
            raise _RefusedError("OFFICIAL_PACKAGE_UNAVAILABLE") from None
        observation = RObservation(
            RGate(module),
            config,
            build_limiter(policy),
            machine=local_machine(),
            clock=_clock(),
            official=is_official_module(module),
        )
        try:
            facts = observation.open()
            found = observation.characteristics(symbol)
        finally:
            observation.close()
    except (_RefusedError, ObservationStoppedError) as stopped:
        report = _refusal(*stopped.reasons)
        if isinstance(stopped, ObservationStoppedError):
            report["palier"] = stopped.tier
            if stopped.initialize_failed:  # entier brut ou null, jamais interprété ici
                report["attach_error_code"] = stopped.attach_error_code
        return 1, report | _progress(observation)
    return 0, {
        "result": "lu",
        "data_origin": facts.data_origin.value,
        "account": "compte de démo R",
        "scope": SCOPE,
        "symbol": symbol,
        "characteristics": found,
        "meaning": _meaning(found),
        "answers": _answers(found),
        "complete": None not in found.values(),
    } | _progress(observation)


def _locked(accounts: Path, compliance: Path) -> tuple[int, Report]:
    """La lecture sous le verrou des lectures ; un refus du verrou ne lit rien."""
    try:
        checked = _checked(accounts, compliance)
        with held():
            return _read(checked)
    except _RefusedError as refused:
        report = _refusal(*refused.reasons)
    except ReadLockRefusedError as refused:
        report = _refusal(refused.reason)
    return 1, report | _progress(None)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m traderia.mt5.r_symbol_launch",
        allow_abbrev=False,
        description="Caractéristiques d'exécution du compte de démo R : lecture seule, aucun ordre, aucun prix.",
    )
    parser.add_argument("--accounts", type=Path, default=ACCOUNTS, help="comptes de démo (sans secret)")
    parser.add_argument("--compliance", type=Path, default=COMPLIANCE, help="débits du Compliance Engine")
    arguments = parser.parse_args(argv)
    code, report = _locked(arguments.accounts, arguments.compliance)
    sys.stdout.write(json.dumps(report, ensure_ascii=True, indent=2, allow_nan=False) + "\n")
    return code


def run() -> int:
    """Point d'entrée de ``python -m`` : les journaux vont sur la sortie d'erreur, en JSON filtré."""
    configure_logging(service="r-symbol", level="WARNING")
    return main()


if __name__ == "__main__":
    raise SystemExit(run())
