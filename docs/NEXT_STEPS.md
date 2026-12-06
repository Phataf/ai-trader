# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-06 (finalisation du jalon 1.1 après la
validation du propriétaire).

## Point d'arrêt en cours : fusion de la PR n°6 (jalon 1.1) par le propriétaire

- PR n°5 (Gitleaks v3) : fusionnée par le propriétaire (2026-12-06 14:12:56 UTC), après trois contrôles verts.
- `lot1/jalon-1.1` est alignée sur `main` (fusion de `main` dans la branche, sans réécriture de l'historique
  distant). Les corrections demandées le 2026-12-06 y sont ajoutées.
- **À faire par le propriétaire :** fusionner lui-même la PR n°6 une fois Linux, Windows et Gitleaks verts sur son
  dernier commit. Aucune fusion automatique.

## Accords demandés (rien n'est exécuté sans accord explicite)

1. **S2 complète** (accord de principe donné) : exécuter `ops\s2\s2.ps1` étape par étape, dans une console élevée,
   selon le tableau de `docs/runbook/experiences-s1-s3.md` (« S2 complète »). Sans `-Apply`, chaque étape affiche
   seulement son plan. Points à autoriser explicitement :
   - création du compte `traderia-s2` et de la tâche (étape 1) ;
   - redémarrage du poste, au moment que vous choisissez (étape 8) ;
   - nettoyage final (étape 14).
2. **WSL2** : appliquer `ops/dev/wslconfig.proposed.ini`, ce qui arrête WSL2 et Docker Desktop. Inventaire du
   2026-12-06 : aucun conteneur en marche. Conséquences et restauration : `docs/runbook/install-poste-dev.md` §4.
3. **PostgreSQL 16** : démarrage du conteneur `traderia-pg16` (port 5434), après WSL2, au début du jalon 1.2. Le
   propriétaire saisit `TRADERIA_PG_PASSWORD` dans sa session.
4. **Clé `owner-2026`** : à générer par vous dans `C:\TraderIA-Secure` (déjà préparé et vérifié), puis sauvegardée
   hors ligne. Procédure : `docs/runbook/cle-proprietaire.md`.
5. **Dépôt git du dossier de profil** (lié au dépôt GitHub d'Epicure, aucun fichier suivi) : le neutraliser, en
   renommant `.git` ou en ajoutant un `.gitignore` contenant `*` (`docs/runbook/cle-proprietaire.md` §6).
6. **ADR 0033** (garanties des journaux chaînés, sources de vérité du jalon 1.2) : à accepter.
7. **Visibilité** : passage en privé après vérification de GitHub Pro (`docs/runbook/protection-branche-main.md`).
8. **MT5** : installation du terminal de démo XM et de MetaEditor avant S1 et S3 (jalon 1.4).

## Jalon 1.2 — stockage (autorisé après la fusion du 1.1)

Ordre prévu, chaque point testé avant le suivant ; sources de vérité fixées par l'ADR 0033 (§ « Sources de
vérité ») :

1. Socle SQLAlchemy 2 et Alembic. Mot de passe lu dans le coffre. Migrations montantes et descendantes testées.
2. Rôles en moindre privilège : services en INSERT et SELECT seulement sur les tables en ajout seul. Requêtes
   refusées réellement testées (AC1-06).
3. Files internes `SKIP LOCKED` et `LISTEN/NOTIFY` ; journal des transactions (`LedgerEntry`, chaîné, numéro de
   séquence unique).
4. Portage sur PostgreSQL du registre anti-rejeu, du suivi du budget global et de l'audit. Mêmes tests que les
   versions fichier. Import unique des registres du 1.1, qui sont ensuite gelés (`*.imported`).
5. Points de contrôle externes : écrits chaque jour et à chaque événement critique, joints à la sauvegarde et au
   rapport quotidien, comparés au démarrage (échec fermé).
6. Données financières et historiques : Parquet comme référence, vues DuckDB dérivées, toujours avec `data_origin`.
7. Sauvegarde et restauration testées : `pg_dump` et Parquet, contrôle d'intégrité après restauration.
8. Service PostgreSQL dans la CI Linux.
9. Rapport du jalon : interfaces stabilisées, et ce qui, dans les lots 2, 3 et 4, peut avancer en parallèle.

## Ensuite

Priorité aux preuves concrètes après le jalon 1.2 :
- connexion XM en démo ;
- collecte des données ;
- AI Research Lab ;
- Market Intelligence Engine ;
- AI Trader autonome ;
- interface de supervision.

Jalons 1.3 (port courtier et `FakeBroker`) et 1.4 (connecteur MT5, S1 et S3).
