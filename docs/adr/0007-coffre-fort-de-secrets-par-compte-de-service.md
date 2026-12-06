# ADR 0007 — Coffre-fort de secrets par compte de service

Statut : acceptée, 2026-12-05.

## Contexte

Identifiants XM, clés d'API, jetons de notification ne doivent jamais apparaître dans le code, les journaux, la base ou les prompts, et chaque service ne doit lire que ses propres secrets.

## Décision

- Port `SecretStore` (lecture seule) ; implémentation Windows par DPAPI via `keyring`, propre à chaque compte de service : un service ne peut pas déchiffrer les secrets d'un autre compte.
- Si le Gestionnaire d'identification Windows n'est pas utilisable sous un compte de service sans session interactive (à vérifier au lot 1), chiffrement DPAPI direct en portée utilisateur, dans un fichier dont les droits NTFS sont limités à ce compte.
- Écriture uniquement par `traderia vault set <nom>`, saisie masquée au clavier, exécutée sous le compte de service concerné.
- `SecretValue` n'apparaît jamais en clair dans `repr`, `str`, les formats ni la sérialisation ; filtre de rédaction dans les journaux ; détection de secrets (gitleaks) à chaque commit.
- La configuration ne contient que des noms d'entrées (`secret_ref`).

## Conséquences

Pas de service de secrets à exploiter. Un passage ultérieur à HashiCorp Vault ou équivalent reste possible derrière le même port.

## Alternatives écartées

Fichier .env (lisible par tout processus du même compte) ; coffre-fort en nuage (dépendance réseau pour démarrer).
