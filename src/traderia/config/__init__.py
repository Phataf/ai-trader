"""Chargement et vérification des configurations signées (lot 1).

Lit config/<mode>/*.yaml, vérifie la signature Ed25519 du propriétaire pour les mandats et les documents de
réarmement ou de déverrouillage, refuse de démarrer sur une configuration invalide ou incohérente avec le mode.
"""
