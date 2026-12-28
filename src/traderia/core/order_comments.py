"""Lire le commentaire d'un ordre rendu par le courtier : est-ce celui de cette commande signée ?

Le serveur peut tronquer un commentaire, le prolonger, le modifier ou l'effacer. La même règle sert à la réconciliation
(``mt5.reconcile``) et à l'origine d'une position (``control.position_origin``). Fonctions pures.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from .ids import COMMENT_PREFIX

MIN_COMMENT_PREFIX: Final = len(COMMENT_PREFIX) + 6  # 30 bits du suffixe : collision fortuite négligeable


class CommentMatch(StrEnum):
    EXACT = "EXACT"
    TRUNCATED = "TRUNCATED"
    EXTENDED = "EXTENDED"
    OTHER_COMMAND = "OTHER_COMMAND"  # commentaire d'une autre commande du système
    NONE = "NONE"  # vide, modifié ou étranger : sans valeur de preuve


NAMES_THE_COMMAND: Final = frozenset({CommentMatch.EXACT, CommentMatch.EXTENDED, CommentMatch.TRUNCATED})


def classify_comment(observed: str, expected: str) -> CommentMatch:
    if observed == expected:
        return CommentMatch.EXACT
    if observed.startswith(expected):
        return CommentMatch.EXTENDED
    if expected.startswith(observed):  # tronqué : preuve seulement au-delà de MIN_COMMENT_PREFIX caractères
        return CommentMatch.TRUNCATED if len(observed) >= MIN_COMMENT_PREFIX else CommentMatch.NONE
    if observed.startswith(COMMENT_PREFIX):
        return CommentMatch.OTHER_COMMAND
    return CommentMatch.NONE


__all__ = ["MIN_COMMENT_PREFIX", "NAMES_THE_COMMAND", "CommentMatch", "classify_comment"]
