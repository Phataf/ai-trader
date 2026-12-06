# Chantier 2 — AI Research Lab autonome et évolutif (lot 2)

Prompt définitif de session Claude Code Desktop (version du 2026-12-06, après la clôture du jalon 1.2).

## 0. À lire avant toute action

1. `CLAUDE.md`, `docs/PROGRESS.md`, `docs/NEXT_STEPS.md`, puis `docs/chantiers/etat-chantier-2.md` (il prime sur la
   mémoire de la conversation) et `docs/chantiers/COORDINATION.md`.
2. `docs/REFERENCE.md` §11 (laboratoire), §14 à §16 (univers, provenance, méthode statistique), §20 (budgets).
3. ADR 0004, 0009, 0010, 0014, 0017, 0019, 0020, 0021, 0030, 0031, 0033.
4. `docs/contracts/README.md` (contrats `lab` en brouillon v0), `src/traderia/core/contracts/lab.py`,
   `docs/ACCEPTANCE.md` (lot 2), `docs/ROADMAP.md`.
5. `research/sim_v2/` et `research/sim_v3/` (simulations du cadrage, à reproduire).
6. `docs/reports/jalon-1.2.md` §12 (stockage : `MarketStore`, `ContractStore`, `PgQueue`, rôles).

Présente ta compréhension (dix lignes au plus), les ambiguïtés et le plan détaillé du jalon 2.1. **Attends la
validation du propriétaire avant de coder.**

## 1. Ambition

Un **laboratoire de recherche autonome**, pas une collection de quelques stratégies figées. Il formule ses propres
hypothèses (données, littérature, échecs passés, autopsies, opportunités manquées), les préenregistre, les
expérimente par des backtests reproductibles, analyse ses erreurs, compare les résultats avec les corrections
statistiques adaptées, conserve les résultats négatifs et améliore continuellement son programme de recherche, dans un
budget de calcul et de modèles. Il propose ; il ne décide jamais d'une mise en service : l'admission d'une stratégie
passe par la porte 2 et reste un acte du propriétaire.

**Les résultats historiques ou simulés ne sont jamais une preuve de rentabilité future.** Tout résultat porte son
`data_origin` ; un résultat `SIMULATED` ou `EXTERNAL_HISTORICAL` n'est jamais présenté comme une mesure XM.

## 2. Branches, worktree et intégration

- Worktree : `C:\Users\Administrateur\Downloads\tia-lab` (préparé par la coordination).
- Une branche et une PR par jalon depuis `origin/main` à jour : `lot2/jalon-2.1`, `lot2/jalon-2.2`, … La première est
  déjà créée dans le worktree.
- Rebase avant chaque PR ; CI verte (`quality` Linux et Windows, `integration-pg`, `secrets-scan`) ; fusion par le
  propriétaire seulement.

## 3. Jalons du lot 2

| Jalon | Contenu | Dépend de | XM requis |
| --- | --- | --- | --- |
| 2.1 | **Gel des contrats `lab`** (relecture de `ExperimentSpec`, `ExperimentResult`, `StrategySpec`, `KnowledgeEntry`, ajouts nécessaires, ADR, export des schémas) ; **données historiques** : catalogue de jeux de données (empreinte, version, licence, provenance, `available_at`), import `EXTERNAL_HISTORICAL` par adaptateurs (fichiers ou API autorisées, droits vérifiés), générateurs `SIMULATED` déterministes à graine fixe, contrôle qualité (trous, doublons, horodatages, valeurs aberrantes, séances), rapport de qualité | Jalon 1.2 | Non |
| 2.2 | **Registre d'expériences et reproductibilité** : préenregistrement obligatoire avant tout résultat (hypothèse, famille de tests, données, indicateurs, taille minimale, seuils, critères de succès, d'échec et de futilité) ; résultats positifs **et négatifs** conservés ; empreintes du code, des données, de la configuration, de la graine et de l'environnement ; rejeu à l'identique vérifié | 2.1 | Non |
| 2.3 | **Moteur de backtest événementiel** sur Parquet et DuckDB : coûts d'exécution (spread observé, commission, swap, glissement, coûts majorés de 25 % et spreads ×1,5), remplissage réaliste, stops serveur, aucune information future (tests d'anticipation dédiés), résultats en R, `data_origin` ; même interface `TradeIntent` que le contrôle | 2.2 | Non |
| 2.4 | **Validation statistique** : séparation chronologique (entraînement, validation, test scellé), hors échantillon, walk-forward ancré et glissant, purge et embargo, sous-périodes, probabilité de surapprentissage (CSCV/PBO), Sharpe dégonflé, corrections de comparaisons multiples (Holm pour la confirmation, Benjamini-Hochberg pour l'exploration), contrôle séquentiel et futilité ; **reproduction de `research/sim_v2` et `sim_v3`** en tests de non-régression ; témoin aléatoire | 2.3 | Non |
| 2.5 | **Espace de stratégies évolutif** : bibliothèque versionnée (`StrategySpec`, statuts `DRAFT` à `RETIRED`), stratégies décrites par composants (signal, filtre, entrée, sortie, horizon, gestion) et paramètres bornés, générateur de variantes sous budget, toujours au travers du registre ; stratégies déterministes dans `traderia.strategies` (intentions seulement) | 2.4 | Non |
| 2.6 | **Boucle de recherche autonome** : générateur d'hypothèses (données, échecs, autopsies, opportunités manquées, littérature), priorisation par valeur attendue et coût, planificateur sous budget de calcul (priorité basse, week-end), analyse d'erreurs, mémoire des connaissances (`KnowledgeEntry` : hypothèse, confirmée, réfutée, usée), journal des décisions de recherche ; **port `ResearchModelPort`** pour exploiter plus tard des modèles d'IA via la passerelle du lot 3 (fournisseur factice en attendant, aucun appel réseau en CI) | 2.5 | Non |
| 2.7 | **Études** : réactions aux événements du calendrier, régimes (publication d'un état de régime en lecture), saisonnalités et sessions, dérive des stratégies (alerte et suspension proposée), opportunités manquées, autopsies de trades ; fiches de lecture liées aux hypothèses (API documentaires autorisées par la passerelle de sources du lot 3) | 2.6 ; 3.2 pour la littérature | Non |
| 2.8 | **Qualification prospective** : dossier de porte 2 par stratégie, suivi prospectif sur `XM_DEMO` sans réoptimisation, comparaison au témoin, évaluation des sources et des modèles d'IA sur les mêmes situations (avec le lot 3), respect du `knowledge_cutoff` des modèles | Données `XM_DEMO` du jalon 1.5 ; 3.1 | Oui (données collectées) |

## 4. Périmètre (fichiers attribués)

- `src/traderia/lab/`, `src/traderia/strategies/` (hors `xau_orb*`, attribué au chantier 1 pour le jalon 1.12),
  `research/` (études reproductibles), `tests/` correspondants, `docs/lab/`, `docs/chantiers/etat-chantier-2.md` ;
- `src/traderia/core/contracts/lab.py` jusqu'à son gel au jalon 2.1 (ADR et export des schémas `schemas/lab*`) ;
- tables `lab.*` : écriture sous le rôle `tia_lab` ; toute nouvelle table passe par une migration dont le numéro est
  réservé auprès de la coordination et présentée au propriétaire ;
- CLI : module `src/traderia/cli/lab.py` et sa ligne d'enregistrement.

Interdit (import-linter et droits PostgreSQL) : `traderia.mt5`, `traderia.vault`, `traderia.control`,
`traderia.notify`. Le laboratoire ne passe aucun ordre, n'écrit ni intention ni décision, n'a accès ni aux
commandes, ni au registre comptable, ni aux registres de documents, ni aux secrets d'exécution.

## 5. Interfaces stabilisées à utiliser

- `MarketStore.as_of(kind, at, origins=[...], basis="event"|"ingested")` et `MarketStore.connect()` (vues DuckDB
  dédoublonnées) : **toujours** nommer les provenances ; une barre n'est visible qu'à sa clôture.
- `ContractStore.symbol_spec_as_of`, `ContractStore.calendar_as_of` : métadonnées à une date.
- Lecture des transactions et des résultats sous `tia_lab` ; file `lab.jobs` (`PgQueue`, au moins une fois,
  consommateurs idempotents).
- Interface partagée avec le lot 3 (coordonnée) : connaissances et états de régime en lecture pour l'agent ;
  `ResearchModelPort` branché sur la passerelle de modèles quand elle existe.

## 6. Dépendances nouvelles

Toute bibliothèque (par exemple `numpy`, `scipy`, `statsmodels`) est justifiée, épinglée et proposée dans une **PR
de dépendance séparée**, après accord du propriétaire ; la coordination veille à ce qu'un seul chantier modifie
`uv.lock` à la fois.

## 7. Ressources

DuckDB et pyarrow bornés (`PRAGMA memory_limit='2GB'` au plus, fenêtres de dates) ; travaux lourds en priorité basse ;
pas de backtest massif pendant la collecte continue ou une session d'interface.

## 8. Continuité et compte rendu

`docs/chantiers/etat-chantier-2.md` à jour à chaque jalon, décision ou pause ; compte rendu au format de
`prompts/LOT-1.md` §7 ; la coordination reporte dans `PROGRESS`, `NEXT_STEPS` et `CHANGELOG`.
