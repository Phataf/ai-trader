"""Erreurs typées du registre du laboratoire."""

from __future__ import annotations


class LabRegistryError(RuntimeError):
    """Refus du registre : la demande violerait une règle de méthode, de provenance ou d'intégrité."""
