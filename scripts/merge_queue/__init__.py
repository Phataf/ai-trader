"""File de fusion : fusionne, dans l'ordre et sans IA, les seules PR que le propriétaire a approuvées.

Mode d'emploi, limites et réglages : ``docs/runbook/file-de-fusion.md``. Bibliothèque standard seulement : ce programme
tourne avec un jeton qui peut fusionner, il n'installe donc aucun paquet.

Tout doute arrête la file. Une liste absente, illisible ou périmée, un gel, une protection de ``main`` affaiblie ou une
branche modifiée depuis l'approbation n'autorisent rien.
"""
