"""Erreurs du moteur de backtest (jalon 2.3)."""

from __future__ import annotations

from typing import Final

SEALED_SEGMENT_CLOSED: Final = (
    "segment scellé fermé : aucune preuve de marché n'est définie pour lui ; une lecture ne pourrait rien confirmer et "
    "consommerait le segment"
)
"""Refus de toute confirmation sur des données de marché. Aucun paramètre ne le lève : l'ouvrir demande une preuve de
marché définie, dans sa propre modification, sur décision du propriétaire (``docs/lab/validation.md``)."""


class BacktestError(RuntimeError):
    """Erreur du moteur de backtest : données, paramètres, stratégie ou expérience incohérents."""


class LookAheadError(BacktestError):
    """Une information postérieure à l'instant courant aurait été lue ou utilisée : le résultat serait biaisé."""


class InstrumentParametersError(BacktestError):
    """Paramètres d'instrument incohérents, ou contraires aux règles de provenance (plan 2.3, condition 2)."""
