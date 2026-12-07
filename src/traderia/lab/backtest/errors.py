"""Erreurs du moteur de backtest (jalon 2.3)."""

from __future__ import annotations


class BacktestError(RuntimeError):
    """Erreur du moteur de backtest : données, paramètres, stratégie ou expérience incohérents."""


class LookAheadError(BacktestError):
    """Une information postérieure à l'instant courant aurait été lue ou utilisée : le résultat serait biaisé."""


class InstrumentParametersError(BacktestError):
    """Paramètres d'instrument incohérents, ou contraires aux règles de provenance (plan 2.3, condition 2)."""
