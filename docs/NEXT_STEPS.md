# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-06 (clôture du jalon 1.2 sur sa branche).

## Point d'arrêt en cours : fusion de la PR n°7 (jalon 1.2) par le propriétaire

- PR n°6 (jalon 1.1) : fusionnée par le propriétaire ; `main` vert.
- `lot1/jalon-1.2` : code, tests et documents du jalon ; rapport `docs/reports/jalon-1.2.md`.
- **À faire par le propriétaire :** fusionner lui-même la PR n°7 une fois `quality` (Linux et Windows),
  `secrets-scan` et `integration-pg` verts sur son dernier commit. Aucune fusion automatique.
- **Décision du propriétaire :** ajouter `integration-pg` aux contrôles requis de l'ensemble de règles
  `main-protegee` (`docs/runbook/protection-branche-main.md`). Rien n'est changé sans accord.

## Reprise (2026-12-06, session interrompue par la limite d'usage)

Fait sur `lot1/jalon-1.2` (PR n°7) après la validation du propriétaire :
- CI corrigée (Ubuntu 26.04 sans `postgresql-client-16` ; tests PostgreSQL exécutés dans tous les jobs, échec si un
  test d'intégration est ignoré) ; `integration-pg` ajouté aux contrôles requis de `main`, autres règles inchangées ;
- `.git` du profil déplacé vers `C:\Archives-Git\profil-epicure-2026-12-06.git` (vérifié, réversible) ;
- ADR 0033 amendée : preuve de migration persistante et signée, `open_source_of_truth` sans repli, fraîcheur des
  points de contrôle, clés distinctes, blocage du risque ; runbook `points-de-controle.md`.

Reste à faire, dans l'ordre :
1. lire le résultat de la CI de la PR n°7 sur son dernier commit ; le propriétaire fusionne ; vérifier la CI de
   `main` et synchroniser ;
2. dossier de lancement des chantiers (12 points demandés) : relecture des prompts `CHANTIER-1` à `4` (constat :
   `mt5/`, `lab/`, `agent/`, `api/` sont vides ; `traderia.collect` à ajouter aux contrats `import-linter` ; 1.6 non
   attribué ; procédure d'installation MT5 à compléter dans `install-poste-dev.md`), branches, worktrees, commandes ;
3. S2 (vérifier l'état du Setup avant toute répétition), clé `owner-2026` (`keys check`, sauvegarde), WSL2
   (inventaire et plan, puis accord explicite) : accompagnement du propriétaire ;
4. PROGRESS, CHANGELOG et rapport du 1.2 à compléter avec ces décisions.

## Accords demandés (rien n'est exécuté sans accord explicite)

1. **Dépôt git du dossier de profil** (lié au dépôt GitHub d'Epicure, aucun fichier suivi) : déplacer le seul
   dossier `C:\Users\Administrateur\.git` vers `C:\Archives-Git\profil-epicure-2026-12-06.git` (hors de tout dépôt,
   droits réservés au propriétaire), vérifier que `git` ne voit plus de dépôt dans le profil et que le vrai dépôt
   d'Epicure est intact ; retour arrière : remettre le dossier en place. **Attend votre confirmation.**
2. **Écart d'application de l'ADR 0033** : registre importé marqué `.migrated.json`, en lecture seule et refusé par
   le code, au lieu d'un renommage `*.imported` (rapport du 1.2, §10.2). À confirmer.
3. **S2 complète** : `ops\s2\s2.ps1` étape par étape dans une console élevée, secrets fictifs, compte temporaire au
   strict nécessaire (`docs/runbook/experiences-s1-s3.md`). Redémarrage fait par vous. S2 reste partiellement
   validée tant que toutes les preuves ne sont pas réunies, puis est répétée sur le VPS.
4. **Clé `owner-2026`** : `traderia keys check` par vous, puis sauvegarde chiffrée hors ligne et essai de
   restauration (`docs/runbook/cle-proprietaire.md`). La clé privée n'est jamais lue par l'assistant.
5. **WSL2** : appliquer `ops/dev/wslconfig.proposed.ini` (6 Go, 4 processeurs, 2 Go d'échange, récupération de
   mémoire). Arrête WSL2 et Docker Desktop, donc `traderia-pg16` (relance : `traderia db up`). Sauvegarde
   `.wslconfig.brvm-2026-12-06` conservée. **Aucun redémarrage sans votre confirmation.**
6. **Visibilité** : passage en privé après vérification de GitHub Pro (`docs/runbook/protection-branche-main.md`).
7. **MT5** : installation du terminal de démo XM et de MetaEditor avant S1 et S3 (chantier 1, jalon 1.4).

## Après la fusion du 1.2 : chantiers parallèles

Rapport du 1.2, §12 : interfaces stabilisées, dépendances, stratégie de branches et de worktrees, ressources.

| Chantier | Prompt | Branche | Démarrage |
| --- | --- | --- | --- |
| 1. Connecteur XM/MT5, collecte, passerelle (1.3, 1.4, 1.5, 1.7) | `prompts/CHANTIER-1-connecteur-mt5.md` | `lot1/chantier-connecteur` | d'abord (chemin critique) |
| 2. AI Research Lab (lot 2) | `prompts/CHANTIER-2-research-lab.md` | `lot2/research-lab` | d'abord |
| 3. Market Intelligence Engine et AI Trader (lot 3) | `prompts/CHANTIER-3-intelligence-ai-trader.md` | `lot3/intelligence` | si la mémoire le permet |
| 4. Interface de supervision (lot 4) | `prompts/CHANTIER-4-interface-supervision.md` | `lot4/interface` | ensuite |

- Un worktree par chantier ; un seul conteneur PostgreSQL partagé ; jamais plusieurs services lourds lancés en même
  temps sans regarder la mémoire libre (rapport §8).
- Une seule migration en cours à la fois, numérotée par le propriétaire.
- Restent dans le lot 1 : contrôle et cycles (1.6), gardien MQL5 (1.8), notifications, API et exploitation (1.9,
  1.10).
- Points de contrôle automatiques (quotidiens, à chaque événement critique, vérifiés au démarrage) : avec les
  services (1.9, 1.10).

## Ensuite

Priorité aux preuves concrètes : connexion XM en démo, collecte des données, AI Research Lab, Market Intelligence
Engine, AI Trader autonome, interface de supervision. Le mode réel reste intégralement verrouillé.
