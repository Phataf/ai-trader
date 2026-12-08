"""Adaptateurs des sources gratuites et officielles (jalon 3.2, palier 0).

Chaque adaptateur appelle une seule interface officielle, avec un client ``httpx`` injecté, et rend des contenus bruts
au gestionnaire. Aucun appel réseau en CI : les tests passent par ``httpx.MockTransport`` et des fixtures
synthétiques. Les premiers appels réels attendent l'accord du propriétaire, source par source
(``docs/intelligence/validation-sources.md``).

Les hypothèses sur un format non vérifié dans la documentation officielle sont nommées (constantes ``HYPOTHESIS_*``) et
vérifiées au premier essai réel autorisé.
"""
