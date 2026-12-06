"""Double verrou du mode réel (ADR 0026).

Premier verrou : la constante ``REAL_TRADING_AVAILABLE``, fausse dans le code jusqu'au lot 6. Tant qu'elle est fausse,
aucune commande destinée au terminal (``OrderCommand``, ``ManagementCommand``) ne peut être construite en mode REAL,
et ``ensure_real_trading_unlocked`` refuse toujours.

Second verrou : les conditions de l'ADR 0006 (document de déverrouillage signé, instance distincte, mot de passe saisi
par le propriétaire, variable de mode, mandat REAL valide, certificat pour un mandat offensif), vérifiées par le
connecteur et la passerelle même quand la constante sera vraie.

La constante est une protection supplémentaire : elle ne remplace aucun autre contrôle. La passer à ``True`` exige une
ADR, une revue du propriétaire et une version étiquetée ; aucune configuration, variable d'environnement ou option de
ligne de commande ne la modifie.
"""

from __future__ import annotations

from typing import Final

REAL_TRADING_AVAILABLE: Final = False


class RealTradingLockedError(Exception):
    """Opération en mode réel refusée par le verrou de code."""


def ensure_real_trading_unlocked() -> None:
    """Premier verrou, à appeler avant toute vérification des conditions de l'ADR 0006."""
    if not REAL_TRADING_AVAILABLE:
        raise RealTradingLockedError("mode réel indisponible dans cette version (REAL_TRADING_AVAILABLE = False)")
