# ADR 0029 — Environnement de développement local

Statut : proposée, 2026-12-06. Principe validé par le propriétaire le 2026-12-06 ; acceptation au point d'arrêt du jalon 1.0
(gel des contrats).

Numérotation reconstituée : le texte d'origine d'une ADR 0026 évoquée dans l'audit en ligne n'a jamais été transmis ;
cette ADR ne prétend pas le reproduire (voir `docs/reports/2026-12-06-audit-claude-code-online.md`, C.3).

## Contexte

Le développement passe de Claude Code Online au poste Windows du propriétaire (4 cœurs, 16 Go de mémoire souvent
très sollicitée, SSD C: seul disque disponible). PostgreSQL 18 y est déjà installé comme service Windows et doit
rester intact ; la pile du projet vise PostgreSQL 16. MetaTrader 5, MetaEditor, GitHub CLI et Gitleaks ne sont pas
installés.

## Décision

- Windows natif : Python 3.13 géré par uv, `uv sync --locked` ; MT5 et MetaEditor sous Windows (installation
  officielle XM ou MetaQuotes, signature Authenticode vérifiée, mode portable) ; DPAPI pour le coffre-fort.
- PostgreSQL 16.15 dans Docker (`ops/dev/docker-compose.yml`, image officielle épinglée par empreinte) : écoute sur
  `127.0.0.1` seulement, port 5434 par défaut (variable `TRADERIA_PG_PORT`). Le port 5433 envisagé est déclaré par un
  autre projet du poste (Epicure) et 5432 par PostgreSQL 18 : aucun conflit possible. Plafonds : 1 Go, 2 processeurs ;
  projet, conteneur et volume nommés propres à traderia ; mot de passe fourni par une variable d'environnement exigée
  et jamais écrite dans le dépôt. L'installation PostgreSQL 18 n'est ni modifiée ni utilisée par le projet. Démarrage
  au jalon 1.2.
- Docker Desktop et WSL2 sont conservés ; Docker est arrêté hors des tests d'intégration. `.wslconfig` est un fichier
  global, partagé avec d'autres projets du propriétaire (réglage actuel écrit par le projet BRVM) : une configuration
  plus légère (6 Go, 4 processeurs, 2 Go d'échange, `autoMemoryReclaim=gradual`) est validée dans son principe ;
  l'ancien fichier est sauvegardé (`.wslconfig.brvm-2026-12-06`) ; l'application, qui arrête WSL2 et tous les
  conteneurs, attend l'autorisation explicite du propriétaire (`docs/runbook/install-poste-dev.md` §4).
- GitHub CLI et Gitleaks installés par winget depuis les publications officielles, empreintes vérifiées (2026-12-06).
- GitHub Actions exécute les vérifications sous Linux et Windows (actions épinglées par empreinte de commit).
- Aucune installation ni modification du système sans autorisation : les procédures sont décrites dans
  `docs/runbook/install-poste-dev.md`. Aucun VPS n'est acheté à ce stade.
- Expériences S1 à S3, définies par le propriétaire : S1, terminal MT5 et `initialize` en session 0 sous un compte de
  service, notamment après déconnexion RDP (repli : compte d'exécution dédié et tâche planifiée dans une session
  utilisateur, adopté seulement après analyse de sécurité) ; S2, `keyring` et DPAPI sous un compte de service ; S3,
  plusieurs processus sur un même terminal. Elles sont faites d'abord sur le poste du propriétaire, puis refaites sur
  le VPS ; aucune n'est réussie sans preuve d'exécution réelle (`docs/runbook/experiences-s1-s3.md`).

## Conséquences

Les tests unitaires et de contrat tournent sans base ; les tests d'intégration démarrent la base Docker à la
demande. La cible d'exploitation reste le VPS Windows (ADR 0002).

## Alternatives écartées

Réutiliser PostgreSQL 18 (version différente de la cible, risque pour les données existantes du propriétaire) ;
développement entièrement sous WSL2 (MetaTrader5 et DPAPI sont propres à Windows).
