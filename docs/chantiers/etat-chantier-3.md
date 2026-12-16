# État du chantier 3 — Market Intelligence Engine et AI Trader (lot 3, jalons 3.1 à 3.8)

Fichier de continuité **propre à ce chantier**, tenu par sa session à chaque fin de jalon, décision du propriétaire
ou pause. Il prime sur la mémoire de la conversation. La coordination le reporte dans `docs/PROGRESS.md`,
`docs/NEXT_STEPS.md` et `CHANGELOG.md`.

| Élément | État |
| --- | --- |
| Prompt | `prompts/CHANTIER-3-*.md` |
| Worktree | `C:\Users\Administrateur\Downloads\tia-intelligence` |
| Branche en cours | `lot3/passerelle-anthropic`, locale, partie de `lot3/moteur-e1-e2` (`210e3cd`) avec `main` `af1206b` |
| PR en cours | Aucune. PR #48 (migration 0011) fusionnée par le propriétaire le 2026-12-14 |
| Autres branches locales | `lot3/moteur-e1-e2`, `lot3/acces-medie-ddl`, `lot3/adr-0041-h24` : textes soumis au propriétaire, ne pas les déplacer |
| Prochain point d'arrêt | Revue de la coordination, puis accord du propriétaire pour publier |

## État au 2026-12-14 : préparation d'Anthropic et journal des décisions

- Passerelle durcie, relevé de tarifs daté, enveloppes branchées, journal durable sur fichier : détail et étapes restantes dans
  `docs/intelligence/anthropic-preparation.md`.
- Décisions du propriétaire : XAUUSD non éligible tant que la couverture des annonces chinoises n'est pas prouvée ; Anthropic seul
  fournisseur éligible ; budgets à zéro ; aucun appel, aucune clé.
- Documentation publique d'Anthropic lue le 2026-12-14 (tarifs, modèles, erreurs, limites), sans compte ni appel à l'API.
- Revue de la coordination du 2026-12-14 (`88a78ff` acceptée), suites données : crédit épuisé reconnu par son message ; or retiré de
  `regions-calendrier.md` ; jeu de réglage distinct, coût par décision utile, abstentions comptées à part.
- **B et C suspendues** à une réponse écrite d'Anthropic. Textes à relire : `validation-humaine-intentions.md`, `journal-decisions-ddl.md`.
- Écrit mais non exécuté, faute de créneau : `test_an_exhausted_envelope_leaves_the_others_open` (PostgreSQL).

## État au 2026-12-13 : migration 0011

- DDL et matrice de droits acceptées par la coordination le 2026-12-12 (`ba790ce`), pour des bases jetables seulement.
  La migration n'est appliquée à aucune base persistante ; `traderia_dev` attend un accord distinct du propriétaire.
- Magasin et lecteur PostgreSQL, refus du caractère NUL : écrits et vérifiés hors ligne
  (`-m "not demo and not integration"`) ; résultat PostgreSQL ci-dessous.
- Déduplication sans référence externe : atomique par verrou consultatif de source, sans changement de DDL ; sémantique
  dans `docs/reports/2026-12-08-chantier-3-proposition-0011.md`.
- Ordre convenu : relance de Docker, vérification du serveur par la coordination, suite complète du chantier 2 sur la
  0010, puis deux étapes ici :
  1. exécution ciblée du 2026-12-13, créneau accordé puis rendu, commit `9c4fe61` : **177 réussis, 1 échec** sur 178
     (journal `logs/0011-targeted-9c4fe61.log`, ignoré par Git). Écart du magasin corrigé ensuite, et le lecteur refuse
     toute lecture si un contenu n'a pas de marque de visibilité. Second créneau, commit `5514328` : **180 réussis sur
     180** (`logs/0011-targeted-5514328.log`) ;
  2. suite complète : la 0010 est arrivée sur `main` le 2026-12-13, la branche est rebasée et la 0011 la suit
     (`down_revision = "0010"`). Conflits résolus en gardant les deux côtés, revus par la
     coordination. Exécution du 2026-12-13 au commit `40e2d52` : **3033 réussis, 1 ignoré** (`test_vault.py:37`, hors
     Windows), 14 min 26. Journal `Documents\tia-journaux\0011-full-40e2d52.log`, sha256
     `f90be80904b103e22b9a84562653eb3551aba8cab7a1bb229b4f54da509aa848`.
- À relire par la coordination : `SourceReadUnavailableError` ajoutée à `core/ports.py` (aucun contrat figé touché) ; une
  source `SUSPENDED` n'est bloquée que pour `ALGORITHMIC_USE` et `TRADING_DECISION`, comme dans la PR #44.
- Incident du 2026-12-08 : `pytest -m "not demo"` a atteint PostgreSQL sans créneau (il inclut les tests d'intégration).
  Le rôle de grappe `tia_sources` a été créé ; la coordination l'a vérifié en lecture seule (sans connexion, sans droit
  dangereux), rien n'est supprimé ici.

## Fait

- 2026-12-07 : cadrage du 3.1 (`docs/intelligence/jalon-3.1-cadrage.md`) **validé par le propriétaire** (Q1 à Q6, D1,
  X1 à X6, ADR 0037, arbitrages de la coordination, accords avec le chantier 2). Implémentation autorisée.
- **Contrats.**
  - `models` et `CostEntry` sont figés (`FROZEN_V1`, 75 modèles).
  - `intelligence` et `decisions` sont en `DRAFT_V0` (16 modèles).
  - Les 91 schémas sont exportés.
- **Interfaces** (`core/ports.py`) : `ModelGatewayPort`, `LabReadPort` et `InMemoryLabReader`, avec filtre
  `recorded_at`.
- **Passerelle** (`traderia.models_gateway`) :
  - routage par rôle, repli tracé, ombre ;
  - grand livre des budgets : réservation atomique, régularisation, alertes à 80 %, `restore` ;
  - garde des secrets, classes de données, régimes temporels, relecture ;
  - sorties structurées nommées ;
  - journal des appels limité aux métadonnées, `CostEntry` par appel.
- **Adaptateurs** : Anthropic, compatibles OpenAI (dont modèles locaux), Google et factice. Ils utilisent `httpx`
  injecté, sans reprise automatique, sans lecture de l'environnement, clé dans un en-tête. Les refus de sécurité sont
  classés.
- **ADR 0037** rédigée et indexée. Mises à jour :
  - `docs/contracts/README.md` ;
  - `config/README.md` ;
  - `docs/runbook/cli-administration.md` ;
  - `docs/intelligence/passerelle-modeles.md` (fonctionnement, hypothèses H-MODELS-01 à 06, reste à faire).
- **Configuration et CLI.** Exemples `config/models/registry.example.yaml` et `budget.example.yaml`, sans secret.
  Commandes `traderia models list|check`, hors ligne.
- **Aucun appel réel payant, aucune connexion à un compte.**
- 2026-12-07 : corrections demandées par la relecture de la coordination, toutes appliquées :
  - **A1, remplacée par l'option C.** `LabReadPort` applique la conjonction stricte `recorded_at <= t` et
    `usable_at(t)` aux connaissances comme aux états de régime. La branche « recalculé » de `RegimeState.usable_at`
    reste interne au laboratoire. Ajouts :
    - `InMemoryLabReader.add_regime(state, recorded_at)`, avec le même contrôle que pour les connaissances ;
    - les cas « publié mais enregistré après t » et « recalculé enregistré après t », tous deux invisibles par le
      port ;
    - la règle énoncée dans le port et dans l'ADR 0037.
  - **A2.** Nouveau réglage `cutoff_margin_calendar_days`, 30 jours calendaires par défaut :
    - il s'ajoute à la date de connaissance avant la comparaison à `as_of` ;
    - une valeur négative empêche le démarrage ;
    - c'est un réglage de la passerelle : le contrat ne change pas ;
    - test aux bornes : 31 janvier plus 30 jours, refusé le 2 mars à 23 h 59, admis le 3 mars à 0 h ;
    - registre d'exemple : on y consigne la date des données d'entraînement la plus tardive que déclare le
      fournisseur.
  - **A3.** Une réponse refusée porte la garantie que son régime demandait, non prouvée, et n'est jamais
    confirmatoire. C'est écrit dans le docstring de `ModelResponse` et dans l'ADR, et testé au niveau de la
    passerelle.
  - **A4.** `import-linter` :
    - la passerelle et les sources n'importent ni `traderia.vault` ni `traderia.lab` ;
    - le laboratoire n'importe pas `traderia.models_gateway` ;
    - le contrat des lecteurs du coffre-fort ne nomme plus la passerelle ni les sources ;
    - 12 contrats, tous respectés.
  - **A5.** Fin de ligne LF dans tous les fichiers modifiés ou nouveaux du diff, vérifiée.
  - **A6.** L'extra `models` (`anthropic`, `openai`, `google-genai`) est retiré de `pyproject.toml`.
    - `uv.lock` régénéré hors ligne : retrait de ces paquets et de leurs dépendances, `httpx2` compris ; aucun paquet
      ajouté ni mis à jour.

## En cours

- 2026-12-08 : **budgets d'IA persistants** (migration 0008), PR #33. Rebasée sur la 0007 du chantier 1 et
  renumérotée sur confirmation de la coordination. Revue de la DDL close. Suite complète verte sur `5166c9f`
  (1866 réussis), dans le créneau PostgreSQL accordé. Limites de confiance de l'autorisation documentées ; contrôle
  d'intégrité (phase 1) prévu en PR séparée.
- 2026-12-08 : **partie 2 du 3.2** sur `lot3/jalon-3.2-b`, non poussée :
  - enregistrements normalisés en brouillon (`core/contracts/financial.py`) ;
  - adaptateurs FRED/ALFRED, DBnomics, CFTC, SEC EDGAR et RSS officiels, testés hors ligne ;
  - normaliseurs sous le droit de transformation ;
  - tableau de validation source par source (`docs/intelligence/validation-sources.md`).
  Aucun appel réel. Revue de coordination favorable (commit `02a7915`) ; suite PostgreSQL à lancer dans un créneau
  demandé à la coordination, puis poussée et PR sur accord du propriétaire.
- 2026-12-08, décisions de coordination pour la suite :
  - 3.3 : l'agent consulte le port des droits (ALGORITHMIC_USE, TRADING_DECISION) en lecture seule, sans dépendance
    vers `control`, `mt5` ou `vault` ; un test prouvera qu'un droit absent empêche la source d'alimenter une décision ;
  - API lecture : les routes vivent dans `src/traderia/api/` (chantier 4), montées sous le rôle de lecture `tia_ui`,
    sans route d'écriture ni déclenchement de collecte ; `traderia.sources` fournit des fonctions de requête ou un
    port typé, sans import de FastAPI ; signatures à convenir avec le chantier 4, coordination en copie ;
  - quarantaine persistante : migration provisoire 0011 (file : 0009 chantier 4, 0010 chantier 2), numéro définitif
    fixé à l'arrivée ; schéma (refus de droits, chaîne de révisions, garde de la 0006, entrée explicite
    `ENVIRONMENT_EXEMPT`) envoyé à la coordination avant écriture.

- 2026-12-07 : PR #19 fusionnée ; branche `lot3/jalon-3.2` partie de `main` `c24b6ea`. Cadrage du 3.2 rédigé
  (`docs/intelligence/jalon-3.2-cadrage.md`, questions Q1 à Q5 au propriétaire) ; proposition de schéma 0005 envoyée à
  la coordination (`docs/reports/2026-12-07-chantier-3-proposition-0005.md`).
- 2026-12-07 : cadrage du 3.2 **validé par le propriétaire** ; implémentation commencée avec des fournisseurs factices
  (décisions en section 10 du cadrage).
- 2026-12-07, partie 1 du 3.2 (commit `b8929ad`) :
  - contrats `sources` candidats au gel, ADR 0038 proposée et soumise à la coordination ;
  - `traderia.sources` : port d'adaptateur, budget de quotas, gestionnaire avec secours et trace, quarantaine
    (option C, révisions), déduplication, fraîcheur, sélection par droits, fournisseur factice ;
  - 39 tests.
- 2026-12-07 : migration 0005 approuvée par la coordination avec des modifications (a à f, consignées dans la
  proposition). La colonne `lab.experiments.model_budget_usd` est accordée par écrit par le chantier 2 (en `numeric` non borné, pour ne jamais arrondir le plafond vers le haut) ; tous les montants de la 0005 passent en `numeric` non borné. Le créneau
  PostgreSQL se demande à la coordination avant la suite d'intégration.
- 2026-12-07 : documents préparés :
  - questions aux fournisseurs payants (`docs/intelligence/questions-fournisseurs-premium.md`), non envoyées ;
  - procédure des essais de sources gratuites (`docs/intelligence/essais-sources-gratuites.md`), aucun appel fait ;
  - articulation des données (`docs/intelligence/articulation-donnees.md`) ;
  - prix vérifiés sur les pages officielles (cadrage §3.6 ; FMP, FinancialJuice et Finnhub illisibles).
- 2026-12-07 : ADR 0038 approuvée sur le principe par la coordination, sous réserve de corrections intégrées avant le
  gel :
  - facturation déclarée (`billing`), et refus de démarrer une source payante tant que le plafond est nul ;
  - droits dans le temps : on retient le plus restrictif des droits à la collecte et des droits actuels
    (`RightsPolicy`) ;
  - contrôleur désigné pour chaque usage (ADR § 6) ; la quarantaine refuse un contenu sans droit de conservation, et
    refuse une chaîne de révisions incohérente (orpheline, branche, autre source, autre type, autre référence) ;
  - dans l'ADR : `acquisition` et non `data_origin` pour distinguer le direct de l'historique ; URL non fiables ;
    barrière de validation de la 0006 reprise en 0007 ; pas d'import manuel au 3.2 ;
  - exemption de la table de quarantaine à prévoir dans la garde d'environnement de la 0003.

  Contrats `sources` passés dans `FROZEN_V1` (le gel prend effet à la fusion par le propriétaire). Suite hors
  intégration : 1385 réussis, 1 ignoré ; ruff, mypy et lint-imports verts ; 92 schémas. La suite d'intégration
  PostgreSQL n'a pas été lancée, faute de créneau, et ces changements ne touchent pas la base.
- 2026-12-07 : approbation finale de l'ADR 0038 et du gel par la coordination, après relecture du diff des contrats.
  Port des usages algorithmique et de trading reporté au 3.3 (accepté). Exemption de la quarantaine par
  `ENVIRONMENT_EXEMPT`, forme soumise avec la 0007. Créneau PostgreSQL : seulement pour la 0005, le chantier 1
  l'occupe pour la 0004.
- 2026-12-07 : règle de numérotation des migrations (coordination, chantier 2, confirmée par le propriétaire) : on
  développe contre la tête de `main` (`down_revision = "0003"`), l'ordre d'arrivée fixe le numéro définitif ; avant la
  demande de fusion : rebase, une seule tête Alembic, suite PostgreSQL d'intégration verte. La 0006 ne dépend plus de
  la 0005. Le numéro 0007 est demandé, pas encore attribué. Revue de la 0005 par la coordination à venir.

- PR du jalon 3.1 ouverte, en attente de la CI et de la fusion par le propriétaire. Rebase sur `main` si la PR #16
  (migration 0002) est fusionnée avant.
- Après la fusion : jalon 3.2 (sources), selon le prompt du chantier et la validation du propriétaire du 2026-12-07.

## Décisions du propriétaire propres au chantier

- 2026-12-06 : préparer le démarrage effectif du Market Intelligence Engine et de l'AI Trader sans attendre la fin du
  connecteur MT5.
- 2026-12-07 : validation du cadrage 3.1 et autorisation d'implémenter. Exigences retenues :
  - **Passerelle.** Bibliothèque d'abord, service isolé avant la démonstration opérationnelle. Adaptateurs Anthropic,
    OpenAI, Google et factice. Un seul modèle actif par rôle, repli tracé, ombre sans influence.
  - **Budgets.** Par requête, jour, rôle et expérience. Alerte à 80 %, refus à 100 %. Réservation atomique, échecs et
    ombre comptés. Aucun contournement par changement de modèle. Coûts d'IA distincts du capital.
  - **Temporalité et données.** Quatre régimes temporels, sans prétendre à la reproductibilité exacte. Vue des refus
    en lecture seule, propres intentions seulement. Aucun secret ni contenu interdit transmis.
  - **Limites.** Aucun appel réel payant à ce stade ; aucune fusion automatique ; mode réel verrouillé.
- 2026-12-07, validation définitive du jalon 3.1 :
  - les six corrections A1 à A6 de la coordination sont validées ;
  - **appels REST avec `httpx` plutôt que les SDK des fournisseurs : choix définitif** ;
  - commit, envoi de la branche et ouverture de la PR autorisés ; fusion par le propriétaire seulement ;
  - l'option C sur la visibilité des connaissances et des régimes est maintenue ;
  - la marge de 30 jours sur la date de connaissance n'est jamais présentée comme une garantie absolue d'absence de
    biais historique ;
  - la passerelle garde une maîtrise explicite des tentatives, des coûts incertains et des appels concurrents ;
  - la migration 0005 et la persistance des budgets d'IA se coordonnent avec la session principale ; elle vient
    après la 0003 et la 0004, et son schéma est envoyé à la coordination avant d'être écrit ;
  - aucun appel payant : fournisseur factice seulement ; aucun abonnement ni service payant ; toute source reste en
    quarantaine, marquée `untrusted`.
- 2026-12-07, orientation du jalon 3.2 (après la fusion du 3.1). À préparer :
  - sources d'actualités financières, calendriers économiques, données macroéconomiques et fondamentales ;
  - informations révisées, déduplication des actualités, disponibilité temporelle, informations contradictoires ;
  - droits d'usage et de transmission, fiabilité et fraîcheur des sources, budgets et limites de consommation.

  Contraintes :
  - l'architecture admet des sources gratuites ou payantes selon leur pertinence et les futurs abonnements ;
  - les capacités, coûts et restrictions des services payants sont présentés au propriétaire avant toute
    souscription ;
  - fournisseurs factices tant que les accès réels ne sont pas autorisés ;
  - aucun appel payant, aucune fusion automatique, aucune activation réelle.

- 2026-12-07, validation du cadrage 3.2 :
  - Q1 : gel des contrats `sources` par l'ADR 0038 après revue de la coordination ;
  - Q2 : `DataOrigin` conservé ; les métadonnées distinguent direct, historique téléchargé, révisé, simulé, XM ;
  - Q3 : appels réels aux sources gratuites autorisés hors CI, après vérification des conditions, de la
    configuration et des limites ; aucune offre payante ni essai à facturation automatique ;
  - Q4 : refus par défaut ; droits distincts de collecte, conservation, transformation, affichage, transmission à
    l'IA ;
  - Q5 : questions aux fournisseurs payants préparées, aucun contact sans accord ;
  - trois paliers validés, aucun budget payant autorisé ; tarifs à vérifier sur les sources officielles ;
  - comptes de démo XM A, B, C créés (100 USD virtuels) ; A connecté (Hedging, XMGlobal-MT5 9) ; préparer
    l'articulation données du courtier, sources, laboratoire et décisions de l'agent ;
  - maintenus : REST + `httpx`, maîtrise des budgets, quarantaine, disponibilité temporelle ; aucun appel IA payant,
    aucune souscription, aucune fusion automatique, aucun trading réel.

## Choix d'implémentation à signaler au propriétaire

- **Appels sans SDK.** Les adaptateurs appellent les API REST officielles avec `httpx`, sans les SDK des fournisseurs
  (ADR 0037, alternatives écartées) :
  - le SDK Anthropic récent repose sur `httpx2` et n'accepte pas le client injecté ;
  - les SDK lisent les clés de l'environnement et font leurs propres reprises.

  L'extra `models` est retiré (A6). Choix confirmé définitivement par le propriétaire le 2026-12-07.
- **`temperature`.** Elle n'est pas transmise à Anthropic : les modèles Claude actuels la refusent (H-MODELS-05).
- **Exemple de registre.** Seuls des modèles Claude y figurent, avec la grille publique relevée le 2026-11-03 et une
  date de connaissance inconnue. Les modèles OpenAI et Google sont à renseigner par le propriétaire depuis les pages
  officielles.
- **Modèle distant sans prix.** Il est refusé au démarrage de la passerelle, faute de quoi son budget ne limiterait
  rien.

## Propositions à la coordination (fichiers transversaux, contrats, migrations, dépendances)

- **Fichiers transversaux modifiés, à relire avant la PR :**
  - `src/traderia/core/contracts/models.py` (figé), `portfolio.py` (`CostEntry` figé), `intelligence.py` et
    `decisions.py` (nouveaux, brouillons), `__init__.py` ;
  - `schemas/` ;
  - `src/traderia/core/ports.py` ;
  - `pyproject.toml` (trois contrats d'import ajoutés, un renommé ; extra `models` retiré) et `uv.lock` ;
  - `src/traderia/cli/app.py` (enregistrement de `traderia models`) ;
  - `docs/adr/README.md`, `docs/contracts/README.md`, `config/README.md`, `docs/runbook/cli-administration.md` ;
  - tests existants adaptés : `tests/contract/test_global_budget_and_portfolio.py` (période instantanée) et
    `tests/contract/test_contracts.py` (`input_origins` désormais obligatoire).
- **Migration 0005, réservée au chantier 3 par la coordination le 2026-12-07** (`down_revision` 0004). Elle porte le
  grand livre des budgets d'IA et la table des appels de modèles ; à écrire avant le service en démo :
  - lignes de réservation écrites avant l'appel ; une réservation non régularisée au redémarrage est imputée en
    entier ;
  - fonctions `SECURITY DEFINER` à `search_path` fixé ;
  - verrous consultatifs par clé, pris dans l'ordre trié, comme la migration 0004 du chantier 1 ;
  - plafonds lus dans la table ;
  - journal des appels en ajout seul, sans contenu ;
  - colonnes `lab_experiment_id` et `model_call_id` sur `tia.costs` ;
  - rôle dédié à la passerelle.
- **Port de budget du laboratoire** (`register_lab_experiment`, lecture du restant), injecté au seul laboratoire. Son
  plafond est lu dans `lab.experiments` (migration 0002) et n'est jamais relevé. Signature à convenir avec le
  chantier 2.

## Tickets ouverts (2026-12-07 : relecture de la coordination, points B ; décision du propriétaire, B3)

- **B1 — Classes de données dérivées des types d'entrée (jalon 3.4).** L'assembleur de requêtes déduit les classes
  de données des types des entrées qu'il assemble, au lieu de les laisser déclarer par l'appelant. Un test le prouve.
- **B2 — Isolation effective (avant la démonstration opérationnelle).** La passerelle devient un service distinct
  sous son propre compte Windows, seul lecteur des clés des fournisseurs. Le plan est dans
  `docs/intelligence/passerelle-modeles.md`, section 8.
- **B3 — Transaction concurrente et rejeu (jalon 3.4, demande du propriétaire du 2026-12-07, transmise par la
  coordination).** À l'intégration des interfaces de lecture et de la mémoire de décision : un test de transaction
  concurrente prouve qu'un rejeu n'exploite jamais une donnée encore invisible à l'instant considéré, c'est-à-dire
  non validée (transaction non engagée, ou `recorded_at` postérieur). Le chantier 2 conçoit la règle côté PostgreSQL
  au jalon 2.3 ; le test du 3.4 s'appuie sur elle. Précisions de la coordination (2026-12-07) :
  - la règle PostgreSQL adoptée est `recorded_at <= t` ET `visible_from <= t` ET `usable_at(t)` (migration 0006 du
    chantier 2, `visible_from` posé à la validation de la transaction) ;
  - la mémoire de décision enregistre le `t` effectivement passé au port, jamais « maintenant » ; le rejeu d'une
    décision relit avec ce même `t`, faute de quoi il ne peut pas être égal au direct ;
  - une lecture en direct à un `t` postérieur à maintenant moins `VISIBILITY_MARGIN` (5 s) est refusée par une erreur
    typée du noyau, que l'agent traduit en abstention. Le chantier 2 l'ajoute au port dans sa PR de la 0006, après
    la fusion de la PR #19.
  - Arbitrage de la coordination (2026-12-07) : une seule PR touche `core/ports.py`, celle du chantier 2 pour la
    0006. Elle porte le `visible_from` facultatif de `InMemoryLabReader` (égal à `recorded_at` par défaut), le cas de
    conformité « `recorded_at <= t` mais `visible_from > t` → invisible », la garde `VISIBILITY_MARGIN` et son
    erreur typée. Le chantier 3 relit la partie conformité ; la coordination relit le noyau. Pas de branche du
    chantier 3 sur ce sujet.

## Questions en attente

- (aucune pour le 3.1)
- Résolue le 2026-12-07 : appels REST directs avec `httpx` plutôt que les SDK, choix définitif du propriétaire.
- Résolue le 2026-12-07 : la visibilité des `RegimeState` dans `LabReadPort`. La coordination a arbitré l'option C
  (conjonction stricte ; branche « recalculé » interne au laboratoire), sans modifier l'ADR 0035.

## Anomalies ouvertes

- (aucune)

## Résultats de tests réellement exécutés (2026-12-07)

Après le rebase sur `origin/main` `f0f460a` (commit du jalon 3.1) :
- `pytest -m "not demo and not integration"` : 1322 réussis, 1 ignoré (`test_vault.py:37`, hors Windows), 201
  désélectionnés.
- `ruff check .` : aucun constat ; `ruff format --check .` : 322 fichiers conformes.
- `mypy` strict : aucun problème sur 209 fichiers.
- `lint-imports` : 12 contrats respectés, 0 rompu.
- `scripts/export_schemas.py` : 91 schémas, aucun écart avec le commit.
- `uv lock --check --offline` : cohérent.
- Suite PostgreSQL : confiée à la CI ; aucune migration modifiée.

Après les corrections A1 à A6, avant le rebase :
- `pytest -m "not demo and not integration"` : 1137 réussis, 1 ignoré (`test_vault.py:37`, hors Windows), 101
  désélectionnés.
- `ruff check .` : aucun constat ; `ruff format --check .` : 291 fichiers conformes.
- `mypy` strict : aucun problème sur 181 fichiers.
- `lint-imports` : 12 contrats respectés, 0 rompu.
- `scripts/export_schemas.py` : 91 schémas écrits.
- `uv lock --check --offline` : cohérent.
- Aucune fin de ligne CRLF dans les fichiers du diff.
- Suite PostgreSQL (`integration`) non lancée : aucune migration écrite. Le créneau est à demander à la coordination
  avant la migration 0005.

Avant les corrections :
- Après la réponse au chantier 2 : `tests/unit/test_models_budget_ledger.py`, 12 réussis (budget du laboratoire
  fixé à l'enregistrement, 0 admis).
- `pytest -m "not demo and not integration"` : 1128 réussis, 1 ignoré (`test_vault.py:37`, hors Windows), 101
  désélectionnés.
- `ruff check .` : aucun constat ; `ruff format --check .` : 291 fichiers conformes.
- `mypy` (strict, `src`, `tests`, `scripts`) : aucun problème sur 181 fichiers.
- `lint-imports` : 11 contrats respectés, 0 rompu.
- `scripts/export_schemas.py` : 91 schémas écrits.
- Suite PostgreSQL (`integration`) non lancée : aucune migration modifiée ; créneau à demander si la coordination
  l'exige.
