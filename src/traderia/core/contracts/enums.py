"""Énumérations partagées."""

from __future__ import annotations

from enum import StrEnum


class TradingMode(StrEnum):
    DEMO = "DEMO"
    REAL = "REAL"


class DataOrigin(StrEnum):
    """Provenance obligatoire de toute donnée de marché, de tout trade et de tout résultat."""

    EXTERNAL_HISTORICAL = "EXTERNAL_HISTORICAL"  # historique d'un autre courtier ou d'un fournisseur
    XM_DEMO = "XM_DEMO"  # mesuré sur un compte de démo XM
    XM_REAL = "XM_REAL"  # mesuré sur un compte réel XM
    SIMULATED = "SIMULATED"  # données synthétiques ou paramétriques, jamais une preuve


XM_ORIGINS = frozenset({DataOrigin.XM_DEMO, DataOrigin.XM_REAL})


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP = "STOP"


class Approach(StrEnum):
    DETERMINISTIC = "DETERMINISTIC"  # approche A : règles codées
    HYBRID = "HYBRID"  # approche B : signaux quantitatifs, l'IA filtre et ajuste
    AGENT = "AGENT"  # approche C : l'IA décide avec ses outils
    ACCEPTANCE_TEST = "ACCEPTANCE_TEST"  # ordres de recette technique, démo seulement


class ValidationStatus(StrEnum):
    DRAFT = "DRAFT"
    LAB_CANDIDATE = "LAB_CANDIDATE"
    DEMO_ADMITTED = "DEMO_ADMITTED"  # critères d'entrée en démo remplis, probabilités non établies
    OFFENSIVE_QUALIFIED = "OFFENSIVE_QUALIFIED"  # porte statistique franchie sur données XM prospectives
    SUSPENDED = "SUSPENDED"
    RETIRED = "RETIRED"


class RiskDecisionStatus(StrEnum):
    APPROVED = "APPROVED"
    REDUCED = "REDUCED"
    REJECTED = "REJECTED"


class ComplianceStatus(StrEnum):
    ALLOWED = "ALLOWED"
    DELAYED = "DELAYED"
    REJECTED = "REJECTED"


class CommandStatus(StrEnum):
    PENDING = "PENDING"
    SENDING = "SENDING"  # écrit avant l'appel au terminal (journal d'intention)
    SENT = "SENT"
    FILLED = "FILLED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"  # issue incertaine : réconciliation obligatoire, jamais de renvoi automatique
    FAILED = "FAILED"


class ManagementAction(StrEnum):
    MOVE_STOP = "MOVE_STOP"  # rapprocher le stop uniquement
    PARTIAL_CLOSE = "PARTIAL_CLOSE"
    CLOSE = "CLOSE"


class KillSwitchLevel(StrEnum):
    NONE = "NONE"
    PAUSE_ENTRIES = "PAUSE_ENTRIES"
    CLOSE_ALL_AND_LOCK = "CLOSE_ALL_AND_LOCK"


class KillSwitchOrigin(StrEnum):
    OWNER_UI = "OWNER_UI"
    OWNER_CLI = "OWNER_CLI"
    TELEGRAM = "TELEGRAM"
    GUARDIAN = "GUARDIAN"
    RISK_ENGINE = "RISK_ENGINE"
    COMPLIANCE_ENGINE = "COMPLIANCE_ENGINE"
    CONNECTOR = "CONNECTOR"
    WATCHDOG = "WATCHDOG"


class CycleKind(StrEnum):
    """Durée du cycle financier. Aucune n'implique de clôture de position, de dépôt ou de retrait."""

    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"
    CUSTOM = "CUSTOM"  # durée en jours calendaires fixée par le propriétaire
    CONTINUOUS = "CONTINUOUS"  # aucune fin programmée, aucune remise à niveau du capital


class CyclePolicy(StrEnum):
    """Politique de capital en fin de cycle : le système propose, le propriétaire décide et agit hors du système."""

    FIXED = "FIXED"  # référence fixe : gain proposé au retrait, perte à recharger éventuellement par le propriétaire
    CAPITALISATION = "CAPITALISATION"  # capital reporté tel quel au cycle suivant
    SECURING = "SECURING"  # une part du gain passe en réserve, exclue du dimensionnement


class ProfitOption(StrEnum):
    """Options présentées au propriétaire quand un objectif de rendement est atteint."""

    CONTINUE = "CONTINUE"
    REDUCE_EXPOSURE = "REDUCE_EXPOSURE"
    SECURE_PART = "SECURE_PART"
    KEEP_GAINS = "KEEP_GAINS"  # les gains restent au compte mais ne servent plus au dimensionnement
    PROPOSE_WITHDRAWAL = "PROPOSE_WITHDRAWAL"  # proposition seulement : le propriétaire retire lui-même
    PAUSE_NEW_ENTRIES = "PAUSE_NEW_ENTRIES"


class SizingBase(StrEnum):
    """Capital sur lequel s'applique le risque par trade."""

    CURRENT_CAPITAL = "CURRENT_CAPITAL"
    CAPPED_CAPITAL = "CAPPED_CAPITAL"  # min(capital courant, référence x multiple)
    REFERENCE_CAPITAL = "REFERENCE_CAPITAL"


class StrategyHorizon(StrEnum):
    """Horizon d'une stratégie, choisi par l'agent dans les limites du mandat."""

    SCALP = "SCALP"
    INTRADAY = "INTRADAY"
    SWING = "SWING"
    POSITION = "POSITION"


class ReportingFrequency(StrEnum):
    DAILY = "DAILY"
    WEEKLY = "WEEKLY"
    MONTHLY = "MONTHLY"


class AssetClass(StrEnum):
    FX_MAJOR = "FX_MAJOR"
    FX_MINOR = "FX_MINOR"
    FX_EXOTIC = "FX_EXOTIC"
    METAL = "METAL"
    INDEX = "INDEX"
    ENERGY = "ENERGY"
    CRYPTO = "CRYPTO"
    STOCK = "STOCK"
    OTHER = "OTHER"


class Severity(StrEnum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"
