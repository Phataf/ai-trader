# ADR 0038 — Gel des contrats du gestionnaire de sources (v1)

Statut : **proposée**, 2026-12-07. Le propriétaire a validé le gel le 2026-12-07, **après revue de la coordination**.
Le gel prend effet à la fusion de la PR du jalon 3.2.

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
- un contenu collecté porte les droits en vigueur à sa collecte (`SourceItem.rights`), et chaque usage ultérieur est
  vérifié sur ces droits-là ;
- le gestionnaire refuse de collecter sans droit de conservation ;
- l'envoi à un modèle exige la transmission à l'IA et la transformation (`select_for`).

### 3. Provenance et disponibilité temporelle

`SourceItem.data_origin` reste dans l'énumération commune :
- `EXTERNAL_HISTORICAL` signifie « externe, jamais une mesure XM » ;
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

### 4. Descripteur

`SourceDescriptor` déclare :
- les types fournis (`kinds`) ;
- l'accès et le type de licence (`PUBLIC`, `PERSONAL`, `INTERNAL_COMMERCIAL`, `ENTERPRISE`) ;
- les droits ;
- le coût mensuel et les quotas par jour et par mois ;
- l'intervalle minimal ;
- la référence de secret (le nom, jamais la clé) ;
- un secours par type, jamais lui-même ;
- une fiabilité a priori ;
- le statut.

Une source au coût mensuel non nul est `paid`. Le gestionnaire refuse de démarrer si les abonnements actifs dépassent
le plafond autorisé, nul aujourd'hui.

### 5. Visibilité

La quarantaine applique la règle du laboratoire (option C) : un contenu est visible à `t` seulement si
`recorded_at <= t` et `available_at <= t`. On lit la dernière révision visible de chaque chaîne. Le rattrapage d'un
historique ne réécrit donc pas ce que le système savait. L'instant interrogé (`requested_at`) est transmis à
l'adaptateur et rendu au demandeur, tel quel.

## Conséquences

- Ajouter une source revient à écrire un adaptateur, sa déclaration et ses tests (ADR 0013). Ni l'agent ni les
  contrats ne changent.
- Les enregistrements normalisés par type sont ajoutés en brouillon (`DRAFT_V0`) et figés au plus tard avant le 3.6 :
  `CalendarEvent`, `MacroObservation`, `FundamentalFact`, `SentimentReading`, `PositioningReport`.
- La persistance de la quarantaine attend un numéro de migration (0007 demandé, attribué selon l'ordre d'arrivée).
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
