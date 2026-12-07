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

**Amendée le 2026-12-07** à la demande du propriétaire (point 7 du § 2) : protection des échantillons entre flux de
prix, courtiers et transformations, par un journal global des expositions et des équivalences d'instruments
déclarées. Les décisions de statut signées par le propriétaire font l'objet de l'ADR 0036.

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

7. **Protection entre flux de prix** (exigence du propriétaire du 2026-12-07) : un instrument économiquement
   équivalent, observé pendant une période déjà exploitée, ne fournit pas une nouvelle confirmation indépendante
   d'une affirmation `MARKET` parce que le courtier, le nom du symbole, la source de données ou l'unité de temps
   diffère, ou parce que le jeu de données a été transformé, agrégé ou renommé. Des données déjà exposées en
   exploration ou utilisées pour sélectionner une stratégie ne deviennent jamais un échantillon confirmatoire vierge.
   - **Journal global des expositions** (en ajout seul, jalon 2.2, migration `0002`) : toute lecture de données de
     prix par le laboratoire est consignée **avant** la lecture, avec son rôle (`EXPLORATION`, `SELECTION`,
     `CONFIRMATION`, `PROSPECTIVE`, ou `DECLARED` pour un usage antérieur prouvé, comme les études de cadrage), sa
     portée (`PRICES`, ou `COSTS_ONLY` réservée aux affirmations `TECHNICAL`), ses paires `source:symbole` (ancêtres
     des jeux dérivés compris) et sa période. Il remplace le simple registre des ouvertures du point 5, dont il
     reprend la règle.
   - **Deux règles de refus**, vérifiées par la base sous verrou (concurrence) et reproduites en Python avec des
     tests de parité :
     - (a) point 5 inchangé : toute confirmation est refusée si une confirmation antérieure partage un jeu de
       données (ancêtres compris) ou une source de prix, un instrument et une période ;
     - (b) une confirmation `MARKET` est refusée si **n'importe quelle** exposition antérieure de prix (tout rôle,
       tout flux, toute unité de temps, toute transformation) partage un **sous-jacent économique** et une période.
       Seules les confirmations d'une même famille ouvertes ensemble (même lot) ne se bloquent pas entre elles.
   - **Équivalences d'instruments déclarées, justifiées, versionnées et vérifiables** :
     - chaque paire `source:symbole` de données non simulées est rattachée à un sous-jacent d'un vocabulaire
       contrôlé (par exemple `fx:EUR/USD`, `metal:XAU/USD`, `index:SPX`) avant toute exposition ; sans
       déclaration, l'exposition est refusée ;
     - une déclaration cite ses preuves (champs structurés de la spécification du symbole : devises de base et de
       profit, taille de contrat ; ou référence et empreinte du jeu de données) et une justification écrite ;
     - le registre est en ajout seul : une révision ajoute une correspondance sans jamais en retirer ; toutes les
       révisions comptent, de sorte qu'une déclaration tardive protège aussi les expositions passées ;
     - **aucune équivalence n'est déduite d'une ressemblance de noms**. La similitude de noms n'est qu'un signal de
       revue : rattacher à un autre sous-jacent une paire dont le nom normalisé coïncide avec une paire déjà
       déclarée exige une justification explicite, conservée au registre.
   - **Lignée des jeux de données** : tout jeu dérivé (rééchantillonné, agrégé, filtré, renommé, nouvelle version)
     déclare ses parents et sa transformation ; une exposition couvre tous ses ancêtres. Un changement de nom, de
     version ou d'identifiant ne libère donc aucune période.
   - **Comparaisons techniques entre courtiers** (spreads, liquidité, commissions, conditions d'exécution) : toujours
     permises, en portée `COSTS_ONLY` et en affirmation `TECHNICAL` ; elles ne servent jamais de preuve `MARKET`.
   - Les données `SIMULATED` n'exposent pas le marché réel et ne bloquent rien.
   - Usages antérieurs : les périodes des études de cadrage (`research/sim_v2`, `research/sim_v3` : US500, EURUSD,
     XAUUSD, de janvier 2025 à mai 2026 ; bornes exactes, élargies par prudence, dans
     `research/declarations/cadrage-ftmo.yaml`) sont consignées comme expositions `DECLARED` après l'application de
     la migration `0002`, par l'outil du registre, jamais par la migration elle-même.
   - Contrats : les expositions, la lignée et les équivalences sont de nouveaux contrats du laboratoire (jalon 2.2),
     sans modification des huit contrats figés ; schéma détaillé : `docs/lab/registre-schema-0002.md` (chantier 2).

### 3. Recommandations (non bloquantes)

- `DatasetLicence` : pour un historique externe, `checked_by = "OWNER"` exigé quand l'import et la conservation sont
  autorisés ; le laboratoire documente, le propriétaire confirme les droits.
- `StrategySpec.code_ref` : empreinte de commit complète (40 caractères), comme `ReproducibilityRecord.code_ref`.

## Conséquences

- L'AI Trader dispose d'une interface de régime stable, datée, bornée dans le temps et sans anticipation possible.
- Un backtest ne peut utiliser ni un état de régime ni une connaissance acquis après l'instant rejoué.
- Un échantillon scellé ne confirme qu'une fois, quel que soit le nom sous lequel une expérience le déclare.
- Une période déjà exploitée sur un sous-jacent ne confirme plus une affirmation de marché, quels que soient le
  courtier, le symbole, la source, l'unité de temps ou la transformation ; les comparaisons techniques entre
  courtiers restent libres.
- Les données simulées servent à mettre au point et à éprouver les outils, jamais à prouver une rentabilité.
- Après le gel, toute évolution de ces huit contrats passe par une ADR et une montée de version.

## Alternatives écartées

- Geler tel quel puis corriger par une version 2 : la première version publiée serait déjà incomplète pour le lot 3.
- Laisser le régime sans période de validité : l'agent pourrait agir sur un état périmé sans le savoir.
- Rapprocher automatiquement les instruments par la similitude de leurs noms : refusé par le propriétaire ; une
  correspondance doit être déclarée, justifiée et vérifiable.
