"""Paramètres d'instrument tirés du rapport d'une lecture HISTO-XM (``docs/lab/backtest.md``, § 6).

Le rapport donne les caractéristiques du symbole, telles que ``symbol_info`` les a rendues, et cite le manifeste par son
empreinte. Le manifeste, le même que celui de l'import, donne le compte et la source de prix. Rien n'est complété : un
champ absent, ``null``, d'un autre type ou hors bornes est refusé par son nom, jamais remplacé.

Le rapport ne donne **ni la marge, ni la commission, ni le plancher de spread, ni la minute du passage des swaps** : ces
quatre coûts viennent de ``MeasuredXmCosts``, qui refuse un coût non mesuré. ``margin_initial`` et la colonne ``spread``
des barres n'y suppléent pas. La voie exploratoire à coûts déclarés lit les mêmes caractéristiques
(``read_characteristics``) et leur ajoute des coûts tous déclarés (``instruments.from_declared_costs``).
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final

from traderia.core.contracts import DataOrigin

from .errors import InstrumentParametersError
from .instruments import (
    InstrumentParameters,
    MeasuredXmCosts,
    Sourced,
    XmCharacteristics,
    bid_source,
    from_characteristics,
)

REQUIRED_CHARACTERISTICS: Final = (
    "digits",
    "point",
    "trade_tick_size",
    "trade_tick_value",
    "trade_contract_size",
    "volume_min",
    "volume_max",
    "volume_step",
    "trade_stops_level",
    "swap_mode",
    "swap_long",
    "swap_short",
    "swap_rollover3days",
)
_POSITIVE: Final = (
    "point",
    "trade_tick_size",
    "trade_tick_value",
    "trade_contract_size",
    "volume_min",
    "volume_max",
    "volume_step",
)
_WHOLE_BOUNDS: Final = {
    "digits": (0, 10),
    "trade_stops_level": (0, 1_000_000),
    "swap_mode": (0, 100),
    "swap_rollover3days": (0, 6),
}
_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_LAST_MILLISECOND: Final = 253_402_300_799_999  # 9999-12-31 : au-delà, aucune date


def _read(path: Path, what: str) -> tuple[dict[str, Any], str]:
    try:
        content = path.read_bytes()
        document = json.loads(content.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise InstrumentParametersError(f"{what} illisible : {type(error).__name__}") from error
    if not isinstance(document, dict):
        raise InstrumentParametersError(f"{what} illisible : objet attendu")
    return document, hashlib.sha256(content).hexdigest()


def _number(values: Mapping[str, Any], name: str) -> Decimal:
    """Nombre tel que le rapport l'écrit : entier, ou décimal en texte ; jamais un flottant, un booléen ni ``null``."""
    value = values.get(name)
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise InstrumentParametersError(f"{name} : {value!r} dans le rapport, nombre attendu")
    try:
        number = Decimal(value)
    except InvalidOperation as error:
        raise InstrumentParametersError(f"{name} : {value!r} dans le rapport, nombre attendu") from error
    if not number.is_finite():
        raise InstrumentParametersError(f"{name} : {value!r} dans le rapport, nombre fini attendu")
    return number


def _checked(values: Mapping[str, Any]) -> dict[str, Decimal]:
    found = {name: _number(values, name) for name in REQUIRED_CHARACTERISTICS}
    for name in _POSITIVE:
        if found[name] <= 0:
            raise InstrumentParametersError(f"{name} : {found[name]} dans le rapport, strictement positif attendu")
    for name, (low, high) in _WHOLE_BOUNDS.items():
        if found[name] != found[name].to_integral_value() or not low <= found[name] <= high:
            raise InstrumentParametersError(f"{name} : {found[name]} dans le rapport, entier de {low} à {high} attendu")
    if found["volume_min"] > found["volume_max"]:
        raise InstrumentParametersError("volume_min au-dessus de volume_max dans le rapport")
    return found


def _read_at(window: object) -> datetime:
    """Fin de la fenêtre du relevé, à l'horloge UTC du poste."""
    if (
        not isinstance(window, list)
        or len(window) != 2
        or any(isinstance(bound, bool) or not isinstance(bound, int) for bound in window)
        or not 0 < window[0] <= window[1] <= _LAST_MILLISECOND
    ):
        raise InstrumentParametersError(f"heure du relevé inutilisable dans le rapport : {window!r}")
    return _EPOCH + timedelta(milliseconds=window[1])


def read_characteristics(report: Path, manifest: Path, *, report_sha256: str) -> XmCharacteristics:
    """Caractéristiques du symbole, tirées du rapport cité par ``report_sha256`` et de son manifeste. Leur source de
    prix est toujours ``bid_source(account_ref)`` : le manifeste est refusé s'il en porte une autre."""
    read, digest = _read(report, "rapport de lecture")
    if digest != report_sha256:
        raise InstrumentParametersError(f"empreinte du rapport {digest} différente de celle citée {report_sha256}")
    labels, manifest_digest = _read(manifest, "manifeste")
    if read.get("result") != "publié":
        raise InstrumentParametersError(f"résultat {read.get('result')!r} : seul un rapport « publié » s'utilise")
    if manifest_digest != read.get("manifest_sha256"):
        raise InstrumentParametersError("empreinte du manifeste différente de celle que cite le rapport")
    for document in (read, labels):
        if document.get("data_origin") != DataOrigin.XM_DEMO.value:
            raise InstrumentParametersError(f"provenance {document.get('data_origin')!r} : lecture XM_DEMO seulement")
    account, source, symbol = labels.get("account_ref"), labels.get("price_source"), read.get("symbol")
    if not isinstance(account, str) or not account.startswith("xm-demo-"):
        raise InstrumentParametersError(f"compte {account!r} : compte de démo XM attendu")
    if source != bid_source(account):
        raise InstrumentParametersError(f"source de prix {source!r} : {bid_source(account)} attendue")
    if not isinstance(symbol, str) or symbol != labels.get("symbol"):
        raise InstrumentParametersError(f"symbol : {symbol!r} au rapport, {labels.get('symbol')!r} au manifeste")
    values = read.get("characteristics")
    if not isinstance(values, dict):
        raise InstrumentParametersError("characteristics absentes du rapport")
    found = _checked(values)
    if not found["digits"] == read.get("digits") == labels.get("digits"):
        raise InstrumentParametersError("digits : valeurs différentes dans le rapport et son manifeste")
    captured_at = _read_at(read.get("characteristics_window_ms"))
    return XmCharacteristics(
        account_ref=account,
        symbol=symbol,
        reference=f"rapport HISTO-XM {digest}, {symbol} {account} relevé le {captured_at.isoformat()}",
        digits=int(found["digits"]),
        point=found["point"],
        tick_size=found["trade_tick_size"],
        tick_value=found["trade_tick_value"],
        contract_size=found["trade_contract_size"],
        volume_min=found["volume_min"],
        volume_max=found["volume_max"],
        volume_step=found["volume_step"],
        stops_level_points=int(found["trade_stops_level"]),
        swap_mode=int(found["swap_mode"]),
        swap_long=found["swap_long"],
        swap_short=found["swap_short"],
        swap_triple_weekday=int(found["swap_rollover3days"]),
    )


def from_histo_report(
    report: Path,
    manifest: Path,
    measured: MeasuredXmCosts,
    *,
    report_sha256: str,
    parameters_id: str,
    version: str,
    account_currency: str,
    execution_assumptions: Mapping[str, Sourced] | None = None,
) -> InstrumentParameters:
    """Paramètres d'un historique XM : rapport cité par ``report_sha256``, coûts ``measured`` mesurés
    sur le même compte et le même symbole. La source de prix est celle du manifeste, jamais un paramètre."""
    read = read_characteristics(report, manifest, report_sha256=report_sha256)
    return from_characteristics(
        read,
        measured,
        parameters_id=parameters_id,
        version=version,
        price_source=bid_source(read.account_ref),
        account_currency=account_currency,
        execution_assumptions=execution_assumptions,
    )


__all__ = ["REQUIRED_CHARACTERISTICS", "from_histo_report", "read_characteristics"]
