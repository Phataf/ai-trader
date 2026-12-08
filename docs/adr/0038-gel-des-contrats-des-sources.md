# ADR 0038 — Gel des contrats du gestionnaire de sources (v1)

Statut : **proposée**, 2026-12-07. Le propriétaire a validé le gel le 2026-12-07, **après revue de la coordination**.
La coordination l'a approuvée sur le principe le 2026-12-07, sous réserve de cinq corrections intégrées ici avant le
gel : la facturation, les droits dans le temps, le contrôle par consommateur, le droit de conservation à l'écriture et
la chaîne des révisions. Après relecture du diff des contrats (commit `13041fb`), la coordination a donné son
approbation finale le 2026-12-07. Le gel prend effet à la fusion de la PR du jalon 3.2 par le propriétaire.

Complète les ADR 0010 et 0034 (provenance), 0013 (gestionnaire de sources par adaptateurs et quarantaine), 0019
(frugalité) et 0037 (passerelle de modèles). Cadrage : `docs/intelligence/jalon-3.2-cadrage.md`.

## Contexte

Le Market Intelligence Engine (3.3) et l'AI Trader (3.6) liront des actualités, des calendriers, des données
macroéconomiques et fondamentales, du sentiment et du positionnement, venus de fournisseurs gratuits puis, sur preuve
de leur apport, payants. Les contrats `sources` étaient des brouillons v0.

Le propriétaire a décidé, le 2026-12-07 :
- **Droits.** Refus par défaut quand un droit n'est pas établi. La collecte, la conservation, la transformation,
  l'affichage et la transmission à un modèle d'IA sont des droits distincts.
- **Provenance.** L'étiquette `DataOrigin` est conservée, à condition que des métadonnées distinguent :
  - l'information externe reçue en direct ;
  - l'historique téléchargé ;
  - la donnée révisée ;
  - la simulation ;
  - l'observation XM.
- **Budgets.** Aucun budget payant n'est autorisé pour le moment.

## Décision

### 1. Contrats figés (v1)

`LicenceRights`, `SourceFallback`, `SourceDescriptor`, `SourceItem` et `SourceContribution` entrent dans `FROZEN_V1`
(`src/traderia/core/contracts/sources.py`).

### 2. Droits : refus par défaut

`LicenceRights` porte huit droits, tous faux par défaut :
- collecte automatisée ;
- conservation ;
- transformation ;
- affichage ;
- transmission à un fournisseur d'IA ;
- usage algorithmique ;
- décision de trading ;
- apprentissage.

Tout droit accordé cite sa preuve (`evidence`) et la date de lecture des conditions (`reviewed_on`) ; `terms_url` est
facultatif.

Règles de cohérence :
- une source `ACTIVE` a le droit de collecte automatisée ;
- un contenu collecté porte les droits en vigueur à sa collecte (`SourceItem.rights`) ;
- le gestionnaire refuse de collecter sans droit de conservation, et la quarantaine refuse d'écrire un contenu sans ce
  droit (`store.py`, puis la table de la migration 0007) ;
- l'envoi à un modèle exige la transmission à l'IA et la transformation (`RightsPolicy.select_for`).

**Droits dans le temps.** Un usage est permis si les droits à la collecte **et** les droits actuels du descripteur de
la source le permettent : on retient le plus restrictif des deux (`traderia.sources.rights.permitted`).
- Si les conditions d'une source se resserrent, par exemple par le retrait de la transmission à l'IA, les contenus
  anciens suivent la règle nouvelle.
- Un droit accordé après la collecte ne couvre pas les contenus antérieurs.
- Une source `SUSPENDED` ou `RETIRED` garde comme droits actuels ceux de son dernier descripteur connu.
- Une source sans descripteur connu n'autorise aucun usage.

### 3. Provenance et disponibilité temporelle

`SourceItem.data_origin` reste dans l'énumération commune :
- `EXTERNAL_HISTORICAL` signifie « externe, jamais une mesure XM ». La valeur couvre aussi l'information externe reçue
  en direct (`acquisition = LIVE`). **Aucun consommateur ne déduit « téléchargement historique » de `data_origin`
  seul : c'est `acquisition` qui en décide** ;
- `SIMULATED` désigne les fournisseurs factices ;
- `XM_DEMO` et `XM_REAL` sont refusés : une observation XM n'est jamais un contenu de source.

Les métadonnées qui distinguent les cas :

| Cas | `acquisition` | `availability_basis` | Autres champs |
| --- | --- | --- | --- |
| Information externe reçue en direct | `LIVE` | `OBSERVED_FETCH`, et `available_at = fetched_at` | — |
| Historique téléchargé, date prouvée par un millésime officiel | `HISTORICAL_DOWNLOAD` | `OFFICIAL_VINTAGE` | `vintage` obligatoire |
| Historique téléchargé, date seulement affirmée par la source | `HISTORICAL_DOWNLOAD` | `PROVIDER_CLAIM` | jamais confirmatoire (`confirmatory_timing` faux) |
| Donnée révisée | — | — | `revision > 1` et `supersedes` : succession, jamais un écrasement |
| Simulation | `SIMULATED` | — | `data_origin = SIMULATED`, et réciproquement |
| Observation XM | hors de `SourceItem` | — | données de marché du collecteur, `XM_DEMO` |

Dans tous les cas, `available_at <= fetched_at`. `published_at` est conservé mais réputé non fiable. Le contenu est
toujours `quarantined` et `untrusted`, et son empreinte `content_sha256` est vérifiée par le contrat.

Les URL d'un `SourceItem` sont des données non fiables. Aucun composant ne les suit automatiquement, et l'agent ne
les reçoit jamais comme lien actif.

**Chaîne des révisions.** Le contrat ne peut pas vérifier la cible de `supersedes`. La quarantaine, en mémoire comme
en 0007, refuse :
- une révision orpheline ;
- une révision d'une autre source, d'un autre type ou d'une autre `external_ref` ;
- une révision qui n'est pas la n-1 ;
- une branche, c'est-à-dire deux révisions n+1 du même contenu ;
- une seconde chaîne pour une `external_ref` qui en a déjà une.

### 4. Descripteur

`SourceDescriptor` déclare :
- les types fournis (`kinds`) ;
- l'accès et le type de licence (`PUBLIC`, `PERSONAL`, `INTERNAL_COMMERCIAL`, `ENTERPRISE`) ;
- les droits ;
- le coût mensuel et les quotas par jour et par mois ;
- l'intervalle minimal ;
- la facturation (`billing`), sans valeur par défaut ;
- la référence de secret (le nom, jamais la clé) ;
- un secours par type, jamais lui-même ;
- une fiabilité a priori ;
- le statut.

**Facturation.** `billing` vaut `FREE`, `SUBSCRIPTION`, `USAGE` ou `UNKNOWN`. Le coût mensuel seul ne suffit pas : il
ignore la facturation à l'usage et les offres gratuites qui deviennent payantes au-delà d'un quota.
- `paid` vaut vrai pour toute valeur autre que `FREE`. Une source avec un `secret_ref` et une facturation `UNKNOWN` est
  donc payante.
- `FREE` impose `cost_monthly_usd = 0` ; `SUBSCRIPTION` déclare son prix, et un prix inconnu se déclare `UNKNOWN`.
- Le gestionnaire refuse de démarrer une source active payante tant que le plafond est nul, ce qui est le cas
  aujourd'hui (`PAID_WITHOUT_BUDGET`).
- Une facturation `USAGE` ou `UNKNOWN` n'a pas de budget borné : elle est refusée même avec un plafond
  (`BILLING_NOT_BUDGETED`).
- Les abonnements actifs tiennent dans le plafond (`SUBSCRIPTIONS_CAP`).

Une offre d'essai à facturation automatique est une source payante : le propriétaire l'a exclue.

**Import manuel.** Un fichier déposé par le propriétaire n'est pas une collecte automatisée, et la v1 ne le couvre
pas : il n'y a pas d'import manuel au jalon 3.2. `access = FILE` désigne un fichier téléchargé par programme depuis
l'interface officielle de la source (par exemple les fichiers annuels de la CFTC). Un import manuel exigera une
nouvelle acquisition `MANUAL_IMPORT`, par ADR et montée de version.

### 5. Visibilité

La quarantaine applique la règle du laboratoire (option C) : un contenu est visible à `t` seulement si
`recorded_at <= t` et `available_at <= t`. On lit la dernière révision visible de chaque chaîne. Le rattrapage d'un
historique ne réécrit donc pas ce que le système savait. L'instant interrogé (`requested_at`) est transmis à
l'adaptateur et rendu au demandeur, tel quel.

En persistance, l'option C exige aussi qu'un contenu ne soit visible qu'après la validation de sa transaction. La 0007
reprend la barrière de validation de la 0006 du chantier 2 (verrou consultatif), sans la réinventer.

### 6. Qui vérifie quels droits

Sans contrôle désigné, un droit reste déclaratif. Chaque usage a son contrôleur, qui passe par `RightsPolicy` (droits
à la collecte et droits actuels) :

| Usage | Contrôleur | Moment |
| --- | --- | --- |
| Collecte automatisée, conservation | gestionnaire de sources et quarantaine | avant l'appel ; à l'écriture |
| Transformation, transmission à l'IA | tout appelant de la passerelle de modèles, par `select_for` | avant l'envoi |
| Usage algorithmique, décision de trading | moteur d'intelligence (3.3) et agent (3.6), par un port du noyau | avant l'usage |
| Affichage | API et interface (lot 4) | avant l'affichage |
| Apprentissage | laboratoire | avant l'entraînement |

Le port du noyau est ajouté au 3.3. Il n'est pas créé avant : `core/ports.py` est modifié par la 0006 du chantier 2 en
parallèle, et un port sans consommateur ne serait pas testé.

## Conséquences

- Ajouter une source revient à écrire un adaptateur, sa déclaration et ses tests (ADR 0013). Ni l'agent ni les
  contrats ne changent.
- Les enregistrements normalisés par type sont ajoutés en brouillon (`DRAFT_V0`) et figés au plus tard avant le 3.6 :
  `EconomicEvent` (distinct de `CalendarEvent`, figé, réservé au calendrier MetaTrader), `MacroObservation`,
  `FundamentalFact`, `SentimentReading`, `PositioningReport`.
- La persistance de la quarantaine attend un numéro de migration. 0007 est un numéro provisoire ; le numéro définitif
  suit l'ordre d'arrivée sur `main`. La table appliquera :
  - le refus d'un contenu sans droit de conservation (contrainte sur la colonne des droits, ou refus par la fonction
    d'écriture) ;
  - les refus de la chaîne des révisions ;
  - la barrière de validation de la 0006.

  La garde d'environnement de la 0003 n'admet que des lignes XM dans une base `OPERATIONAL`, et
  `EXTERNAL_HISTORICAL` dans aucune des deux bases. La table de quarantaine devra donc en être exemptée explicitement,
  par la liste `ENVIRONMENT_EXEMPT`, la même que pour la 0005 (décision de la coordination). La forme exacte sera
  soumise à la coordination avec la 0007.
- Les premiers appels réels aux sources gratuites, hors CI, se font après vérification des conditions, de la
  configuration et des limites (décision du propriétaire, Q3). Aucune offre payante ni période d'essai à facturation
  automatique.

## Alternatives écartées

- **Nouvelle valeur `EXTERNAL_LIVE` dans `DataOrigin`.** L'énumération est transversale et figée. Les métadonnées
  d'acquisition suffisent à la distinction demandée.
- **Six droits agrégés (v0).** « Stockage » ne distinguait ni la transformation ni l'affichage. Le propriétaire veut
  des droits distincts.
- **Disponibilité = `published_at`.** C'est une affirmation de la source. Elle ouvrirait l'anticipation dans un
  rejeu.
