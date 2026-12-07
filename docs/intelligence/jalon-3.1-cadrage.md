# Jalon 3.1 — Compréhension, ambiguïtés, contrats à stabiliser et plan

Chantier 3 (Market Intelligence Engine et AI Trader), 2026-12-07. Document soumis à la validation du propriétaire :
**aucun contrat n'est modifié et aucun code n'est écrit avant cette validation.**

Base : `lot3/jalon-3.1` alignée sur `main` `b9027c5` (PR n°14 incluse), worktree `tia-intelligence`.

## 0. Arbitrages de la coordination reçus (2026-12-07)

La session de coordination a confirmé le démarrage au 3.1 et les dix points M1 à M4, S1 à S3, P1, R1, R2. Ses
arbitrages sont dans `COORDINATION.md` § 5 bis, « Arbitrages pour le chantier 3 » (branche `coord/contrats-v2`,
PR n°15, non fusionnée). Ils sont intégrés ci-dessous :

- gel de `models` par l'ADR du chantier, avec `as_of`, `input_origins` et le test de garde des secrets ;
- gel de `CostEntry` au 3.1, **une `CostEntry` par appel**, plafonds tenus avant l'appel, compteur commun avec le
  laboratoire ;
- nouveau contrat d'import pour la passerelle et les sources ;
- intentions `AGENT` ou `HYBRID` seulement, `data_origin` tiré du port de marché, dépôt par un port en ajout seul ;
- test d'anticipation obligatoire pour chaque lecture de l'agent ;
- ressources : tests ciblés et `pytest -m "not demo and not integration"` ; suite PostgreSQL sur créneau demandé.

**Décisions de la coordination sur les propositions du chantier** (`COORDINATION.md` § 5 bis, commit `82ad009`,
PR n°15) :

| Point | Décision |
| --- | --- |
| Numéro d'ADR | 0036 est prise (décisions signées de statut des stratégies). Le gel de `models` est l'**ADR 0037**. |
| D1, refus du contrôle | **Accepté.** Vue en lecture seule des refus des **propres** intentions de l'agent : statut des décisions de risque et de conformité, `CheckResult` (`rule_id`, `passed`, `detail`). Exclus : commandes, mandats, certificats, arrêt d'urgence, décisions visant d'autres émetteurs. Vue et droits au 3.5 ou 3.6, avec la coordination. |
| X1, `ModelGatewayPort` | **Accepté.** Nouvelle section de `core/ports.py`, écrite par le chantier 3, relue par le chantier 2 et la coordination avant la PR. Remplace le `ResearchModelPort` prévu au 2.6. |
| X2, `LabReadPort` | **Accepté sur le principe.** Signature à convenir avec le chantier 2, qui l'implémente sur le stockage du laboratoire. D'ici là, double de test `SIMULATED`. |
| X3, règles d'import | **Accepté.** Dans la PR du 3.1 : la passerelle et les sources n'importent ni `control`, ni `mt5`, ni `agent` ; l'agent n'importe ni `lab`, ni `models_gateway`, ni `sources` (ports du noyau, câblés par un point de composition). |
| X5, intelligence et mémoire | **Accepté en `DRAFT_V0`** (`intelligence.py`, `decisions.py`), gelés avec P1 avant le 3.6. Provenance (`data_origin` ou `input_origins`) et instants de disponibilité obligatoires ; `AgentDecision` écrite une fois, `DecisionOutcome` en ajout seul, citant `state_id`, connaissances, appels de modèles et provenances ; aucun secret. Inscrits dans `DRAFT_V0`, schémas exportés. |
| X6, `CostEntry` | **Deux champs typés** exclusifs, selon `scope` : `experiment_id` (`Slug`, expériences de trading) et `lab_experiment_id` (UUID, expériences du laboratoire). À régler avec le chantier 2 avant le gel. |

**Réponses du chantier 2 sur `ModelGatewayPort`** (2026-12-07) : accord.

- Clé de budget : `ExperimentSpec.experiment_id` (UUID de préenregistrement) ; toutes les exécutions d'une expérience,
  y compris interrompues, consomment le même `model_budget_usd`.
- Plafond global du laboratoire : un plafond journalier sur les rôles `RESEARCH` et `EVALUATION`, sans nouvelle clé.
  Un refus de budget revient en `BUDGET_REFUSED` ; le laboratoire enregistre alors un résultat `ABORTED`.
- Rôles : `RESEARCH` et `EVALUATION` suffisent (la génération d'hypothèses relève de `RESEARCH`).
- `LAB_KNOWLEDGE` accepté. Le laboratoire vérifie lui-même `DatasetLicence.ai_transmission` avant d'envoyer des
  données `EXTERNAL_HISTORICAL` ; l'historique FTMO abandonné n'est jamais transmis.
- `complete()` synchrone convient ; une API par lots pourra s'ajouter plus tard.
- Rejeu : le laboratoire fixe `as_of` à la fin de la fenêtre de données de l'expérience.
- `LabReadPort` : `docs/lab/interface-lot3.md` arrive avec la PR 2.2. Tables de la migration `0002` prêtes ; le test de
  conformité filtrera aussi sur `recorded_at <= t` (horloge de la base) contre toute révision rétroactive.

## 1. Compréhension du chantier

1. L'AI Trader décide seul, dans son mandat : quel instrument, quelle stratégie, quel horizon, quand, et s'il vaut
   mieux s'abstenir. Il peut sortir de la bibliothèque déterministe (ADR 0031).
2. Sa seule sortie est un `TradeIntent` ou un `ManagementIntent` publié sur `control.intents`. Le Risk Engine et le
   Compliance Engine l'acceptent ou le refusent. L'agent n'a ni clés, ni commandes signées, ni accès au courtier.
3. Il observe par des ports en lecture : marché (`MarketStore.as_of`), sources en quarantaine, régimes et connaissances
   du laboratoire, état du mandat et du budget, décisions et refus du contrôle.
4. Toute information porte sa provenance, sa date de disponibilité effective, sa fiabilité et sa durée de validité.
   Un lecteur placé à l'instant t ne voit que ce qui était connaissable à t.
5. Les modèles d'IA passent par une passerelle unique, quel que soit le fournisseur. Elle tient un registre, applique
   les budgets, valide les sorties et journalise chaque appel sans secret. Par défaut, un seul modèle décide par rôle.
6. Une information absente, une réponse invalide ou un contexte incohérent mènent à l'abstention, jamais à un ordre
   par défaut.
7. Le 3.1 gèle les contrats `models` et livre la passerelle : registre, adaptateurs, fournisseurs factices, budgets,
   validation, reprise, journal rédigé. Aucun appel réseau en CI, aucun appel payant.
8. B (hybride) et C (agent) s'évaluent contre A (déterministe), dans les mêmes conditions : 100 USD virtuels, même
   budget de perte. Les rendements visés sont des repères, jamais des échéances.

## 2. Ambiguïtés réellement importantes (décision du propriétaire)

| N° | Question | Recommandation |
| --- | --- | --- |
| Q1 | **Relecture des points transversaux.** Ports du noyau, `CostEntry`, `__init__.py`, règles d'import. | **Résolu** : une session de coordination distincte (« Principal ») les relit ; ses arbitrages du 2026-12-07 sont repris au § 0. Je ne touche aux fichiers transversaux qu'après son accord et le tien. |
| Q2 | **Périmètre du gel au 3.1.** Selon la roadmap, le 3.1 gèle `models`, et le 3.2 gèle `sources`. Tu demandes d'examiner aussi `sources`, `portfolio`, les intentions, la mémoire et l'intelligence. | Geler au 3.1 `models` et `CostEntry` (M4). Présenter dès maintenant les changements de `sources` (§ 3.2), mais ne les geler qu'au 3.2. Créer les contrats d'intelligence (§ 3.4) et de mémoire décisionnelle (§ 3.5) en **brouillons v0**, gelés aux jalons 3.3 et 3.5. |
| Q3 | **Passerelle : service HTTP ou bibliothèque ?** L'ADR 0012 prévoit un service `traderia-models`, seul détenteur des clés (`POST /v1/complete`). | Au 3.1, l'agent dépend d'un port du noyau (`ModelGatewayPort`). Le cœur de la passerelle est une bibliothèque, testée en mémoire. Le service HTTP local arrive avant le branchement en démo (3.8), quand il y aura de vraies clés. L'agent ne détient jamais de clé, ni dans un mode ni dans l'autre. |
| Q4 | **Validation des sorties structurées.** Le brouillon accepte un schéma JSON arbitraire, ce qui demanderait la dépendance `jsonschema` (absente). | Utiliser des **schémas nommés** : des modèles Pydantic enregistrés dans le code (`response_schema_id`). La passerelle en déduit le schéma JSON envoyé au fournisseur, puis valide la réponse. Aucune nouvelle dépendance. |
| Q5 | **SDK des fournisseurs.** `anthropic`, `openai` et `google-genai` sont déjà déclarés et épinglés (extra `models`). | Les utiliser avec un client `httpx` injecté (transport factice en test, `pytest-socket` actif). La clé est toujours passée explicitement depuis `SecretStore`, jamais lue dans une variable d'environnement. Un test le vérifie. |
| Q6 | **Contenu des appels.** Le journal doit être rédigé : jamais de contenu d'abonnement dans les journaux. Mais la mémoire décisionnelle et les rejeux ont besoin des prompts et des réponses. | Journal structlog : empreintes et métadonnées seulement. Contenus complets conservés à part, dans la mémoire décisionnelle (base, droits restreints, 3.5), si la licence de la source autorise le stockage. |

## 3. Contrats : état et modifications proposées avant le gel

Les dix points de coordination de `COORDINATION.md` § 5 bis sont repris par leur numéro.

### 3.1 `models` (gel au 3.1, ADR 0037 proposée)

| Contrat | Modification | Raison |
| --- | --- | --- |
| `ModelRequest` | `as_of: UtcDatetime \| None` : instant simulé d'un rejeu. Le routeur refuse un modèle dont la date de connaissance (`knowledge_cutoff`) est postérieure à `as_of`. | **M1** |
| `ModelRequest` | `input_origins: tuple[DataOrigin, ...]` (au moins une) : la provenance des données fournies au modèle. | **M2** |
| `ModelRequest` | `budget_scope` : rôle, expérience de trading (`trader-b`, `trader-c`) ou expérience du laboratoire (UUID de `ExperimentSpec`). | **M4** |
| `ModelRequest` | `tools: tuple[ToolSpec, ...]` (nom, description, schéma d'entrée). Le gel sans outils imposerait une v2 dès le 3.6. | Analyse par outils de C (REFERENCE § 10) |
| `ModelRequest` | `response_schema_id: Slug \| None` en plus de `response_json_schema` ; empreinte du schéma vérifiée. | Q4 |
| `ModelRequest` | `decision_id: UUID \| None` en plus de `correlation_id`. | Coût par décision, mémoire (3.5) |
| `ModelRequest` | Règles : contenu `untrusted` jamais en message système (existe déjà) ; résultats d'outils toujours `untrusted` ; classes de données déclarées et refusées si le modèle ne les accepte pas (`allowed_data_classes`). | **M3** |
| `ChatMessage` | `role: "tool"` exige `tool_call_id` ; `untrusted` forcé à vrai pour `tool`. | Injection |
| `ModelResponse` | `status` : `OK`, `INVALID_OUTPUT`, `TIMEOUT`, `PROVIDER_ERROR`, `BUDGET_REFUSED`, `DATA_CLASS_REFUSED`, `CUTOFF_REFUSED`, `SECRET_REFUSED`. Un échec est une réponse typée, que l'agent traduit en abstention. | Abstention (§ 7 de ta demande) |
| `ModelResponse` | `data_origin` = provenance la plus faible de `input_origins`. Une analyse tirée de données `SIMULATED` reste `SIMULATED` et n'alimente jamais une décision opérationnelle. | **M2**, ADR 0034 § 4 |
| `ModelResponse` | `tool_calls`, `cached_input_tokens`, `attempts`, `fallback_from: ModelRef \| None`, `shadow`, `cost_estimated: bool`. | Traçabilité, coûts, repli |
| `ModelRegistryEntry` | `capabilities` (sortie structurée, outils, cache, contexte, sortie maximale) ; prix des jetons en cache ; `daily_budget_usd` ; `fallback_model_ref` ; `knowledge_cutoff` obligatoire pour un `LLM` ; `secret_ref` obligatoire pour un fournisseur distant, interdit pour `local` et `internal`. | Capacités déclarées, repli, M1 |
| `ModelRegistry` (nouveau) | Ensemble versionné des entrées. Au plus un modèle `ACTIVE` par rôle (les autres en `SHADOW`), repli de même rôle, aucune boucle de repli. | Frugalité (ADR 0019) |
| `ModelBudget` (nouveau) | Plafonds par jour, par rôle et par expérience ; alerte à 80 %, coupure à 100 %, appliquées avant l'appel. | Budgets, REFERENCE § 20 |
| `ModelCallRecord` (nouveau) | Journal d'un appel sans contenu : identifiants, rôle, modèle, classes de données, empreintes du prompt et de la réponse, jetons, coût, latence, statut, ombre, décision, expérience. | Journal rédigé (Q6) |
| `DataClass` | Ajouter `LAB_KNOWLEDGE` (connaissances, résultats et synthèses du laboratoire ; interne, avec provenance, jamais de données de compte ni de secret). Accepté par le chantier 2. | Classes autorisées par rôle (**M3**) |

**M3, aucun secret dans une requête** : la passerelle refuse toute requête qui contient une valeur détenue par son
`SecretStore` (comparaison exacte) ou un motif de clé connu. La réponse est alors `SECRET_REFUSED`, sans contenu
journalisé. Un test le prouve pour chaque adaptateur.

### 3.2 `sources` (présentées maintenant, gel au 3.2)

| Contrat | Modification | Point |
| --- | --- | --- |
| `SourceItem` | `available_at` (en pratique `fetched_at`), distinct de `published_at` ; `backfilled: bool` (un élément rattrapé après coup ne sert qu'à l'exploration dans un rejeu) ; `data_origin` (`SIMULATED` pour les fournisseurs factices) ; `valid_until` ; `reliability` (niveau de la source) ; `supersedes` (corrections) ; `untrusted: Literal[True]`. | **S1**, **S2** |
| `LicenceRights` | Même sémantique que `DatasetLicence` du laboratoire : preuve citée, `checked_at`, `checked_by` (`OWNER` obligatoire pour la conservation et l'exploitation), redistribution et affichage distincts. Le cas FTMO sert de référence. | **S3** |
| `SourceDescriptor` | Types de données servis, niveau (primaire, secondaire), budget mensuel avec seuils 80 % et 100 %, source de secours par type, fiabilité a priori. | Abonnements |
| Données structurées (nouveaux) | `EconomicEvent` (généralise `CalendarEvent`, figé, à plusieurs sources) ; `MacroObservation` avec **millésime** (valeur publiée à une date, puis révisée), pour ne jamais rejouer une valeur révisée avant sa publication ; `PositioningReport` (CFTC). | Données macro, calendriers, sans anticipation |

### 3.3 `portfolio`

- **`CostEntry` (M4, gel au 3.1)** : **une écriture `AI_MODEL` par appel** (arbitrage de la coordination), période =
  début et fin de l'appel, `estimated` tant que la facture n'est pas rapprochée. Les plafonds par requête, par jour,
  par rôle et par expérience sont appliqués avant l'appel ; les budgets du laboratoire (`ExperimentSpec`) sont
  imputés sur le même compteur.
  Identifiant d'expérience : `experiment_id` (`Slug`, trading) ou `lab_experiment_id` (UUID, laboratoire), exclusifs
  selon `scope` (décision X6, à régler avec le chantier 2 avant le gel).
- **P1** : `TradingExperimentResult`, `PortfolioReport` et `ExperimentCampaign` restent en brouillon. La coordination
  les gèle avant le 3.6. Aucun besoin du 3.1.

### 3.4 Intelligence financière (brouillons v0, gel au 3.3)

`IntelligenceFact` : une information élémentaire.

| Champ | Contenu |
| --- | --- |
| `kind` | Technique, quantitative, fondamentale, macroéconomique, sentiment, liquidité, coût d'exécution, portefeuille, connaissance du laboratoire, régime, événement |
| `subject` | Symbole, classe d'actifs, devise ou marché |
| Dates | `observed_at`, `available_at`, `valid_until` |
| `data_origin` | Provenance |
| Qualité | `reliability` (de la source) et `confidence` (de l'estimation) |
| `status` | `OBSERVED`, `ESTIMATED`, `MISSING`, `CONFLICTING`, `STALE` |
| Valeur | Typée |
| Traçabilité | `source_refs` et `derived_from` |

`IntelligenceSnapshot` : tout ce qu'un décideur voit à l'instant t.

- Faits utilisables, régimes et connaissances lus par `usable_at(t)` (**R1**, **R2**).
- Lacunes et contradictions déclarées.
- Empreinte du contenu.

Ces deux contrats rendent **l'absence, la contradiction et l'incertitude représentables**, au lieu d'être omises.

### 3.5 Mémoire décisionnelle (brouillons v0, gel au 3.5)

- **`AgentDecision`**, écrite au moment de la décision et jamais modifiée.

  | Champ | Contenu |
  | --- | --- |
  | Identité | Approche (B ou C), expérience et mode |
  | Contexte | Empreinte de l'`IntelligenceSnapshot` |
  | Candidats | Stratégies et horizons considérés, avec probabilité estimée |
  | Action | `OPEN`, `MANAGE` ou `ABSTAIN` |
  | Alternatives | Écartées, chacune avec son motif |
  | Incertitudes | Celles qui pèsent sur la décision |
  | Intentions | Identifiants des intentions émises |
  | Modèles | Appels de modèles, version du prompt système, empreinte de configuration |
  | `data_origin` | Provenance |

- **`DecisionOutcome`**, écrite plus tard, en ajout seul, liée à la décision : décisions du contrôle, exécution,
  résultat. Elle ne réécrit jamais la décision. Une information acquise après coup ne peut donc ni justifier la
  décision, ni entrer dans un rejeu de cet instant.

### 3.6 Contrats figés lus par l'agent : aucune modification demandée

| Contrat | Usage par le chantier 3 |
| --- | --- |
| `TradeIntent`, `ManagementIntent` | Sortie unique de l'agent. Le lien avec la décision est porté par `AgentDecision.intent_ids`, sans nouveau champ. La v2 de la coordination (ADR 0034) admet `SIMULATED` en démo : nécessaire au 3.6, pas au 3.1. |
| `RiskDecision`, `ComplianceDecision`, `CheckResult` | Lus pour apprendre des refus. |
| `RegimeState`, `KnowledgeEntry` | Lus seulement par `usable_at(t)` et `knowledge_as_of`. Seules les affirmations `MARKET` sans entrée `SIMULATED` peuvent fonder une décision opérationnelle. |
| `CalendarEvent` | Source du calendrier MetaTrader, reprise par `EconomicEvent`. |

## 4. Points transversaux soumis à ta validation (fichiers hors du périmètre du chantier)

| N° | Proposition | Fichier |
| --- | --- | --- |
| X1 | `ModelGatewayPort`, une seule interface pour l'agent et le laboratoire (elle tiendrait lieu du `ResearchModelPort` du jalon 2.6, à confirmer avec le chantier 2). | `core/ports.py` |
| X2 | `LabReadPort`, proposé au chantier 2 le 2026-12-07 : connaissances et régimes à l'instant t, filtrés par `usable_at`. | `core/ports.py` |
| X3 | Règles d'import. **Arbitré** : `traderia.models_gateway` et `traderia.sources` n'importent ni `traderia.control`, ni `traderia.mt5`, ni `traderia.agent` (ajouté au 3.1). **Proposé en plus** : `traderia.agent` n'importe ni `traderia.lab`, ni `traderia.models_gateway`, ni `traderia.sources` (ports seulement) ; aucune de ces trois interdictions n'existe aujourd'hui. | `pyproject.toml` |
| X4 | Passage de `ModelRegistryEntry`, `ChatMessage`, `ModelRequest`, `ModelResponse`, `CostEntry` et des nouveaux contrats `models` en `FROZEN_V1`, export des schémas. | `core/contracts/__init__.py`, `schemas/` |
| X5 | Nouveaux fichiers de contrats en brouillon : `intelligence.py` (§ 3.4) et `decisions.py` (§ 3.5). | `core/contracts/` |
| X6 | Point `CostEntry.experiment_id` pour les expériences du laboratoire (§ 3.3). | `portfolio.py`, avec le chantier 2 |

Aucune migration au 3.1. La persistance des appels et des décisions viendra plus tard, avec une migration réservée
auprès de la coordination, après `0002` et `0003`.

## 5. Plan du jalon 3.1 (tests d'abord, sans PostgreSQL)

1. **ADR 0037 « Gel des contrats `models` »** (proposée) : § 3.1 et M1 à M4, avec un tableau de compatibilité. Les
   brouillons v0 n'ont aucune donnée persistée à préserver.
2. **Tests de contrat d'abord** (`tests/contract/test_models_contracts.py`) :
   - les cas M1 à M3 ;
   - provenance la plus faible ;
   - `untrusted` jamais en message système ;
   - résultats d'outils `untrusted` ;
   - registre à un seul modèle actif par rôle, sans boucle de repli.
3. **Contrats** (`models.py`), puis export des schémas, puis X4 après ton accord.
4. **Cœur de la passerelle** (`traderia.models_gateway`) :
   - registre chargé depuis `config/models/registry.example.yaml`, sans secret ;
   - routeur : rôle, statut, classes de données, date de connaissance, budget ;
   - grand livre des budgets en mémoire, avec seuils 80 % et 100 % ;
   - validation des sorties par schémas nommés ;
   - garde des secrets.
5. **Fiabilité** :
   - délais ;
   - reprise avec attente croissante, seulement pour les erreurs transitoires, chaque tentative comptée dans le
     budget ;
   - repli vers le modèle de secours déclaré ;
   - sinon, échec typé.
6. **Adaptateurs et doubles de test** :
   - Anthropic natif, compatible OpenAI et Google, sur transport `httpx` factice ;
   - fournisseur factice programmable : réponses scriptées, latence, erreurs, JSON invalide, contenu piégé ;
   - preuve qu'aucun appel réseau ne part en CI.
7. **Ombre** : requêtes de comparaison échantillonnées et sous budget. Leur résultat ne peut pas atteindre le chemin
   de décision : type distinct, et un test le vérifie.
8. **Journal rédigé** : `ModelCallRecord` émis par structlog, avec empreintes et métadonnées. Un test vérifie que ni
   le prompt ni la réponse n'y apparaissent.
9. **CLI** `traderia models list | check` : validation du registre et des budgets, sans réseau.
10. **Documentation et état** :
    - `docs/intelligence/passerelle-modeles.md` ;
    - `docs/contracts/README.md`, section modèles (coordination) ;
    - `etat-chantier-3.md` ;
    - compte rendu au format `prompts/LOT-1.md` § 7.

Contrôles avant la PR :

- tests ciblés du chantier, puis `pytest -m "not demo and not integration"` ;
- ruff, mypy strict, lint-imports, export des schémas.

La suite complète avec PostgreSQL ne tourne qu'après accord de la coordination sur les ressources. Le plan
n'introduit aucune nouvelle dépendance.

**Hors du 3.1** (suite du chantier) :

| Jalon | Contenu |
| --- | --- |
| 3.2 | Sources : gel et adaptateurs Lancement |
| 3.3 | Faits, instantanés et synthèses |
| 3.4 | Sélection des instruments et des stratégies |
| 3.5 | Mémoire décisionnelle et persistance |
| 3.6 | Boucles B et C, émission d'intentions `SIMULATED` après les contrats v2 |
| 3.7 | Rejeux de 200 situations, 50 contenus piégés, comparaisons en ombre |
| 3.8 | Démo, après la porte 1 et ton accord pour les appels réels |

## 6. Ce qui reste verrouillé

- Aucun appel de modèle réel ni abonnement.
- Aucune fusion.
- Aucun contrat figé modifié.
- Aucune configuration réelle.
- Aucune suite PostgreSQL sans coordination.
- Le mode réel reste inaccessible.
