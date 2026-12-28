"""Ordre de recette d'un rang signé (ADR 0049, amendement 2 ; ADR 0059) : une intention au plus, jamais une stratégie.

Le plan de phase signe des distances en points. Cette pièce les transforme en niveaux au prix du moment, et rien
d'autre : aucun signal, aucune barre, aucun avantage cherché.

- **Un seul rang possible, sinon rien** : aucun rang ouvert, plusieurs rangs ouverts ou une lecture impossible ne
  donnent aucune intention. Le motif est toujours rendu.
- **Milieu de la tolérance** : distance signée moins la moitié de la tolérance, arrondie vers le prix. Le stop n'est
  jamais plus loin que la distance signée, et le prix peut bouger un peu avant le jugement.
- **Aucune taille** : une intention n'en porte pas ; le Risk Engine prend le minimum du symbole. Un rang signé à un
  autre volume ne donne rien.
- **Sans lecture ni état** : tout vient de l'appelant, l'heure comprise. Ces faits ne font jamais foi : le jugement et
  l'envoi relisent le plan, le rang et le prix. Un fait périmé ne donne qu'un refus.

Comme les autres ordres de recette, elle reste hors de ``STRATEGIES`` et de toute statistique (ADR 0009).
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from pathlib import Path
from typing import Final

from traderia.core.contracts import (
    Approach,
    OrderType,
    RecetteRank,
    Side,
    StrategyHorizon,
    StrategyRef,
    SymbolSpec,
    Tick,
    TradeIntent,
    ValidationStatus,
)
from traderia.core.signing import canonical_json

from .acceptance import ACCEPTANCE_STRATEGY_ID
from .composition import DECIMAL_CONTEXT, IntentContext, source_sha256

RANK_ORDERS_VERSION: Final = "2.0.0"
RANK_NAMESPACE: Final = uuid.UUID("a232cbe6-b9c6-4567-90b3-87ee1bdb7055")
"""Espace des identifiants d'intention d'un rang, distinct de celui des ordres de recette calculés sur les barres."""

_PACKAGE: Final = Path(__file__).resolve().parent
_SOURCES: Final = ("components.py", "composition.py", "acceptance.py", "acceptance_rank.py")


def _whole(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


@dataclass(frozen=True, slots=True, kw_only=True)
class RankSettings:
    """Durées données par la configuration : aucune n'a de valeur par défaut."""

    quote_max_age_seconds: int  # âge du prix, et âge de son écriture par le service
    clock_skew_seconds: int  # avance admise d'une heure lue, comme à la préparation d'un ordre
    intent_lifetime_seconds: int
    seconds_between_intents: int

    def __post_init__(self) -> None:
        for name, least in (
            ("quote_max_age_seconds", 1),
            ("clock_skew_seconds", 0),
            ("intent_lifetime_seconds", 1),
            ("seconds_between_intents", 1),
        ):
            if not _whole(getattr(self, name), least):
                raise ValueError(f"{name} : entier d'au moins {least} attendu")
        if self.intent_lifetime_seconds > self.seconds_between_intents:
            raise ValueError("deux intentions vivantes à la fois : la durée dépasse le délai entre deux intentions")


@dataclass(frozen=True, slots=True, kw_only=True)
class RankFacts:
    """Faits du moment, lus par l'appelant. ``open_ranks`` : rangs du plan en vigueur dont la fenêtre est ouverte, non
    consommés, sans arrêt de la phase ni de la campagne. Une seule lecture manquante ne se représente pas : l'appelant
    passe ``None`` à la place de tous les faits. Sans rang ouvert, ou avec plusieurs, aucun symbole n'est à décrire :
    ``spec`` et ``quote`` restent vides."""

    campaign_id: str
    phase_id: str
    horizon: StrategyHorizon  # celui du plan
    open_ranks: tuple[RecetteRank, ...]
    spec: SymbolSpec | None  # du symbole du seul rang ouvert ; absent avec plusieurs rangs, jamais inventé
    quote: Tick | None
    quote_written_at: datetime  # heure à laquelle le service a écrit ce prix
    account_busy: bool  # position, ordre ou issue inconnue sur le compte, tous symboles confondus
    last_intent_at: datetime | None  # dernière intention de recette du compte, relue en base

    def __post_init__(self) -> None:
        for name in ("quote_written_at", "last_intent_at"):
            moment = getattr(self, name)
            if moment is not None and moment.utcoffset() != timedelta(0):
                raise ValueError(f"{name} : heure en UTC, à fuseau explicite, attendue")


@dataclass(frozen=True, slots=True, kw_only=True)
class RankProposal:
    intent: TradeIntent | None
    reason: str  # vide seulement si une intention est rendue


def _nothing(reason: str) -> RankProposal:
    return RankProposal(intent=None, reason=reason)


def _level(reference: Decimal, away: int, signed_points: int, tolerance: int, spec: SymbolSpec) -> Decimal | None:
    """Niveau visé, du côté ``away`` du prix : milieu de la tolérance, puis pas de cotation, vers le prix. ``None`` si
    l'arrondi sort de la bande signée, ou si le niveau n'est pas positif."""
    aimed = reference + away * (signed_points - Decimal(tolerance) / 2) * spec.point
    toward_price = ROUND_FLOOR if away > 0 else ROUND_CEILING
    level = (aimed / spec.tick_size).to_integral_value(toward_price) * spec.tick_size
    gap = away * (level - reference)
    shortest, longest = (signed_points - tolerance) * spec.point, signed_points * spec.point
    return level if level > 0 and shortest <= gap <= longest else None


class RankOrders:
    """Propose l'ordre du rang ouvert. Une instance par compte ; elle ne garde aucun souvenir d'un appel à l'autre."""

    def __init__(self, context: IntentContext, settings: RankSettings) -> None:
        self.context = context
        self.settings = settings
        self._artifact_sha256 = source_sha256(_PACKAGE / name for name in _SOURCES)
        self._config_sha256 = hashlib.sha256(canonical_json(asdict(settings))).hexdigest()

    def propose(self, facts: RankFacts | None, *, now: datetime) -> RankProposal:
        if facts is None:
            return _nothing("lecture impossible")
        if not facts.open_ranks:
            return _nothing("aucun rang ouvert")
        if len(facts.open_ranks) > 1:
            return _nothing(f"plusieurs rangs ouverts : {', '.join(str(rank.rank) for rank in facts.open_ranks)}")
        rank, spec, quote = facts.open_ranks[0], facts.spec, facts.quote
        if spec is None or quote is None:
            return _nothing("prix ou caractéristiques du symbole absents")
        market = (spec, quote)
        reason = next((text for refused, text in self._checks(facts, rank, market, now=now) if refused), None)
        return self._proposal(facts, rank, market, now=now) if reason is None else _nothing(reason)

    def _checks(
        self, facts: RankFacts, rank: RecetteRank, market: tuple[SymbolSpec, Tick], *, now: datetime
    ) -> Iterable[tuple[bool, str]]:
        """Refus dans leur ordre : le premier vrai donne le motif."""
        (spec, quote), context = market, self.context
        between = timedelta(seconds=self.settings.seconds_between_intents)
        last = facts.last_intent_at
        return (
            (facts.account_busy, "compte occupé : position, ordre ou issue inconnue"),
            (last is not None and now - last < between, "trop tôt après la dernière intention"),
            (not rank.window_start <= now < rank.window_end, "hors de la fenêtre du rang"),
            (
                rank.close_after_seconds is not None or rank.tightened_stop_distance_points is not None,
                "sortie prévue qu'aucune pièce n'exécute",
            ),
            ({spec.account_ref, quote.account_ref} != {context.account_ref}, "faits d'un autre compte"),
            ({spec.symbol, quote.symbol} != {rank.symbol}, "faits d'un autre symbole"),
            ({spec.data_origin, quote.data_origin} != {context.data_origin}, "faits d'une autre provenance"),
            (rank.volume_lots != spec.volume_min, "volume du rang différent du minimum du symbole"),
            (not self._fresh(quote.time_utc, now), "cotation périmée ou datée du futur"),
            (not self._fresh(facts.quote_written_at, now), "prix écrit depuis trop longtemps, ou daté du futur"),
        )

    def _fresh(self, moment: datetime, now: datetime) -> bool:
        skew = timedelta(seconds=self.settings.clock_skew_seconds)
        return -skew <= now - moment <= timedelta(seconds=self.settings.quote_max_age_seconds)

    def _proposal(
        self, facts: RankFacts, rank: RecetteRank, market: tuple[SymbolSpec, Tick], *, now: datetime
    ) -> RankProposal:
        spec, quote = market
        side, tolerance, signed_target = rank.side, rank.distance_tolerance_points, rank.target_distance_points
        reference, forward = (quote.ask, 1) if side is Side.BUY else (quote.bid, -1)
        target: Decimal | None = None
        with localcontext(DECIMAL_CONTEXT):
            stop = _level(reference, -forward, rank.stop_distance_points, tolerance, spec)
            if signed_target is not None:
                target = _level(reference, forward, signed_target, tolerance, spec)
        if stop is None or (target is None and signed_target is not None):
            return _nothing("aucun niveau admis : pas de cotation trop large pour la tolérance, ou niveau sous zéro")
        lifetime = timedelta(seconds=self.settings.intent_lifetime_seconds)
        intent = TradeIntent(
            intent_id=self._identifier(facts, rank, now),
            created_at=now,
            expires_at=min(now + lifetime, rank.window_end),
            account_ref=self.context.account_ref,
            mode=self.context.mode,
            symbol=rank.symbol,
            side=side,
            order_type=OrderType.MARKET,
            stop_loss=stop,
            take_profit=target,
            source=self._reference(facts.horizon),
            rationale=(
                f"ordre de recette technique, campagne {facts.campaign_id}, phase {facts.phase_id}, rang {rank.rank} : "
                "aucun signal de marché, aucune attente de gain"
            ),
            data_origin=self.context.data_origin,
        )
        return RankProposal(intent=intent, reason="")

    def _identifier(self, facts: RankFacts, rank: RecetteRank, now: datetime) -> uuid.UUID:
        """Un seul par rang et par minute : une relance dans la même minute ne crée pas une autre intention."""
        minute = now.replace(second=0, microsecond=0).isoformat()
        where = (self.context.account_ref, self.context.mode.value, facts.campaign_id, facts.phase_id)
        return uuid.uuid5(RANK_NAMESPACE, "|".join((*where, str(rank.rank), minute)))

    def _reference(self, horizon: StrategyHorizon) -> StrategyRef:
        return StrategyRef(
            approach=Approach.ACCEPTANCE_TEST,
            strategy_id=ACCEPTANCE_STRATEGY_ID,
            strategy_version=RANK_ORDERS_VERSION,
            artifact_sha256=self._artifact_sha256,
            config_sha256=self._config_sha256,
            declared_status=ValidationStatus.DRAFT,
            horizon=horizon,
        )


__all__ = ["RankFacts", "RankOrders", "RankProposal", "RankSettings"]
