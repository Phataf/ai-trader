# ADR 0037 — Gel des contrats de la passerelle de modèles et des coûts d'IA (v1)

Statut : **acceptée** le 2026-12-07 par le propriétaire (validation du cadrage du jalon 3.1). Le gel prend effet à la
fusion de la PR du jalon 3.1, après relecture de la coordination et du chantier 2.

Complète les ADR 0010 et 0034 (provenance), 0020 (indépendance des durées), 0030 (expériences indépendantes et vue
consolidée), 0031 (comparaison A/B/C) et 0035 (contrats du laboratoire). Cadrage :
`docs/intelligence/jalon-3.1-cadrage.md` ; fonctionnement et hypothèses : `docs/intelligence/passerelle-modeles.md`.

## Contexte

L'AI Trader (lot 3) et l'AI Research Lab (lot 2) appellent des modèles d'IA de plusieurs fournisseurs. Les contrats
`models` étaient des brouillons v0. Le chantier 2 attendait une interface stable pour ses appels de recherche, et la
vue consolidée (ADR 0030) attendait des coûts d'IA imputables par expérience.

Le propriétaire a fixé les exigences suivantes.

- **Interface.** Une interface commune au laboratoire et à l'agent, extensible à d'autres modèles (finance, locaux)
  sans réécrire la logique de décision. Un seul modèle principal actif par rôle, avec un repli contrôlé et tracé, et
  un mode ombre sans influence.
- **Budgets.** Des budgets par requête, par jour, par rôle et par expérience, avec réservation atomique avant l'appel.
  Les échecs, les nouvelles tentatives et les appels en ombre sont comptés, et changer de modèle ne contourne rien.
- **Régimes temporels.** Quatre régimes distingués, sans jamais prétendre reproduire à l'identique une génération
  distante.
- **Sécurité des données.** Aucun secret ni contenu interdit transmis, et des journaux techniques limités aux
  métadonnées.

## Décision

### 1. Contrats figés (v1)

Les onze contrats suivants entrent dans `FROZEN_V1` (`src/traderia/core/contracts/models.py` et `portfolio.py`) :
- `ModelCapabilities` ;
- `ModelRegistryEntry`, `ModelRegistry` ;
- `ModelBudgetPolicy` ;
- `ToolSpec`, `ToolCall`, `ChatMessage` ;
- `ModelRequest`, `ModelResponse` ;
- `ModelCallRecord` ;
- `CostEntry`.

Les schémas sont exportés dans `schemas/`. Les autres contrats suivent ce régime :
- `sources` reste en brouillon jusqu'au jalon 3.2 ;
- `intelligence` (`IntelligenceFact`, `IntelligenceSnapshot`, …) et `decisions` (`AgentDecision`, `DecisionOutcome`,
  …) entrent dans `DRAFT_V0`, à figer avant le jalon 3.6 ;
- `TradingExperimentResult` et `PortfolioReport` restent en brouillon (ADR 0030).

Points saillants du contrat :

- **Registre.**
  - `knowledge_cutoff` est obligatoire et explicite : `None` signifie « inconnue ».
  - Un modèle distant déclare une référence de coffre-fort (`secret_ref`), jamais une clé.
  - Un modèle `local` est servi sur la boucle locale.
  - `base_url` ne contient ni identifiant, ni requête, ni fragment ; le HTTP en clair n'est admis que sur la boucle
    locale.
  - Un seul modèle `ACTIVE` par rôle. Les replis existent, ne sont pas retirés, partagent le rôle et ne bouclent pas.
- **Requête.**
  - `input_origins` est obligatoire ; la provenance de la réponse est la plus faible des entrées.
  - `temporal_mode` et `as_of` (instant simulé) ; `replay_of` pour une relecture.
  - `response_schema_id` désigne un schéma de sortie nommé, connu de la passerelle, jamais un JSON Schema arbitraire.
  - `budget_usd_max` couvre toutes les tentatives et tous les replis.
  - Deux identifiants distincts et exclusifs : `experiment_id` (`Slug`, expériences de trading A/B/C) et
    `lab_experiment_id` (UUID de préenregistrement du laboratoire).
  - Un contenu externe (`untrusted`) n'est jamais un message système ; un résultat d'outil est toujours `untrusted`.
- **Réponse.**
  - Elle porte le modèle exact (`provider_model_id` rapporté par le fournisseur), `model_knowledge_cutoff`, `as_of`,
    les jetons (dont ceux du cache), le coût de toutes les tentatives, `attempts` et `fallback_from`.
  - Elle porte aussi `temporal_guarantee` et les empreintes `request_sha256` et `parameters_sha256`.
  - Une garantie `VERIFIED_CUTOFF` n'est admise sur une réponse aboutie que si la date de connaissance précède `as_of`.
    Sur une réponse refusée, la garantie est celle que le régime demandait, non prouvée ; une réponse refusée n'est
    jamais confirmatoire (`confirmatory` exige une réponse aboutie).
- **Journal d'appel.** `ModelCallRecord` décrit une tentative :
  - il ne porte aucun contenu, seulement des métadonnées et des empreintes ;
  - facturation `BILLED`, `NOT_BILLED` (coût nul) ou `UNCERTAIN` (coût égal à la réservation) ;
  - un dépassement de la réservation est enregistré tel quel (`overrun`), jamais masqué.
- **`CostEntry`.** Les changements restent compatibles avec la contrainte de la migration 0001 :
  - une écriture par appel ;
  - nouvelle portée `LAB_EXPERIMENT` avec `lab_experiment_id` ;
  - `model_call_id`, réservé aux coûts d'IA ;
  - `period_end >= period_start` : une période instantanée est admise.

### 2. Une interface, une bibliothèque d'abord

`ModelGatewayPort.complete(request) -> ModelResponse` (`core/ports.py`) est l'interface unique de l'agent et du
laboratoire. Elle remplace le `ResearchModelPort` prévu au jalon 2.6. Au jalon 3.1, la passerelle est une bibliothèque
(`traderia.models_gateway`). Elle devient un service isolé, détenteur exclusif des clés, avant la démonstration
opérationnelle.

Lecture du laboratoire par l'agent : `LabReadPort`, dont `InMemoryLabReader` est la référence de conformité. Une
révision n'est visible qu'une fois enregistrée (`recorded_at`, horloge de la base). Le port applique la même règle
stricte aux connaissances et aux états de régime : visible à l'instant `t` si et seulement si `recorded_at ≤ t` et
`usable_at(t)`. La branche « recalculée » de `RegimeState.usable_at` est interne au laboratoire : elle n'est jamais
servie par le port. Le chantier 2 l'implémente sur son stockage.

### 3. Routage, repli et ombre

- **Modèle utilisé.** Sans `model_ref`, la passerelle prend le modèle actif du rôle. Une requête qui n'est pas en ombre
  ne peut nommer qu'un modèle actif. Une requête en ombre nomme le modèle comparé ; sa réponse n'est jamais
  confirmatoire et n'influence aucune décision.
- **Refus de politique.** Ils ne déclenchent jamais de repli : rôle, classes de données, capacités, garantie
  temporelle, secret, schéma inconnu.
- **Échec du fournisseur.**
  - Un échec transitoire est retenté avec un délai croissant.
  - Un échec persistant passe au repli déclaré (`fallback_model_ref`), si `allow_fallback` le permet.
  - Le repli doit lui-même satisfaire toute la politique et offrir la même garantie temporelle ; sinon, il est ignoré.
  - Chaque tentative est journalisée avec `fallback_from`.

### 4. Budgets

Garanties de l'interface `BudgetLedger`, pour toute implémentation :

1. **Réservation atomique.** Avant chaque tentative, la passerelle réserve le coût maximal estimé. L'estimation est un
   majorant : un jeton d'entrée couvre au moins un octet UTF-8, et la sortie est bornée par `max_output_tokens`. Tous
   les plafonds visés sont vérifiés dans la même opération atomique :
   - global journalier ;
   - par rôle ;
   - par expérience de trading ;
   - ombre ;
   - expérience du laboratoire, sur toute sa vie.

   N appels concurrents ne dépassent donc jamais un plafond.
2. **Tous modèles confondus.** Un plafond porte sur l'engagé (consommé + réservé), tous modèles et fournisseurs
   confondus. Changer de modèle ou de fournisseur ne contourne rien.
3. **Régularisation.** Elle a lieu une fois, au coût constaté. En cas d'échec, l'imputation suit la facturation :
   - refus constaté avant traitement : coût nul ;
   - facturation incertaine (délai dépassé, coupure, erreur 5xx) : réservation entière ;
   - interruption du service pendant l'appel : réservation entière.

   Les nouvelles tentatives et les appels en ombre consomment le budget.
4. **Jours UTC.** Les jours sont ceux de l'horloge injectée.
5. **Budget du laboratoire.** Il est enregistré une fois, depuis `ExperimentSpec.model_budget_usd`, et ne s'augmente
   pas. Une expérience non enregistrée est refusée. Un plafond d'ombre nul refuse toute ombre.
6. **Alertes.** Une alerte est émise à 80 %, une fois par plafond. Le refus intervient à 100 %.
7. **Persistance.** Le grand livre en mémoire n'est pas durable. Il se reconstruit depuis le journal des appels
   (`restore`). Un service qui exige un grand livre durable refuse de démarrer sans lui. Le grand livre PostgreSQL
   viendra avec une migration réservée auprès de la coordination.

Les coûts d'IA sont des coûts de fonctionnement :
- ils sont enregistrés un par un (`CostEntry`, `estimated=True` tant que la facture n'est pas rapprochée) ;
- ils ne sont jamais imputés au capital de 100 USD d'une expérience, ni à son budget de perte, ni à ses résultats de
  trading.

### 5. Régimes temporels et reproductibilité

| Régime | Garantie | Usage |
| --- | --- | --- |
| `PROSPECTIVE` | `LIVE` | Décision en direct (démo) ; mesure prospective |
| `HISTORICAL_EVALUATION` | `VERIFIED_CUTOFF` | Évaluation historique : refusée (`CUTOFF_REFUSED`) si la date de connaissance est inconnue ou si, augmentée de la marge, son jour entier ne précède pas `as_of` |
| `RETROSPECTIVE_ANALYSIS` | `LOOKAHEAD_POSSIBLE` | Analyse d'un passé avec un modèle récent : exploration seulement, jamais une preuve confirmatoire |
| `DECISION_REPLAY` | `RECORDED` | Relecture d'une réponse enregistrée : aucune nouvelle génération, aucun coût |

**Marge sur la date de connaissance.** Les dates déclarées par les fournisseurs sont approximatives. Le registre
consigne la date des données d'entraînement la plus tardive que le fournisseur déclare ; la passerelle exige en plus
une marge, réglage `cutoff_margin_calendar_days` (30 jours calendaires par défaut, jamais négatif). C'est un réglage
de la passerelle, non un champ de contrat : la garantie `VERIFIED_CUTOFF` du contrat reste la condition minimale
(jour entier de la date de connaissance avant `as_of`), la passerelle est plus stricte. La marge réduit le risque
d'anticipation, elle ne le supprime pas : une date déclarée peut être inexacte, un modèle peut avoir été mis à jour
sans changer d'identifiant, et un savoir général postérieur peut subsister. Une évaluation historique n'est jamais
présentée comme exempte de biais d'anticipation ; seul le régime `PROSPECTIVE` le garantit.

La passerelle conserve, pour chaque appel :
- la version exacte du modèle ;
- les paramètres (empreinte des paramètres, du schéma et des outils) ;
- l'empreinte des entrées ;
- les métadonnées de la réponse.

Elle ne prétend pas qu'un modèle distant reproduira la même génération : seule la relecture d'une réponse enregistrée
est reproductible.

### 6. Données et secrets

- **Classes de données.** Chaque modèle déclare les classes de données qu'il peut recevoir. Une classe non autorisée
  est refusée avant tout envoi. `ACCOUNT_STATE` et `OWNER_CONVERSATION` ne sont autorisées que sur décision explicite
  du registre.
- **Garde des secrets.** Elle refuse toute requête qui contient une valeur secrète détenue par la passerelle
  (comparaison exacte) ou un motif de clé connu (`SECRET_PATTERNS`). Elle vérifie les messages, les arguments et les
  descriptions d'outils, l'objet et la corrélation. Le motif du refus ne cite jamais la valeur trouvée.
- **Clés.** Elles viennent uniquement du `SecretStore`. Les adaptateurs appellent les API REST officielles avec un
  client `httpx` injecté, plutôt que les SDK des fournisseurs :
  - aucune lecture de clé dans l'environnement ;
  - aucune reprise automatique qui doublerait un appel facturé ;
  - ni proxy ni redirection implicites ;
  - la clé dans un en-tête, jamais dans l'URL.
- **Contenus externes et résultats d'outils.** Ils sont balisés comme données (`<donnees_non_fiables>`, balises
  internes neutralisées) et précédés d'une consigne qui les déclare non exécutables.
- **Journaux techniques.** Ils ne contiennent que des métadonnées. Les échanges complets sont conservés à part
  (`ResponseArchive`), selon les droits d'usage et la confidentialité.
- **Règle des sources.** Le laboratoire et les sources vérifient la licence avant d'envoyer des données externes
  (`DatasetLicence.ai_transmission`, `LicenceRights`).

### 7. Règles d'import

Trois contrats `import-linter` s'ajoutent :
- l'agent n'importe ni `lab`, ni `models_gateway`, ni `sources` ; il passe par les ports du noyau, câblés par un point
  de composition ;
- la passerelle et les sources n'importent ni `control`, ni `mt5`, ni `agent`, ni `vault`, ni `lab` : la passerelle
  reçoit un `SecretStore` du point de composition et n'importe pas le coffre-fort ;
- le laboratoire n'importe pas `models_gateway` : il appelle les modèles par `ModelGatewayPort`.

Ces contrats sont une garde d'architecture, non une frontière de sécurité. Ils ne remplacent ni l'isolation des
processus, ni les droits en base, ni la séparation des secrets, qui viennent avec le service de passerelle et les rôles
PostgreSQL.

### 8. Refus du contrôle et abstention

L'agent lit en lecture seule les refus de ses **propres** intentions (décision D1) : statut des décisions de risque et
de conformité, et `CheckResult`. La vue et ses droits viennent au jalon 3.5 ou 3.6, avec la coordination. Il n'a accès
à aucune clé, commande exécutable, mandat modifiable, certificat ou mécanisme capable de neutraliser un contrôle.

Une intention refusée ne peut pas être resoumise en variante pour contourner la règle qui l'a refusée. L'agent peut
s'abstenir (`ABSTAIN`) ou demander une intervention humaine (`ESCALATE`).

## Conséquences

- Le laboratoire appelle `ModelGatewayPort` avec les rôles `RESEARCH` et `EVALUATION` :
  - `lab_experiment_id` = UUID de préenregistrement ;
  - `run_id` dans `correlation_id` ;
  - `as_of` = fin de la fenêtre de données.

  Un refus de budget lui revient en `BUDGET_REFUSED`.
- **Ajout ou changement de contrat.** Ajouter un fournisseur, un modèle local ou un modèle financier ne change ni les
  contrats ni la logique de décision : une entrée de registre et, au besoin, un adaptateur. Tout changement des
  contrats gelés passe par une ADR et une montée de version.
- **Restent à faire :**
  - le grand livre PostgreSQL et la table des appels (migration à réserver) ;
  - l'archive persistante des échanges ;
  - le service HTTP isolé ;
  - la vue des refus ;
  - le rapprochement des factures (hypothèses `H-MODELS-01` à `04`).

## Alternatives écartées

- **SDK des fournisseurs.** Ils lisent les clés de l'environnement par défaut et retentent d'eux-mêmes. Leur forme
  d'échange est plus difficile à vérifier sans réseau. L'extra `models` qui les déclarait est retiré du projet ; les
  adaptateurs n'utilisent que `httpx`, déjà épinglé.
- **JSON Schema arbitraire dans la requête.** Il obligerait à ajouter un validateur générique et laisserait un appelant
  imposer n'importe quel schéma. Les schémas nommés (modèles Pydantic enregistrés) sont validés par la passerelle.
- **Imputation après l'appel.** Des appels concurrents pourraient dépasser un plafond. La réservation préalable
  l'interdit.
- **Budget par fournisseur.** Changer de fournisseur contournerait le plafond. Les plafonds portent sur tous les
  modèles.
- **Un seul identifiant d'expérience.** Les expériences de trading (slug) et celles du laboratoire (UUID) n'ont ni le
  même cycle de vie ni le même budget. Deux champs typés et exclusifs évitent toute confusion.
