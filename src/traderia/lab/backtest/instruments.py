"""Paramètres d'instrument et de coûts du backtest : type **propre au laboratoire** (plan 2.3, condition 2).

Ce n'est jamais une ``SymbolSpec`` et jamais une étiquette XM : chaque valeur dit d'où elle vient (``Sourced``) :

- ``DECLARED_ASSUMPTION`` : hypothèse déclarée pour un test technique, avec sa référence (document, raisonnement) ;
  jamais présentée comme une observation du courtier ;
- ``XM_SYMBOL_SPEC`` : caractéristique du symbole rendue par ``symbol_info`` sur un compte de démo XM, lue par le code,
  et conservée soit dans une ``SymbolSpec`` ``XM_DEMO``, soit dans un rapport de lecture ``XM_DEMO`` cité par son
  empreinte (``histo_report.py``) ; la référence nomme le symbole, le compte et l'heure du relevé, jamais le serveur ;
- ``XM_MEASURED_COSTS`` : coût mesuré sur le compte de démo (référence : mesure), pour ce compte et ce symbole
  seulement.

Règles :

- sur un historique XM (source de prix ``xm-…``), caractéristiques tirées de la ``SymbolSpec`` ``XM_DEMO`` et coûts
  mesurés, sans repli déclaré (commission, marge, pas de volume, passage de jour, swaps, plancher de spread) ; seules
  les valeurs propres à l'exécution (``EXECUTION_ONLY_FIELDS`` : glissement, liquidité) peuvent être déclarées tant
  qu'aucune mesure n'existe, et le résultat est alors marqué ``PARTIALLY_DECLARED`` (``check_parameters_for_origin``,
  ``execution_costs_status``) ;
- seule exception, la voie exploratoire à coûts déclarés, demandée explicitement (``declared_costs``) : les sept coûts
  de ``DECLARED_XM_COST_FIELDS`` sont tous déclarés, « déclaré, non mesuré », aucun nul, et le résultat n'admet rien ;
- une hypothèse déclarée est au moins aussi prudente que la dernière mesure XM quand elle existe
  (``prudence_issues``, ``execution_prudence_issues``) ; plus favorable, elle est refusée ;
- aucune valeur tirée des données FTMO (source abandonnée) : la référence le dit, la revue le vérifie ;
- les paramètres sont versionnés et leur empreinte entre dans la spécification d'expérience
  (``cost_assumptions_text``).

Conventions de calcul (hypothèses nommées, ``docs/lab/backtest.md``) :

- H-BT-01 : les barres sont des cours acheteur (bid), comme dans MetaTrader 5 ; le cours vendeur (ask) vaut
  bid + spread × point ; le spread d'une barre vaut pour toute la barre ;
- H-BT-02 : ``tick_value`` est exprimé dans la devise du compte et constant sur la période (taux de conversion figé) ;
- H-BT-03 : marge d'un lot = prix × ``margin_rate`` × ``tick_value`` / ``tick_size`` (notionnel converti comme le
  gain) ;
- H-BT-04 : swap en points par lot et par nuit, débité ou crédité à ``rollover_utc_minute`` (UTC) du lundi au
  vendredi, triple le jour ``swap_triple_weekday`` (numérotation MT5, 0 = dimanche).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Final, Literal

from pydantic import Field, model_validator

from traderia.core.contracts import DataOrigin, SymbolSpec
from traderia.core.contracts.base import (
    AccountRef,
    ContractModel,
    CurrencyCode,
    FiniteDecimal,
    ShortText,
    Slug,
    Symbol,
    UtcDatetime,
    Version,
)
from traderia.core.contracts.enums import Weekday
from traderia.lab.registry.canonical import unsigned_sha256
from traderia.lab.registry.server_day import UTC_MIDNIGHT, ServerDay

from .errors import InstrumentParametersError

ValueBasis = Literal["DECLARED_ASSUMPTION", "XM_SYMBOL_SPEC", "XM_MEASURED_COSTS"]
XM_BASES: Final = frozenset({"XM_SYMBOL_SPEC", "XM_MEASURED_COSTS"})
POINTS_SWAP_MODE: Final = 1
"""``SYMBOL_SWAP_MODE_POINTS`` : seul mode de swap converti. La voie à coûts déclarés admet aussi le mode 0, dont le
coût de nuit est inconnu, contre un débit de prudence ; tout autre mode est refusé (jamais deviné)."""


class Sourced(ContractModel):
    """Une valeur et sa provenance. Une hypothèse déclarée n'est jamais une observation du courtier."""

    value: FiniteDecimal
    basis: ValueBasis
    reference: Annotated[str, Field(min_length=1, max_length=300)]


def declared(value: Decimal | int | str, reference: str) -> Sourced:
    """Hypothèse déclarée pour un test technique, avec sa justification."""
    return Sourced(value=Decimal(value), basis="DECLARED_ASSUMPTION", reference=reference)


CONTRACT_FIELDS: Final = (
    "point",
    "tick_size",
    "tick_value",
    "contract_size",
    "volume_min",
    "volume_max",
    "volume_step",
    "stops_level_points",
)
COST_FIELDS: Final = (
    "margin_rate",
    "spread_floor_points",
    "commission_per_lot_per_side",
    "slippage_points",
    "swap_long_points",
    "swap_short_points",
    "rollover_utc_minute",
    "swap_triple_weekday",
)
EXECUTION_ONLY_FIELDS: Final = ("slippage_points", "liquidity_lots_per_fill")
"""Valeurs propres à l'exécution, absentes de toute ``SymbolSpec`` : seules déclarables sur un historique XM tant
qu'aucune mesure XM n'existe (coordination, 2026-12-07)."""
DECLARED_COST_MENTION: Final = "déclaré, non mesuré"
DECLARED_XM_COST_FIELDS: Final = (
    "margin_rate",
    "spread_floor_points",
    "commission_per_lot_per_side",
    "slippage_points",
    "swap_long_points",
    "swap_short_points",
    "rollover_utc_minute",
)
"""Coûts de la voie exploratoire sur historique XM (décision du propriétaire, 2026-12-22) : tous déclarés, aucun mesuré.
Le jour de la nuit triple reste lu chez XM."""
DISABLED_SWAP_MODE: Final = 0
SWAP_FIELDS: Final = ("swap_long_points", "swap_short_points")
SWAP_MODE_0_REFERENCE: Final = f"{DECLARED_COST_MENTION} : swap_mode 0 au terminal, unité supposée en points ;"
"""Début exact de la référence des deux swaps sous le mode 0, suivi de la source. Le mode fixe aussi l'unité des valeurs
lues : sous 0, elles n'en ont aucune, et les compter en points est une hypothèse."""
SWAP_MODE_0_NOTE: Final = "mode de swap 0 : coût de nuit inconnu, unité supposée en points"
ExecutionCosts = Literal["MEASURED", "PARTIALLY_DECLARED", "DECLARED"]
_POSITIVE: Final = ("point", "tick_size", "tick_value", "contract_size", "volume_min", "volume_max", "volume_step")
_NON_NEGATIVE: Final = ("stops_level_points", "spread_floor_points", "commission_per_lot_per_side", "slippage_points")
_INTEGRAL: Final = ("stops_level_points", "spread_floor_points", "slippage_points", "rollover_utc_minute")


class InstrumentParameters(ContractModel):
    """Caractéristiques d'un instrument et coûts d'exécution utilisés par le backtest, valeur par valeur sourcées."""

    parameters_id: Slug
    version: Version
    symbol: Symbol
    price_source: Slug  # source de prix des données auxquelles ces paramètres s'appliquent
    account_currency: CurrencyCode
    digits: Annotated[int, Field(ge=0, le=10)]
    point: Sourced
    tick_size: Sourced
    tick_value: Sourced  # devise du compte, par tick et par lot (H-BT-02)
    contract_size: Sourced
    volume_min: Sourced
    volume_max: Sourced
    volume_step: Sourced
    stops_level_points: Sourced  # distance minimale entre un stop (ou un ordre en attente) et le prix
    margin_rate: Sourced  # fraction du notionnel immobilisée (H-BT-03)
    spread_floor_points: Sourced  # plancher du spread ; le spread de la barre s'applique s'il est plus large
    commission_per_lot_per_side: Sourced  # devise du compte
    slippage_points: Sourced  # glissement défavorable des ordres au marché, des ordres stop et des stops serveur
    swap_long_points: Sourced  # points par lot et par nuit ; positif = crédit (convention MT5)
    swap_short_points: Sourced
    rollover_utc_minute: Sourced  # minute UTC du passage de jour du serveur (H-BT-04)
    swap_triple_weekday: Sourced  # numérotation MT5 : 0 = dimanche ... 6 = samedi
    liquidity_lots_per_fill: Sourced | None = None  # volume au plus exécuté par ordre et par barre ; absent = illimité
    notes: ShortText = ""

    @model_validator(mode="after")
    def _coherence(self) -> InstrumentParameters:
        for name in _POSITIVE:
            if self._value(name) <= 0:
                raise ValueError(f"{name} strictement positif")
        for name in _NON_NEGATIVE:
            if self._value(name) < 0:
                raise ValueError(f"{name} positif ou nul")
        for name in _INTEGRAL:
            if self._value(name) != self._value(name).to_integral_value():
                raise ValueError(f"{name} entier")
        if not 0 < self.margin_rate.value <= 1:
            raise ValueError("margin_rate dans ]0, 1]")
        if not 0 <= self.rollover_utc_minute.value < 1440:
            raise ValueError("rollover_utc_minute dans [0, 1440)")
        triple = self.swap_triple_weekday.value
        if triple != triple.to_integral_value() or not 0 <= triple <= 6:
            raise ValueError("swap_triple_weekday entier de 0 (dimanche) à 6 (samedi)")
        if self.volume_min.value > self.volume_max.value:
            raise ValueError("volume_min > volume_max")
        if self.liquidity_lots_per_fill is not None and self.liquidity_lots_per_fill.value <= 0:
            raise ValueError("liquidity_lots_per_fill strictement positif")
        return self

    def _value(self, name: str) -> Decimal:
        item = getattr(self, name)
        assert isinstance(item, Sourced)  # noqa: S101 (champs déclarés ci-dessus)
        return item.value

    def sourced(self) -> dict[str, Sourced]:
        """Toutes les valeurs sourcées, par nom de champ."""
        names = (*CONTRACT_FIELDS, *COST_FIELDS, "liquidity_lots_per_fill")
        found = {name: getattr(self, name) for name in names}
        return {name: item for name, item in found.items() if isinstance(item, Sourced)}

    def declared_fields(self) -> tuple[str, ...]:
        return tuple(name for name, item in self.sourced().items() if item.basis == "DECLARED_ASSUMPTION")

    def sha256(self) -> str:
        """Empreinte canonique non signée : versionne les paramètres dans l'empreinte de l'expérience."""
        return unsigned_sha256(self)

    @property
    def money_per_price_unit(self) -> Decimal:
        """Devise du compte par unité de prix et par lot (H-BT-02)."""
        return self.tick_value.value / self.tick_size.value

    @property
    def triple_weekday(self) -> Weekday:
        return list(Weekday)[int(self.swap_triple_weekday.value)]


def is_xm_history(parameters: InstrumentParameters, origin: DataOrigin) -> bool:
    return origin in (DataOrigin.XM_DEMO, DataOrigin.XM_REAL) or parameters.price_source.startswith("xm-")


def check_parameters_for_origin(
    parameters: InstrumentParameters,
    origin: DataOrigin,
    *,
    measured: MeasuredXmCosts | None = None,
    declared_costs: bool = False,
) -> None:
    """Sur un historique XM : ``SymbolSpec`` XM et coûts mesurés ; seules les valeurs propres à l'exécution peuvent
    être déclarées, jamais plus favorables que la dernière mesure XM ``measured`` quand elle existe (condition 2).
    ``declared_costs`` demande la voie exploratoire : coûts tous déclarés, caractéristiques toujours lues chez XM."""
    if declared_costs:
        _check_declared_costs(parameters, origin, measured)
    elif not is_xm_history(parameters, origin):
        return
    declarable = (*DECLARED_XM_COST_FIELDS, *EXECUTION_ONLY_FIELDS) if declared_costs else EXECUTION_ONLY_FIELDS
    forbidden = [name for name in parameters.declared_fields() if name not in declarable]
    if forbidden:
        raise InstrumentParametersError(
            "historique XM : caractéristiques et coûts tirés de la SymbolSpec XM et des mesures, jamais déclarés "
            f"({', '.join(forbidden)})"
        )
    for name in CONTRACT_FIELDS:
        if parameters.sourced()[name].basis != "XM_SYMBOL_SPEC":
            raise InstrumentParametersError(f"historique XM : {name} vient de la SymbolSpec XM")
    if measured is not None:
        _check_measured_for(measured, parameters.symbol, parameters.price_source)
        issues = execution_prudence_issues(parameters, measured)
        if issues:
            raise InstrumentParametersError(
                "hypothèse d'exécution plus favorable que la dernière mesure XM : " + " ; ".join(issues)
            )


def _check_declared_costs(
    parameters: InstrumentParameters, origin: DataOrigin, measured: MeasuredXmCosts | None
) -> None:
    if origin is not DataOrigin.XM_DEMO or not parameters.price_source.startswith("xm-demo-"):
        raise InstrumentParametersError("voie à coûts déclarés : barres lues sur un compte de démo XM seulement")
    if measured is not None:
        raise InstrumentParametersError(f"{parameters.symbol} : coûts mesurés, la voie à coûts déclarés est fermée")
    if issues := declared_cost_issues(parameters):
        raise InstrumentParametersError("voie à coûts déclarés : " + " ; ".join(issues))


def declared_cost_issues(parameters: InstrumentParameters) -> list[str]:
    """Raisons de refuser des coûts déclarés ; vide si chacun est déclaré, porte sa mention avec sa source et n'est pas
    nul. Un swap inconnu est un débit de prudence : ni zéro, ni crédit."""
    issues = []
    start = f"{DECLARED_COST_MENTION} : "
    found = parameters.sourced()
    for name in (*DECLARED_XM_COST_FIELDS, "liquidity_lots_per_fill"):
        item = found.get(name)
        if item is None:  # liquidité absente : hypothèse « illimitée » du moteur, dite dans le résultat
            continue
        if item.basis != "DECLARED_ASSUMPTION":
            issues.append(f"{name} : valeur {item.basis}, alors que chaque coût y est déclaré")
        elif not item.reference.startswith(start) or not item.reference[len(start) :].strip():
            issues.append(f"{name} : référence attendue « {start}source »")
    for name in ("spread_floor_points", "commission_per_lot_per_side", "slippage_points"):
        if found[name].value <= 0:
            issues.append(f"{name} : un coût inconnu n'est jamais nul")
    for name in ("swap_long_points", "swap_short_points"):
        if found[name].value >= 0:
            issues.append(f"{name} : swap inconnu, débit strictement négatif exigé")
    return issues


def _check_measured_for(measured: MeasuredXmCosts, symbol: str, price_source: str) -> None:
    """Des coûts mesurés ne valent que pour leur compte et leur symbole : jamais étendus à un voisin."""
    if measured.symbol != symbol:
        raise InstrumentParametersError(f"coûts mesurés sur {measured.symbol}, donnés pour {symbol}")
    if price_source not in (measured.account_ref, bid_source(measured.account_ref)):
        raise InstrumentParametersError(
            f"coûts mesurés sur {measured.account_ref}, donnés pour la source de prix {price_source}"
        )


def execution_prudence_issues(parameters: InstrumentParameters, measured: MeasuredXmCosts) -> list[str]:
    """Valeurs d'exécution déclarées plus favorables que la dernière mesure XM ; vide si au moins aussi prudentes."""
    issues = []
    slippage = parameters.slippage_points
    if (
        slippage.basis == "DECLARED_ASSUMPTION"
        and measured.slippage_points is not None
        and slippage.value < measured.slippage_points.value
    ):
        issues.append(f"slippage_points : {slippage.value} < mesure XM {measured.slippage_points.value}")
    liquidity, bound = parameters.liquidity_lots_per_fill, measured.liquidity_lots_per_fill
    if bound is not None:
        if liquidity is None:
            issues.append("liquidity_lots_per_fill : illimitée alors que la mesure XM la borne")
        elif liquidity.basis == "DECLARED_ASSUMPTION" and liquidity.value > bound.value:
            issues.append(f"liquidity_lots_per_fill : {liquidity.value} > mesure XM {bound.value}")
    return issues


def execution_costs_status(parameters: Iterable[InstrumentParameters]) -> ExecutionCosts:
    """``MEASURED`` : aucune valeur déclarée ; ``DECLARED`` : aucune valeur XM ; ``PARTIALLY_DECLARED`` sinon."""
    items = [item for p in parameters for item in p.sourced().values()]
    declared_count = sum(item.basis == "DECLARED_ASSUMPTION" for item in items)
    if declared_count == 0:
        return "MEASURED"
    if declared_count == len(items):
        return "DECLARED"
    return "PARTIALLY_DECLARED"


def declared_values(parameters: Iterable[InstrumentParameters]) -> list[str]:
    """Valeurs déclarées, avec leur justification, pour le résultat : jamais présentées comme des mesures XM."""
    return [
        f"{p.symbol}.{name}={p.sourced()[name].value} ({p.sourced()[name].reference})"
        for p in sorted(parameters, key=lambda p: p.symbol)
        for name in p.declared_fields()
    ]


_LOWER_IS_BOLDER: Final = (
    "spread_floor_points",
    "commission_per_lot_per_side",
    "slippage_points",
    "margin_rate",
    "stops_level_points",
    "volume_min",
    "volume_step",
)
"""Une hypothèse plus basse que la mesure serait plus favorable : refusée."""
_HIGHER_IS_BOLDER: Final = ("swap_long_points", "swap_short_points", "volume_max", "liquidity_lots_per_fill")
"""Une hypothèse plus haute que la mesure serait plus favorable (crédit de swap, volume, liquidité) : refusée."""


def prudence_issues(assumed: InstrumentParameters, measured: InstrumentParameters) -> list[str]:
    """Écarts où les hypothèses déclarées sont plus favorables que la dernière mesure XM (condition 2) ; vide si
    elles sont au moins aussi prudentes. Seules les valeurs déclarées sont jugées ; les valeurs XM de ``measured``
    servent de référence."""
    if assumed.symbol != measured.symbol and not measured.price_source.startswith("xm-"):
        raise InstrumentParametersError("la référence de prudence est une mesure XM")
    issues = []
    reference = measured.sourced()
    for name, item in assumed.sourced().items():
        if item.basis != "DECLARED_ASSUMPTION" or name not in reference:
            continue
        measure = reference[name]
        if measure.basis not in XM_BASES:
            continue
        if name in _LOWER_IS_BOLDER and item.value < measure.value:
            issues.append(f"{name} : {item.value} < mesure XM {measure.value}")
        if name in _HIGHER_IS_BOLDER and item.value > measure.value:
            issues.append(f"{name} : {item.value} > mesure XM {measure.value}")
    if assumed.liquidity_lots_per_fill is None and measured.liquidity_lots_per_fill is not None:
        issues.append("liquidity_lots_per_fill : illimitée alors que la mesure XM la borne")
    return issues


def bid_source(account_ref: str) -> str:
    """Source de prix des barres (cours acheteur) lues sur ce compte."""
    return f"{account_ref}-bid"


class MeasuredXmCosts(ContractModel):
    """Coûts et paramètres de compte mesurés en démo (jamais déclarés), pour un compte et un symbole : ils construisent
    les paramètres et jugent la prudence des hypothèses d'exécution. Un coût non mesuré n'a pas de valeur, jamais zéro :
    les quatre premiers sont exigés. Le glissement et la liquidité n'existent qu'après des campagnes d'ordres : absents,
    ils restent inconnus (jamais devinés)."""

    account_ref: AccountRef
    symbol: Symbol
    margin_rate: Sourced
    spread_floor_points: Sourced
    commission_per_lot_per_side: Sourced
    rollover_utc_minute: Sourced
    slippage_points: Sourced | None = None
    liquidity_lots_per_fill: Sourced | None = None

    @model_validator(mode="after")
    def _measured(self) -> MeasuredXmCosts:
        if not self.account_ref.startswith("xm-demo-"):
            raise ValueError("coûts mesurés sur un compte de démo XM seulement")
        items = [self.margin_rate, self.spread_floor_points, self.commission_per_lot_per_side, self.rollover_utc_minute]
        items += [item for item in (self.slippage_points, self.liquidity_lots_per_fill) if item is not None]
        if any(item.basis != "XM_MEASURED_COSTS" for item in items):
            raise ValueError("coûts mesurés en démo : basis XM_MEASURED_COSTS")
        return self


class NoXmMeasurement(ContractModel):
    """Déclaration explicite qu'aucune mesure XM_DEMO des coûts n'existe pour ``symbol``, vérifiable plus tard : la
    source de mesures consultée (version ou date) et l'instant de la consultation. Le silence ne vaut jamais absence
    de mesure ; un résultat qui s'appuie sur cette déclaration reste exploratoire (``UNVERIFIED``)."""

    symbol: Symbol
    consulted_source: Annotated[str, Field(min_length=1, max_length=300)]
    consulted_at: UtcDatetime


class DeclaredXmCosts(ContractModel):
    """Coûts déclarés, non mesurés, pour explorer des barres lues sur un compte de démo XM (``from_declared_costs``).
    Rien n'a de valeur par défaut : un coût oublié est refusé, jamais remplacé."""

    account_ref: AccountRef
    symbol: Symbol
    margin_rate: Sourced
    spread_floor_points: Sourced
    commission_per_lot_per_side: Sourced
    slippage_points: Sourced
    swap_long_points: Sourced
    swap_short_points: Sourced
    rollover_utc_minute: Sourced
    liquidity_lots_per_fill: Sourced | None = None


@dataclass(frozen=True, slots=True)
class XmCharacteristics:
    """Caractéristiques d'un symbole rendues par ``symbol_info`` sur un compte de démo XM, et leur référence."""

    account_ref: str
    symbol: str
    reference: str
    digits: int
    point: Decimal
    tick_size: Decimal
    tick_value: Decimal
    contract_size: Decimal
    volume_min: Decimal
    volume_max: Decimal
    volume_step: Decimal
    stops_level_points: int
    swap_mode: int
    swap_long: Decimal
    swap_short: Decimal
    swap_triple_weekday: int  # numérotation MT5 : 0 = dimanche


def from_symbol_spec(
    spec: SymbolSpec,
    measured: MeasuredXmCosts,
    *,
    parameters_id: str,
    version: str,
    price_source: str,
    account_currency: str,
    execution_assumptions: Mapping[str, Sourced] | None = None,
) -> InstrumentParameters:
    """Paramètres d'un historique XM : caractéristiques de la ``SymbolSpec`` ``XM_DEMO``, coûts mesurés ; le glissement
    et la liquidité peuvent venir d'hypothèses déclarées (``execution_assumptions``), jamais plus favorables que la
    mesure quand elle existe."""
    if spec.data_origin is not DataOrigin.XM_DEMO:
        raise InstrumentParametersError("caractéristiques XM : SymbolSpec XM_DEMO seulement")
    read = XmCharacteristics(
        account_ref=spec.account_ref,
        symbol=spec.symbol,
        reference=f"SymbolSpec {spec.symbol} {spec.account_ref} relevée le {spec.captured_at.isoformat()}",
        digits=spec.digits,
        point=spec.point,
        tick_size=spec.tick_size,
        tick_value=spec.tick_value,
        contract_size=spec.contract_size,
        volume_min=spec.volume_min,
        volume_max=spec.volume_max,
        volume_step=spec.volume_step,
        stops_level_points=spec.stops_level_points,
        swap_mode=spec.swap_mode,
        swap_long=spec.swap_long,
        swap_short=spec.swap_short,
        swap_triple_weekday=list(Weekday).index(spec.swap_triple_day),
    )
    return from_characteristics(
        read,
        measured,
        parameters_id=parameters_id,
        version=version,
        price_source=price_source,
        account_currency=account_currency,
        execution_assumptions=execution_assumptions,
    )


def _check_characteristics(read: XmCharacteristics, price_source: str, *, declared_costs: bool = False) -> None:
    if read.swap_mode != POINTS_SWAP_MODE and not (declared_costs and read.swap_mode == DISABLED_SWAP_MODE):
        raise InstrumentParametersError(f"swap_mode {read.swap_mode} non pris en charge (points seulement)")
    if not price_source.startswith("xm-demo"):
        raise InstrumentParametersError("des caractéristiques XM_DEMO s'appliquent à une source de prix xm-demo…")
    if price_source not in (read.account_ref, bid_source(read.account_ref)):
        raise InstrumentParametersError(f"source de prix {price_source} : autre que celle du compte {read.account_ref}")


def from_characteristics(
    read: XmCharacteristics,
    measured: MeasuredXmCosts,
    *,
    parameters_id: str,
    version: str,
    price_source: str,
    account_currency: str,
    execution_assumptions: Mapping[str, Sourced] | None = None,
) -> InstrumentParameters:
    """Règles communes à une ``SymbolSpec`` et à un rapport de lecture : l'appelant a déjà établi que ``read`` vient
    d'un compte de démo XM."""
    assumptions = dict(execution_assumptions or {})
    unknown = sorted(set(assumptions) - set(EXECUTION_ONLY_FIELDS))
    if unknown:
        raise InstrumentParametersError(f"seules les valeurs d'exécution se déclarent sur XM ({', '.join(unknown)})")
    if any(item.basis != "DECLARED_ASSUMPTION" for item in assumptions.values()):
        raise InstrumentParametersError("execution_assumptions : hypothèses déclarées seulement")
    slippage = assumptions.get("slippage_points", measured.slippage_points)
    if slippage is None:
        raise InstrumentParametersError("glissement : mesure XM ou hypothèse déclarée, jamais deviné")
    _check_characteristics(read, price_source)
    _check_measured_for(measured, read.symbol, price_source)

    def spec_value(value: Decimal | int) -> Sourced:
        return Sourced(value=Decimal(value), basis="XM_SYMBOL_SPEC", reference=read.reference)

    parameters = InstrumentParameters(
        parameters_id=parameters_id,
        version=version,
        symbol=read.symbol,
        price_source=price_source,
        account_currency=account_currency,
        digits=read.digits,
        point=spec_value(read.point),
        tick_size=spec_value(read.tick_size),
        tick_value=spec_value(read.tick_value),
        contract_size=spec_value(read.contract_size),
        volume_min=spec_value(read.volume_min),
        volume_max=spec_value(read.volume_max),
        volume_step=spec_value(read.volume_step),
        stops_level_points=spec_value(read.stops_level_points),
        margin_rate=measured.margin_rate,
        spread_floor_points=measured.spread_floor_points,
        commission_per_lot_per_side=measured.commission_per_lot_per_side,
        slippage_points=slippage,
        swap_long_points=spec_value(read.swap_long),
        swap_short_points=spec_value(read.swap_short),
        rollover_utc_minute=measured.rollover_utc_minute,
        swap_triple_weekday=spec_value(read.swap_triple_weekday),
        liquidity_lots_per_fill=assumptions.get("liquidity_lots_per_fill", measured.liquidity_lots_per_fill),
    )
    issues = execution_prudence_issues(parameters, measured)
    if issues:
        raise InstrumentParametersError("hypothèse d'exécution plus favorable que la mesure XM : " + " ; ".join(issues))
    return parameters


def from_declared_costs(
    read: XmCharacteristics,
    costs: DeclaredXmCosts,
    *,
    parameters_id: str,
    version: str,
    price_source: str,
    account_currency: str,
) -> InstrumentParameters:
    """Paramètres de la voie exploratoire : caractéristiques lues sur un compte de démo XM, coûts tous déclarés. Un swap
    déclaré est au moins aussi défavorable que celui que le terminal annonçait le jour de la lecture
    (``_check_declared_swaps``)."""
    _check_characteristics(read, price_source, declared_costs=True)
    if (costs.account_ref, costs.symbol) != (read.account_ref, read.symbol):
        raise InstrumentParametersError(
            f"coûts déclarés pour {costs.symbol} sur {costs.account_ref}, "
            f"lecture de {read.symbol} sur {read.account_ref}"
        )

    def spec_value(value: Decimal | int) -> Sourced:
        return Sourced(value=Decimal(value), basis="XM_SYMBOL_SPEC", reference=read.reference)

    parameters = InstrumentParameters(
        parameters_id=parameters_id,
        version=version,
        symbol=read.symbol,
        price_source=price_source,
        account_currency=account_currency,
        digits=read.digits,
        point=spec_value(read.point),
        tick_size=spec_value(read.tick_size),
        tick_value=spec_value(read.tick_value),
        contract_size=spec_value(read.contract_size),
        volume_min=spec_value(read.volume_min),
        volume_max=spec_value(read.volume_max),
        volume_step=spec_value(read.volume_step),
        stops_level_points=spec_value(read.stops_level_points),
        swap_triple_weekday=spec_value(read.swap_triple_weekday),
        margin_rate=costs.margin_rate,
        spread_floor_points=costs.spread_floor_points,
        commission_per_lot_per_side=costs.commission_per_lot_per_side,
        slippage_points=costs.slippage_points,
        swap_long_points=costs.swap_long_points,
        swap_short_points=costs.swap_short_points,
        rollover_utc_minute=costs.rollover_utc_minute,
        liquidity_lots_per_fill=costs.liquidity_lots_per_fill,
    )
    check_parameters_for_origin(parameters, DataOrigin.XM_DEMO, declared_costs=True)
    _check_declared_swaps(read, parameters)
    return parameters


def assumes_swap_unit(item: Sourced) -> bool:
    """Vrai si la référence de ce swap dit que son unité est supposée (mode 0 au terminal)."""
    return item.reference.startswith(SWAP_MODE_0_REFERENCE)


def _check_declared_swaps(read: XmCharacteristics, parameters: InstrumentParameters) -> None:
    """Mode 1 : chaque côté est au moins aussi défavorable que sa propre valeur lue. Mode 0 : chaque côté est au moins
    aussi défavorable que la pire des deux, et sa référence dit que l'unité est supposée. Sans débit lu, le mode 0 n'a
    pas de plancher : refus."""
    floors = {"swap_long_points": read.swap_long, "swap_short_points": read.swap_short}
    unknown = read.swap_mode == DISABLED_SWAP_MODE
    if unknown:
        worst = min(floors.values())
        if worst >= 0:
            raise InstrumentParametersError("swap_mode 0 : aucune valeur lue n'est un débit, donc aucun plancher")
        floors = dict.fromkeys(floors, worst)
    for name, floor in floors.items():
        item = parameters.sourced()[name]
        if item.value > floor:
            raise InstrumentParametersError(f"{name} : débit déclaré plus favorable que le swap lu au terminal")
        if not unknown and assumes_swap_unit(item):
            raise InstrumentParametersError(f"{name} : unité lue au terminal, jamais supposée sous swap_mode 1")
        source = item.reference.removeprefix(SWAP_MODE_0_REFERENCE).strip()
        if unknown and not (assumes_swap_unit(item) and source):
            raise InstrumentParametersError(f"{name} : référence attendue « {SWAP_MODE_0_REFERENCE} source »")


EARLIEST_DEFAULT_ROLLOVER_MINUTE: Final = 14 * 60
ROLLOVER_RULE_ADOPTED_AT: Final = datetime(2026, 12, 14, tzinfo=UTC)
"""Adoption de ``check_rollover_minutes`` (coordination, 2026-12-13) : jamais avancée ni retirée."""


def check_rollover_minutes(
    parameters: Iterable[InstrumentParameters], server_day: ServerDay, registered_at: datetime
) -> None:
    """Refuse, pour une expérience préenregistrée depuis ``ROLLOVER_RULE_ADOPTED_AT``, un passage des swaps avant
    14 h UTC avec le jour par défaut : le moteur ``1.0.0`` y lit le mauvais jour de la semaine (nuit triple trop tôt).

    **Tout code qui construit une spécification doit l'appeler avant ``register_experiment``** : le registre ne voit
    que l'empreinte des paramètres. ``check_request`` la rappelle en dernier recours, avant tout effet ; l'expérience
    refusée là est déjà enregistrée, et elle compte comme un essai de sa famille. ``registered_at`` décide, jamais
    l'horloge de l'exécution : une expérience plus ancienne tourne et se rejoue sans changement."""
    if not server_day.is_default or registered_at < ROLLOVER_RULE_ADOPTED_AT:
        return
    early = [p for p in parameters if p.rollover_utc_minute.value < EARLIEST_DEFAULT_ROLLOVER_MINUTE]
    if early:
        found = ", ".join(f"{p.symbol} à {p.rollover_utc_minute.value}" for p in early)
        raise InstrumentParametersError(
            f"passage des swaps avant 14 h UTC avec le jour par défaut ({found} minutes) : jour de la semaine faux"
        )


def cost_assumptions_text(parameters: Iterable[InstrumentParameters], server_day: ServerDay = UTC_MIDNIGHT) -> str:
    """Texte de ``ExperimentSpec.cost_assumptions`` : identifiants, versions et empreintes des paramètres utilisés,
    donc compris dans ``spec_sha256``. Le moteur refuse de tourner avec d'autres paramètres. Un jour du serveur autre
    que le défaut s'y ajoute (``registered_server_day`` le relit) ; le défaut n'y laisse aucune trace."""
    items = sorted(parameters, key=lambda p: p.symbol)
    if not items:
        raise InstrumentParametersError("au moins un jeu de paramètres d'instrument")
    parts = [f"{p.symbol}={p.parameters_id}@{p.version}:{p.sha256()}" for p in items]
    text = "lab-instruments " + " ".join(parts)
    if not server_day.is_default:
        text += f" server-day {server_day.label}"
    if len(text) > 500:
        raise InstrumentParametersError("trop d'instruments pour cost_assumptions (500 caractères)")
    return text
