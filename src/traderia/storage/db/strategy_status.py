"""Statut vérifié et horizon enregistré d'une version de stratégie, lus par le service de contrôle (``tia_control``).

``tia.read_status_journal`` (migration 0021) rend en un appel les lignes du journal, l'empreinte de la spécification et
le blocage des entrées jugé par la base. **La base ne vérifie aucune signature** : ``verify_status_journal`` revérifie
ici chaque ligne avec les clés publiques de l'appelant. Le blocage retenu est celui de la dernière ligne vérifiée,
jamais celui d'une autre (ADR 0036, amendement 1, § 4).

Une lecture impossible lève ``StrategyStatusError`` : le statut est illisible, l'appelant refuse l'entrée. Une liaison
perdue se dit à part (``StrategyStatusLinkLostError``), car elle touche tout le compte et non une stratégie.

Ce module ne journalise rien : l'alerte appartient à l'appelant, qui relit à son propre rythme.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from datetime import timedelta
from typing import Any, Final

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from traderia.core.contracts import StrategyHorizon
from traderia.core.status_journal import JournalRow, VerifiedStatus, verify_status_journal

from .command_journal import _Limits, connection_lost

_READ: Final = text("SELECT * FROM tia.read_status_journal(:strategy_id, :version)")


class StrategyStatusError(RuntimeError):
    """Statut ou horizon non lu : jamais « aucun blocage »."""


class StrategyStatusLinkLostError(StrategyStatusError):
    """La liaison à la base est tombée."""


class PgStrategyStatuses:
    """``StatusJournalPort`` et horizon enregistré ; ``engine`` porte le rôle ``tia_control``.

    ``time_limit`` borne chaque requête, attente de verrou comprise, et se pose avant l'appel. L'attente d'une connexion
    se règle sur ``engine``. Rien n'est gardé d'une lecture à l'autre : une preuve tombée se voit à la suivante."""

    def __init__(self, engine: Engine, *, time_limit: timedelta) -> None:
        self._engine = engine
        self._limits = _Limits(time_limit, time_limit)

    def verified_status(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> VerifiedStatus:
        """Sans ligne au journal : aucun statut (``status`` vaut ``None``), donc aucune entrée."""
        rows = self._rows(strategy_id, version)
        spec_sha256 = rows[0].spec_sha256 if rows else None
        if any(row.entry_block is None for row in rows):
            raise StrategyStatusError("blocage des entrées non rendu par la base")
        journal = [_journal_row(row) for row in rows]
        verified = verify_status_journal(strategy_id, version, journal, spec_sha256, public_keys)
        if verified.change_id is None:  # aucune ligne vérifiée, donc aucun statut : l'entrée est déjà refusée
            return verified
        blocks = [row.entry_block for row in rows if row.change_id == verified.change_id]
        if len(blocks) != 1:
            raise StrategyStatusError("dernière ligne vérifiée introuvable parmi les lignes lues")
        return replace(verified, entry_block=(blocks[0],)) if blocks[0] else verified

    def registered_horizon(self, strategy_id: str, version: str) -> StrategyHorizon | None:
        rows = self._rows(strategy_id, version)
        if not rows:
            return None
        try:
            return StrategyHorizon(rows[0].registered_horizon)
        except ValueError as error:
            raise StrategyStatusError("horizon enregistré inconnu") from error

    def _rows(self, strategy_id: str, version: str) -> list[Any]:
        try:
            with self._engine.begin() as connection:
                self._limits.apply(connection)
                return list(connection.execute(_READ, {"strategy_id": strategy_id, "version": version}).all())
        except SQLAlchemyError as error:
            if isinstance(error, DBAPIError) and connection_lost(error):
                raise StrategyStatusLinkLostError("liaison à la base perdue pendant la lecture du statut") from error
            raise StrategyStatusError("lecture du statut d'une stratégie impossible") from error


def _journal_row(row: Any) -> JournalRow:
    return JournalRow(
        change_id=row.change_id,
        seq=row.seq,
        previous_change_id=row.previous_change_id,
        payload=row.payload,
        owner_decision_id=row.owner_decision_id,
        owner_envelope=row.owner_envelope,
        owner_envelope_sha256=row.owner_envelope_sha256,
    )


__all__ = ["PgStrategyStatuses", "StrategyStatusError", "StrategyStatusLinkLostError"]
