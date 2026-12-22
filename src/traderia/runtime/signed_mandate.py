"""Dernier mandat signé qui cite un compte **simulé**, même expiré, pour les fermetures qu'il exige (ADR 0044).

La règle du choix est celle du registre (``register_mandate_for_account``) : un seul mandat cite le compte, sinon rien.
Ce module ne fait que lire et traduire l'échec.

**Échecs connus**, liste fermée : ``ChainIntegrityError`` (journal altéré ou migré), ``OSError`` (fichier, verrou non
obtenu) et ``SQLAlchemyError`` (base injoignable, droit refusé). ``read`` rend alors ``None``, avec un avertissement qui
ne porte que le compte et le type d'erreur. Sans cela, une coupure de la base passerait pour un défaut : la boucle
arrêterait le compte, et les sorties dues ne partiraient plus. Toute autre erreur remonte.

Refusé hors d'une base ``SIMULATION`` : appliquer un mandat expiré à une fermeture n'est pas décidé pour XM.
"""

from __future__ import annotations

from typing import Final

from sqlalchemy.exc import SQLAlchemyError

from traderia.control_service.mandate_facts import register_mandate_for_account
from traderia.core.contracts import Mandate
from traderia.core.ports import Clock
from traderia.core.provenance import EnvironmentKind
from traderia.observability.logging import get_logger
from traderia.storage.chained_log import ChainIntegrityError

from .control_facts import LastSignedMandates
from .simulated_facts import SimulatedFactsRefusedError

_log = get_logger(__name__)

KNOWN_READ_ERRORS: Final[tuple[type[Exception], ...]] = (ChainIntegrityError, OSError, SQLAlchemyError)


class SimulatedLastMandate:
    def __init__(
        self, *, environment: EnvironmentKind, account_ref: str, registry: LastSignedMandates, clock: Clock
    ) -> None:
        if environment is not EnvironmentKind.SIMULATION:
            raise SimulatedFactsRefusedError("mandat des fermetures simulées : base de type SIMULATION exigée")
        self._ref = account_ref
        self._registry = registry
        self._clock = clock

    def read(self) -> Mandate | None:
        try:
            signed = self._registry.last_signed_entries(self._clock.now())
        except KNOWN_READ_ERRORS as error:
            _log.warning("signed_mandate.unread", account_ref=self._ref, error_type=type(error).__name__)
            return None
        chosen = register_mandate_for_account(signed, self._ref)
        return None if chosen is None else chosen.mandate


__all__ = ["KNOWN_READ_ERRORS", "SimulatedLastMandate"]
