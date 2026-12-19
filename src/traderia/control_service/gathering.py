"""Appels aux ports de lecture, communs au jugement et à la mise à jour du registre."""

from __future__ import annotations

from collections.abc import Callable

from traderia.control_service.outcomes import JudgementStoppedError, NotJudgedCode, ReadPiece
from traderia.observability.logging import get_logger

_log = get_logger(__name__)


def need[T](value: T | None, piece: ReadPiece) -> T:
    if value is None:
        raise JudgementStoppedError(NotJudgedCode.READ_FAILED, piece)
    return value


def read[T](piece: ReadPiece, reading: Callable[[], T]) -> T | None:
    try:
        return reading()
    except Exception as error:  # journalisée par son seul type : une lecture en échec est un fait manquant
        _log.error("control_reading_failed", piece=piece.value, error_type=type(error).__name__)
        return None
