# Chantier 4 — Interface de supervision (lot 4)

Prompt définitif de session Claude Code Desktop (version du 2026-12-06, après la clôture du jalon 1.2).

## 0. À lire avant toute action

1. `CLAUDE.md`, `docs/PROGRESS.md`, `docs/NEXT_STEPS.md`, puis `docs/chantiers/etat-chantier-4.md` et
   `docs/chantiers/COORDINATION.md`.
2. `docs/REFERENCE.md` §17 (interface), §18 (sécurité), §20 ; ADR 0015 (VPN et passkeys), 0016, 0030, 0031, 0033.
3. `ui/README.md`, `docs/ACCEPTANCE.md` (lot 4), `docs/reports/jalon-1.2.md` §12 (rôle `tia_ui`, vues).

Présente ta compréhension (dix lignes au plus), les ambiguïtés et le plan détaillé du jalon 4.1. **Attends la
validation du propriétaire avant de coder.**

## 1. Principes

- Interface **responsive** pour ordinateur et téléphone, installable (PWA), thème clair et sombre, accessible.
- **Lecture d'abord** : l'interface ne passe aucun ordre, ne modifie aucune limite et ne contient aucun secret. Une
  proposition touchant au mandat devient un **brouillon** que le propriétaire signe hors de l'interface.
- **Fonctionnalités non opérationnelles clairement identifiées** : tant qu'une API n'existe pas, la vue affiche un
  bandeau « Maquette — données fictives » et des données `SIMULATED` marquées ; aucun chiffre fictif n'est présenté
  comme une mesure.
- Chaque chiffre porte sa provenance (`data_origin`) ; comparaison contrôlée et recherche libre jamais mélangées.

## 1 bis. Exigences UX/UI et outils de conception

Cible (décision du propriétaire, 2026-12-06) : une interface **moderne, professionnelle, intuitive, responsive et
fluide**, proche d'un terminal financier professionnel moderne, avec une identité visuelle propre au projet.

- Priorités : lisibilité des données financières (chiffres alignés, unités et provenance visibles, hiérarchie claire),
  rapidité, accessibilité, cohérence des composants, interactions familières.
- À éviter : interfaces génériques, animations excessives, effets décoratifs inutiles, surcharge visuelle.
- Outils installés par le propriétaire dans Claude, à utiliser quand ils améliorent la qualité :
  - `impeccable` (skill `impeccable:impeccable`) : conception, critique, audit et finition d'écrans d'application,
    tableaux de bord, PWA et système de composants ; outil principal du chantier ;
  - `emilkowalski/skill` (skill `emil-design-eng:emil-design-eng`) : transitions, durées, gestes, ressenti mobile,
    stabilité de la mise en page ; mouvement sobre et utile seulement ;
  - `taste-skill` (skill `taste-skill:design-taste-frontend`) : conçu pour des pages vitrines, pas pour des écrans
    d'application ; à réserver à une éventuelle page de présentation.
- Avant usage, vérifier dans la session que le skill est bien disponible (liste des skills) ; s'il manque, continuer
  sans lui et le signaler dans le fichier d'état.
- Ces outils complètent les exigences du projet et ne les remplacent jamais (provenance affichée, maquettes marquées,
  aucun ordre depuis l'interface, accessibilité).
- Ne leur transmettre aucune donnée sensible : ni clé, ni secret, ni configuration confidentielle, ni donnée de compte
  réelle ; seulement du code d'interface et des données fictives marquées.

## 2. Branches, worktree et intégration

- Worktree : `C:\Users\Administrateur\Downloads\tia-interface` (préparé par la coordination).
- Une branche et une PR par jalon depuis `origin/main` à jour : `lot4/jalon-4.1`, … La première est déjà créée.
- Rebase avant chaque PR ; CI verte ; fusion par le propriétaire seulement. L'ajout d'un job de CI pour `ui/`
  (lint, types, tests, build) est proposé à la coordination.

## 3. Jalons du lot 4

| Jalon | Contenu | Dépend de |
| --- | --- | --- |
| 4.1 | Squelette React et TypeScript (Vite, PWA), système de composants, navigation, thèmes, accessibilité ; **maquettes de toutes les vues** sur données fictives marquées | Rien |
| 4.2 | **API de lecture** FastAPI liée à 127.0.0.1, sous le rôle `tia_ui` (lecture seule prouvée), contrats de réponse typés, client TypeScript généré, tests sans réseau | Jalon 1.2 |
| 4.3 | **Tableau de bord global** ; supervision des traders **A, B et C** (comptes, mandats, budgets, comparaison contrôlée et recherche libre séparées) ; **positions et performances** (registre par compte et mandat, cycles, objectifs, coûts majorés en démo) | 4.2 ; données réelles après 1.5 à 1.7 |
| 4.4 | **Justification des décisions** (intention, motifs, preuves, modèles, refus du contrôle) ; **laboratoire** (expériences, résultats positifs et négatifs, stratégies et statuts, connaissances) | 4.2 ; lots 2 et 3 pour les données |
| 4.5 | **Alertes et incidents**, état des services, intégrité (`traderia db verify`, points de contrôle) ; **sources financières**, **modèles d'IA** et **coûts** (budgets, consommation, alertes) | 4.2 ; 1.9 pour les alertes réelles |
| 4.6 | **Conversation avec le trader IA** (questions, explications, analyses, propositions en brouillon, sans pouvoir d'ordre) | 3.6 |
| 4.7 | **Administration, mandats et autorisations** : brouillons de mandat et de budget à signer, registre des modèles, sources et abonnements (saisie masquée vers le coffre-fort par l'API d'exploitation), **passkeys**, réauthentification des opérations sensibles, CSRF, audit de chaque action, accès par VPN seulement (ADR 0015) ; porte 4 | 1.9, 1.10 |

## 4. Périmètre (fichiers attribués)

- `ui/` (application), `src/traderia/api/` **sauf** `src/traderia/api/ops/` (routes d'exploitation du jalon 1.9,
  chantier 1) : `api/app.py`, `api/read/`, `api/schemas/`, `api/routers.py` (liste explicite des routeurs ; la ligne
  du routeur `ops` est ajoutée par le chantier 1) ; `tests/` correspondants ; `docs/ui/` ;
  `docs/chantiers/etat-chantier-4.md`.
- Vue d'agrégats des files pour `tia_ui` : migration à réserver auprès de la coordination et à présenter au
  propriétaire.

Interdit : tout ordre depuis l'API ou l'interface (import-linter : ni `traderia.mt5` ni `traderia.collect`) ; tout
secret dans le navigateur ; toute commande de retrait, de dépôt ou de transfert ; toute opération sensible depuis la
conversation ou Telegram.

## 5. Ressources

Serveur Vite et Node 24 (0,3 à 0,6 Go). Ne pas le lancer en même temps que la collecte continue et un backtest
lourd. Aucune exposition hors du poste avant les passkeys et le VPN.

## 6. Continuité et compte rendu

`docs/chantiers/etat-chantier-4.md` à jour à chaque jalon, décision ou pause ; compte rendu au format de
`prompts/LOT-1.md` §7.
