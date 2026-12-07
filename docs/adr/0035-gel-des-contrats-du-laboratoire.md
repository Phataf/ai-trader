# ADR 0035 — Gel des contrats du laboratoire (v1)

Statut : **acceptée** le 2026-12-06 par le propriétaire. Il a validé les huit contrats et leur gel à la fusion de
la PR du jalon 2.1, ainsi que :
- le journal séparé des statuts ;
- le préenregistrement ;
- la conservation des résultats négatifs et des connaissances réfutées ;
- les coûts réalistes et majorés ;
- les états de régime ;
- la séparation entre exploration, confirmation et qualification prospective.

Les deux exigences qu'il a ajoutées sont les points 5 et 6 du § 2. Proposée le même jour par la session de
coordination.

Complète les ADR 0009 (porte statistique), 0010 (provenance), 0014 (laboratoire isolé), 0022 (évolution des
contrats), 0031 (comparaison contrôlée et recherche libre) et 0034 (provenance stricte).

## Contexte

Le chantier 2 a stabilisé huit contrats du module `core/contracts/lab.py` (brouillon v0) : `DatasetDescriptor`,
`DataQualityReport`, `ExperimentSpec`, `ExperimentResult`, `StrategySpec`, `StrategyStatusChange`, `KnowledgeEntry`,
`RegimeState`, avec 441 tests de contrat (`tests/contract/test_lab_contracts.py`, exécutés par la coordination le
2026-12-06 dans le worktree du chantier). Détail : `docs/lab/contrats-v0.md` (branche du chantier 2).

Revue ciblée de la coordination : les invariants sont solides (préenregistrement, séparation chronologique, planchers
de coûts majorés, Holm et Benjamini-Hochberg selon l'objet, conservation des résultats négatifs, statuts réservés au
propriétaire, certificat pour la qualification offensive, licence prouvée pour un historique externe). Quatre points
doivent être réglés avant le gel, car un contrat figé ne change plus que par ADR.

## Décision

### 1. Gel

Les huit contrats passent de `DRAFT_V0` à `FROZEN_V1` dans `core/contracts/__init__.py` (édition de ce fichier
transversal accordée au chantier 2 pour ce seul objet), schémas exportés, `docs/contracts/README.md` mis à jour par
la coordination. Le statut d'une stratégie vit dans le journal en ajout seul `StrategyStatusChange`, jamais dans
`StrategySpec`.

### 2. Ajustements obligatoires avant le gel

1. **`RegimeState`, interface avec l'AI Trader (lot 3)** — doit pouvoir représenter :
   - la **portée** : un symbole, une classe d'actifs (`AssetClass`) ou un univers nommé (`scope` + référence) ;
   - l'**horizon** de décision visé (`StrategyHorizon`), distinct de l'unité de temps des données (`timeframe`) ;
   - la date d'observation (`as_of`, existe) et la date de disponibilité effective (`available_at`, existe) ;
   - la **période de validité** (`valid_until`) : au-delà, le lecteur traite l'état comme absent ;
   - la **méthode** de classification et la version du modèle (`model_id`, `model_version`, existent) ;
   - un niveau de **confiance** obligatoire pour tout état estimé (`confidence` entre 0 et 1), les probabilités
     restant facultatives ;
   - la **provenance** : la plus faible des données d'entrée ;
   - un **état indéterminé** explicite plutôt qu'une absence silencieuse : le statut `INSUFFICIENT_DATA` du brouillon
     (sans régime, probabilités ni confiance) en tient lieu, complété d'un **motif** obligatoire (`reason`) ;
   - la fin des données d'entraînement du modèle (`model_trained_until`) : un état n'est **rejouable** à l'instant `t`
     que si `available_at ≤ t`, ou, pour un état recalculé après coup pour un rejeu, si
     `model_trained_until ≤ as_of ≤ t` (aucun modèle entraîné sur l'avenir de l'instant rejoué).
2. **`KnowledgeEntry`, pas de connaissance rétroactive** : ajouter `evidence_data_until` (instant de la dernière
   donnée utilisée par ses preuves). Une connaissance n'est utilisable dans un rejeu à l'instant `t` que dans sa
   révision `updated_at ≤ t` et si `evidence_data_until ≤ t`.
3. **Provenance la plus faible, appliquée partout** (ADR 0034 §4) : `ExperimentResult` (`SUPPORTED`),
   `KnowledgeEntry` (`SUPPORTED`) et `RegimeState` (`VALIDATED`) refusent toute entrée `SIMULATED`, et pas seulement
   le cas où toutes les entrées sont simulées.
4. **Une seule définition de l'unité de temps** : `Timeframe` est défini une fois dans `core/contracts/market.py`
   (ajout compatible, sans nouvelle version) et importé par `core/ports.py` (chantier 1, jalon 1.3) et par
   `core/contracts/lab.py`.

5. **Suivi global des échantillons scellés** : l'ouverture d'un échantillon scellé est tenue dans un registre
   unique, commun à toutes les expériences. Le suivi ne se fait pas expérience par expérience.
   - Le segment scellé est identifié par son **contenu** : jeu de données, instruments et période. Son nom
     (`holdout_id`) ne suffit pas, car un même segment peut être déclaré sous plusieurs noms.
   - Une fois ouvert, un segment ne sert plus à aucune confirmation, et un segment qui le chevauche (même jeu de
     données ou même source de prix, mêmes instruments, période commune) non plus.
   - Toute confirmation, réplication comprise, exige un segment jamais ouvert ; un segment déjà ouvert ne sert plus
     qu'à l'exploration, déclarée comme telle.
   - L'ouverture est enregistrée avant la lecture des données, en ajout seul.
   - Contrats : `ExperimentSpec` décrit le segment scellé (jeu de données, instruments, période) à côté de son nom.
   - Registre : jalon 2.2 (catalogue, puis table de la migration `0002`), éprouvé par des tests de chevauchement
     entre expériences distinctes.
   - Les données XM arrivées après l'enregistrement d'une expérience prospective sont neuves par construction.
6. **Portée des preuves simulées** : une donnée `SIMULATED` peut soutenir une **conclusion technique** (exactitude
   d'un calcul ou d'une chaîne, puissance statistique, calibrage d'une méthode, robustesse d'un outil) ou une
   **hypothèse explicitement synthétique**. Elle ne soutient jamais une affirmation sur les marchés réels :
   rentabilité, avantage, comportement d'un instrument, régime observé.
   - Contrats : `ExperimentSpec`, `ExperimentResult` et `KnowledgeEntry` portent la nature de l'affirmation :
     `MARKET`, `TECHNICAL` ou `SYNTHETIC`.
   - La règle du point 3 s'applique aux affirmations `MARKET` : `SUPPORTED`, `VALIDATED` ou une
     confirmation refusent toute entrée `SIMULATED`.
   - Une affirmation `TECHNICAL` ou `SYNTHETIC` peut conclure sur données simulées, mais elle ne sert jamais de preuve
     à une affirmation `MARKET`, à un changement de statut de stratégie ni à un certificat.
   - `RegimeState` reste une affirmation de marché.

### 3. Recommandations (non bloquantes)

- `DatasetLicence` : pour un historique externe, `checked_by = "OWNER"` exigé quand l'import et la conservation sont
  autorisés ; le laboratoire documente, le propriétaire confirme les droits.
- `StrategySpec.code_ref` : empreinte de commit complète (40 caractères), comme `ReproducibilityRecord.code_ref`.

## Conséquences

- L'AI Trader dispose d'une interface de régime stable, datée, bornée dans le temps et sans anticipation possible.
- Un backtest ne peut utiliser ni un état de régime ni une connaissance acquis après l'instant rejoué.
- Un échantillon scellé ne confirme qu'une fois, quel que soit le nom sous lequel une expérience le déclare.
- Les données simulées servent à mettre au point et à éprouver les outils, jamais à prouver une rentabilité.
- Après le gel, toute évolution de ces huit contrats passe par une ADR et une montée de version.

## Alternatives écartées

- Geler tel quel puis corriger par une version 2 : la première version publiée serait déjà incomplète pour le lot 3.
- Laisser le régime sans période de validité : l'agent pourrait agir sur un état périmé sans le savoir.
