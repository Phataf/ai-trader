"""Compliance Engine (jalon 1.6, incrément 2) : règles du courtier et pratiques interdites, déterministes, sans IA.

Les débits (``config/compliance.yaml``) sont appliqués avant chaque appel par le limiteur du connecteur et le budget
partagé de la migration 0007 : ce paquet n'en tient aucun compteur, pour ne jamais créer de limiteur concurrent.
"""
