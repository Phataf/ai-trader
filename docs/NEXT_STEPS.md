# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-06.

## Point d'arrêt en cours : gel des contrats (fin du jalon 1.0)

Revue avant gel faite (`docs/reports/2026-12-06-revue-avant-gel.md`). Rien du jalon 1.1 ne commence avant :

1. **le propriétaire** : `gh auth login` (connexion de GitHub CLI à son compte, dans un terminal), ou ouverture
   manuelle de la PR ; la PR n°1 a déjà été fusionnée dans `main` (état d'avant la revue) ;
2. ouverture de la PR n°2 `lot1/jalon-1.0-contrats` → `main` (commits de la revue) et lecture de sa CI (Linux et
   Windows, pytest, ruff, mypy, import-linter, Gitleaks, schémas, `uv.lock`, couverture) ; correction des anomalies
   sans affaiblir les tests ;
3. la décision du propriétaire sur les contrats v1, les ADR 0022 à 0029 et le plan du jalon 1.1.

Après accord : statut des ADR à « acceptée », CHANGELOG « Non publié » → `0.3.0`, version du paquet 0.3.0, schémas
inchangés (sinon nouvelle ADR), étiquette posée par le propriétaire après fusion.

## Questions en attente pour le propriétaire

- Port de PostgreSQL 16 : 5434 au lieu de 5433 (pris par le projet Epicure) : accord ?
- `.wslconfig` (global, partagé avec BRVM, ziga, Epicure, vision-plateforme) : proposition 6 Go, 4 processeurs,
  2 Go d'échange et récupération automatique de la mémoire (`install-poste-dev.md` §4), ou les 4 Go indicatifs ?
- Définition des expériences S1 à S3 reconstituée (`experiences-s1-s3.md`) : la confirmez-vous, ou disposez-vous du
  texte d'origine ?
- Mandats de démo à plusieurs comptes : un registre et un budget par compte (règle actuelle, ADR 0025), ou un budget
  commun à tous les comptes du mandat ?
- Installation du terminal MT5 de démo XM et de MetaEditor (§1) : nécessaire à S1 et au jalon 1.4, pas avant.

## Plan proposé du jalon 1.1 (configuration, coffre-fort, horloge, journaux, audit)

- `traderia.config` : chargement des configurations et des documents signés par `open_envelope` ; registre des
  versions de mandat (anti-rejeu, version remplacée, enveloppe déjà vue) ; délai de 24 h compté à la réception, horloge
  du VPS contrôlée (ADR 0023).
- `traderia.vault` : `SecretStore` DPAPI (keyring, repli DPAPI direct ; hypothèse H-VAULT-01) ; CLI de dépôt de la clé
  HMAC dans les coffres du contrôle et de la passerelle, rotation avec chevauchement.
- Horloge (`Clock`) système et figée ; échantillons d'horloge serveur.
- `traderia.observability` : structlog JSON, filtre de rédaction testé (aucun secret, aucune requête MT5 complète).
- Journal d'audit chaîné (`AuditEvent`), vérification de chaîne.
- Tests d'abord sur le registre des versions de mandat et le filtre de rédaction.

## Ensuite

Jalon 1.2 (stockage PostgreSQL 16, migrations Alembic, Parquet et DuckDB), puis proposition des quatre chantiers
parallèles (prompt du lot 1, section 6).
