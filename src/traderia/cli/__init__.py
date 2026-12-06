"""Interface en ligne de commande d'administration (lot 1).

Saisie masquée des secrets, clés et documents signés du propriétaire, registres anti-rejeu, vérification de la chaîne
d'audit et des configurations. L'arrêt d'urgence et le réarmement arrivent avec le service de contrôle (jalon 1.9).
"""

from __future__ import annotations


def main() -> None:
    from traderia.cli.app import app  # noqa: PLC0415 - import différé : démarrage rapide de --help

    app()
