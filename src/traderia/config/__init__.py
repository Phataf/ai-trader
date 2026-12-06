"""Chargement et vérification des configurations signées (lot 1).

Lit les YAML sans secret, les clés publiques Ed25519, et vérifie les documents signés (mandats, budgets globaux,
réarmements, déverrouillage du réel, certificats). Refuse de démarrer sur une configuration invalide ou incohérente
avec le mode.
"""

from traderia.config.loading import (
    ConfigError,
    load_evaluation_windows,
    load_public_keys,
    load_yaml_model,
    read_yaml,
)
from traderia.config.signed import DocumentRefusedError, check_applicable, load_envelope, verify_document

__all__ = [
    "ConfigError",
    "DocumentRefusedError",
    "check_applicable",
    "load_envelope",
    "load_evaluation_windows",
    "load_public_keys",
    "load_yaml_model",
    "read_yaml",
    "verify_document",
]
