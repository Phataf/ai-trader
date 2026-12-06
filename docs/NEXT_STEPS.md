# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-06.

## Point d'arrêt en cours : gel des contrats (fin du jalon 1.0)

Rien du jalon 1.1 ne commence avant la décision du propriétaire sur :

1. les contrats v1 (`FROZEN_V1`, 52 modèles) et les corrections C1 à C8 (`docs/reports/jalon-1.0.md`) ;
2. les ADR 0022 à 0029 (statut « proposée ») : acceptation, ou corrections demandées ;
3. l'ouverture de la PR `lot1/jalon-1.0-contrats` → `main` et la lecture du premier passage de la CI (Linux et
   Windows, Gitleaks) ;
4. le plan du jalon 1.1 ci-dessous.

Après accord : statut des ADR à « acceptée », CHANGELOG « Non publié » → `0.3.0`, version du paquet 0.3.0, schémas
inchangés (sinon nouvelle ADR), étiquette posée par le propriétaire après fusion.

## Questions en attente pour le propriétaire

- Autorisez-vous l'installation de GitHub CLI et de Gitleaks par winget (procédure `docs/runbook/install-poste-dev.md`
  §2) ?
- Autorisez-vous le démarrage de PostgreSQL 16 dans Docker sur `127.0.0.1:5433` (§3), utile dès le jalon 1.2 ?
- Souhaitez-vous appliquer la limite de mémoire WSL2 proposée (§4) ?
- Installation du terminal MT5 de démo XM et de MetaEditor (§1) : nécessaire au jalon 1.4 (connecteur), pas avant.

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
