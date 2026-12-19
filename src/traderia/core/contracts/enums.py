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

DEMO_EXECUTION_ORIGINS = frozenset({DataOrigin.XM_DEMO, DataOrigin.SIMULATED})
"""Provenances admises en mode ``DEMO`` par les contrats d'exécution, de compte et de registre en version 2
(ADR 0034 §1) : une donnée simulée dit ce qu'elle est au lieu d'emprunter l'étiquette ``XM_DEMO``. En mode
``REAL``, ``XM_REAL`` seulement ; ``EXTERNAL_HISTORICAL`` jamais."""


def execution_origin_allowed(mode: TradingMode, origin: DataOrigin) -> bool:
    """Règle unique des sept contrats v2 portant un mode (ADR 0034 §1)."""
    if mode is TradingMode.REAL:
        return origin is DataOrigin.XM_REAL
    return origin in DEMO_EXECUTION_ORIGINS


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
    CANCEL_PENDING = "CANCEL_PENDING"  # annuler un ordre en attente (dont l'expiration gérée par le système)


class ManagementReason(StrEnum):
    """Origine d'une commande de gestion. Les fermetures d'urgence suivent la même chaîne signée que les autres."""

    INTENT = "INTENT"  # ManagementIntent d'une stratégie ou de l'agent, approuvée par le Risk Engine
    KILL_SWITCH = "KILL_SWITCH"  # arrêt d'urgence CLOSE_ALL_AND_LOCK
    RISK_ENGINE = "RISK_ENGINE"  # stop-out émulé, budget de perte, plafond dépassé
    MISSING_STOP = "MISSING_STOP"  # position découverte sans stop : fermeture et alerte
    HOLDING_RULE = "HOLDING_RULE"  # durée maximale, week-end interdit, horaires de marché
    PENDING_EXPIRY = "PENDING_EXPIRY"  # ordre en attente arrivé à échéance sans expiration côté serveur


class ExecutionOrigin(StrEnum):
    """Auteur d'une transaction constatée au courtier."""

    GATEWAY = "GATEWAY"  # commande signée exécutée par la passerelle
    GUARDIAN = "GUARDIAN"  # action de protection du gardien MQL5 (fermeture ou réduction, jamais ouverture)
    BROKER = "BROKER"  # stop, objectif, stop-out, swap, opération du courtier
    MANUAL = "MANUAL"  # action du propriétaire hors du système (terminal, site XM)
    UNKNOWN = "UNKNOWN"  # non rattachée : incident à analyser


class DealKind(StrEnum):
    """Nature d'une transaction MT5 (``DEAL_TYPE``). Seul TRADE mesure la performance du trader."""

    TRADE = "TRADE"
    BALANCE = "BALANCE"  # dépôt ou retrait du propriétaire, hors du système
    CREDIT = "CREDIT"
    BONUS = "BONUS"
    CHARGE = "CHARGE"
    CORRECTION = "CORRECTION"
    COMMISSION = "COMMISSION"
    INTEREST = "INTEREST"
    OTHER = "OTHER"


class DealEntry(StrEnum):
    """Sens d'une transaction par rapport à la position (``DEAL_ENTRY``)."""

    IN = "IN"
    OUT = "OUT"
    INOUT = "INOUT"
    OUT_BY = "OUT_BY"
    NONE = "NONE"  # transaction sans position (solde, crédit)


class DealReason(StrEnum):
    """Raison d'une transaction (``DEAL_REASON``)."""

    CLIENT = "CLIENT"
    MOBILE = "MOBILE"
    WEB = "WEB"
    EXPERT = "EXPERT"
    SL = "SL"
    TP = "TP"
    SO = "SO"  # stop-out
    ROLLOVER = "ROLLOVER"
    VMARGIN = "VMARGIN"
    SPLIT = "SPLIT"
    CORPORATE_ACTION = "CORPORATE_ACTION"
    OTHER = "OTHER"


class TradeStatus(StrEnum):
    OPEN = "OPEN"
    CLOSED = "CLOSED"


class LedgerEntryKind(StrEnum):
    """Écriture du registre virtuel du mandat (ADR 0025). Les flux ne sont jamais de la performance."""

    OPENING_CAPITAL = "OPENING_CAPITAL"  # capital de référence à l'ouverture du mandat (flux)
    REALIZED_PNL = "REALIZED_PNL"  # résultat brut d'une transaction de sortie (performance)
    COMMISSION = "COMMISSION"  # performance
    SWAP = "SWAP"  # performance
    FEE = "FEE"  # autres frais du courtier (performance)
    VIRTUAL_RESET = "VIRTUAL_RESET"  # démo : remise à niveau virtuelle prévue au mandat (flux)
    MANUAL_DEPOSIT = "MANUAL_DEPOSIT"  # dépôt fait par le propriétaire hors du système (flux)
    MANUAL_WITHDRAWAL = "MANUAL_WITHDRAWAL"  # retrait fait par le propriétaire hors du système (flux)
    RESERVE_ALLOCATION = "RESERVE_ALLOCATION"  # capital réalisé mis en réserve (mouvement interne)
    RESERVE_RELEASE = "RESERVE_RELEASE"  # réserve rendue au capital de trading (mouvement interne)
    CORRECTION = "CORRECTION"  # rectification d'une écriture antérieure, jamais une modification en place


class CycleEndReason(StrEnum):
    SCHEDULE = "SCHEDULE"  # fin de semaine, de mois ou de durée personnalisée
    GAIN_TARGET = "GAIN_TARGET"  # FinancialCycle.end_on_gain_pct
    LOSS_LIMIT = "LOSS_LIMIT"  # FinancialCycle.end_on_loss_pct ou LossBudget.per_cycle_usd
    LOSS_BUDGET_EXHAUSTED = "LOSS_BUDGET_EXHAUSTED"  # budget total : aucune reprise automatique
    MANDATE_CHANGE = "MANDATE_CHANGE"
    OWNER = "OWNER"


class ReportedTradeMode(StrEnum):
    """Type de compte rapporté par MT5 (``ACCOUNT_TRADE_MODE``). CONTEST n'est jamais accepté."""

    DEMO = "DEMO"
    CONTEST = "CONTEST"
    REAL = "REAL"
    UNKNOWN = "UNKNOWN"


class MarginMode(StrEnum):
    """Mode de calcul de la marge (``ACCOUNT_MARGIN_MODE``)."""

    RETAIL_NETTING = "RETAIL_NETTING"  # compensation : une position par symbole
    EXCHANGE = "EXCHANGE"
    RETAIL_HEDGING = "RETAIL_HEDGING"  # couverture : plusieurs positions par symbole, identifiées par ticket
    UNKNOWN = "UNKNOWN"


class FillingMode(StrEnum):
    """Politiques de remplissage annoncées par le symbole (``SYMBOL_FILLING_MODE``)."""

    FOK = "FOK"
    IOC = "IOC"
    BOC = "BOC"


class ExecutionMode(StrEnum):
    """Mode d'exécution du symbole (``SYMBOL_TRADE_EXEMODE``)."""

    REQUEST = "REQUEST"
    INSTANT = "INSTANT"
    MARKET = "MARKET"
    EXCHANGE = "EXCHANGE"
    UNKNOWN = "UNKNOWN"


class ExpirationMode(StrEnum):
    """Modes d'expiration des ordres en attente acceptés par le symbole (``SYMBOL_EXPIRATION_MODE``)."""

    GTC = "GTC"
    DAY = "DAY"
    SPECIFIED = "SPECIFIED"
    SPECIFIED_DAY = "SPECIFIED_DAY"


class CalcMode(StrEnum):
    """Mode de calcul du profit et de la marge (``SYMBOL_TRADE_CALC_MODE``)."""

    FOREX = "FOREX"
    FOREX_NO_LEVERAGE = "FOREX_NO_LEVERAGE"
    FUTURES = "FUTURES"
    CFD = "CFD"
    CFD_INDEX = "CFD_INDEX"
    CFD_LEVERAGE = "CFD_LEVERAGE"
    EXCHANGE_STOCKS = "EXCHANGE_STOCKS"
    EXCHANGE_FUTURES = "EXCHANGE_FUTURES"
    EXCHANGE_FUTURES_FORTS = "EXCHANGE_FUTURES_FORTS"
    EXCHANGE_BONDS = "EXCHANGE_BONDS"
    EXCHANGE_STOCKS_MOEX = "EXCHANGE_STOCKS_MOEX"
    EXCHANGE_BONDS_MOEX = "EXCHANGE_BONDS_MOEX"
    SERV_COLLATERAL = "SERV_COLLATERAL"
    UNKNOWN = "UNKNOWN"


class Weekday(StrEnum):
    """Jour de la semaine au sens de MT5 (``ENUM_DAY_OF_WEEK`` : dimanche = 0)."""

    SUNDAY = "SUNDAY"
    MONDAY = "MONDAY"
    TUESDAY = "TUESDAY"
    WEDNESDAY = "WEDNESDAY"
    THURSDAY = "THURSDAY"
    FRIDAY = "FRIDAY"
    SATURDAY = "SATURDAY"


class RequestCategory(StrEnum):
    """Catégories de requêtes au terminal soumises aux limites hiérarchiques (ADR 0024)."""

    TRADE = "TRADE"  # tout order_send : ouverture, fermeture, modification de stop, annulation
    ORDER_CHECK = "ORDER_CHECK"
    PRICE_POLL = "PRICE_POLL"  # dernier tick
    HISTORY = "HISTORY"  # ticks, barres, transactions sur un intervalle
    INFO = "INFO"  # compte, symboles, positions, ordres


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


class ServiceState(StrEnum):
    """État d'un service vu par l'exploitation (jalon 1.9). Un service dont rien n'est démontré est ``UNKNOWN``."""

    STARTING = "STARTING"
    OK = "OK"
    DEGRADED = "DEGRADED"
    STOPPED = "STOPPED"
    UNKNOWN = "UNKNOWN"


class ClockCheck(StrEnum):
    """Qualification des horloges qui fondent un âge (D3). ``UNQUALIFIED`` tant qu'un réglage explicite, après D3, ne
    dit pas ``ACTIVE`` : un état dérivé d'un âge n'est alors pas fiable."""

    UNQUALIFIED = "UNQUALIFIED"
    ACTIVE = "ACTIVE"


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
    PAUSE_NEW_ENTRIES = "PAUSE_NEW_ENTRIES"  # suspension temporaire, reprise automatique après pause_hours
    WAIT_NEXT_PERIOD = "WAIT_NEXT_PERIOD"  # plus d'entrée jusqu'au cycle suivant, puis reprise automatique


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
