# Contrats du laboratoire (v1, jalon 2.1)

Version du 2026-12-06, chantier 2. Décision : **ADR 0035 « Gel des contrats du laboratoire (v1) »**, rédigée par la
coordination (statut proposée jusqu'à l'accord du propriétaire ; le gel devient effectif à la fusion de la PR du jalon
2.1). Code : `src/traderia/core/contracts/lab.py` (huit contrats dans `FROZEN_V1`) ; schémas : `schemas/` ; tests :
`tests/contract/test_lab_contracts.py`. Après le gel, toute modification passe par une ADR et une montée de version.

## 1. Messages

| Contrat | Producteur | Consommateur | Transport | Rôle |
| --- | --- | --- | --- | --- |
| `DatasetDescriptor` | Laboratoire (import, générateur) | Laboratoire, interface | `dataset.json` de l'instantané (2.1), table `lab.datasets` (2.2) | Version figée d'un jeu : provenance, période, `acquired_at`, fichiers et empreintes, fichiers bruts reçus, licence (externe) ou générateur (simulé) |
| `DataQualityReport` | Laboratoire | Laboratoire, interface | `quality.json`, puis table | Contrôle qualité d'une version, lié par empreinte ; verdict dérivé de la gravité |
| `ExperimentSpec` | Laboratoire, propriétaire | Registre (2.2), moteur, interface | Table `lab.experiments` | Préenregistrement complet avant tout résultat |
| `ExperimentResult` | Laboratoire | Registre, mémoire, interface | Table `lab.results` | Tout essai conservé, avec empreintes et scénarios de coûts |
| `StrategySpec` | Laboratoire, propriétaire, développeur | Bibliothèque (2.5), interface | Table `lab.strategies` | Version figée, composants, paramètres bornés, sans statut |
| `StrategyStatusChange` | Laboratoire (proposition), propriétaire (décision) | Bibliothèque, interface | Table `lab.strategy_status` | Journal des statuts, en ajout seul |
| `KnowledgeEntry` | Laboratoire | AI Trader (lecture), interface | Table `lab.knowledge` (révisions) | Mémoire des connaissances avec preuves |
| `RegimeState` | Laboratoire (2.7) | AI Trader (3.3), interface | Table `lab.regimes` | État de régime, information de contexte |

Tables : migration `0002` réservée au jalon 2.2 (registre consigné dans `docs/chantiers/COORDINATION.md`).

## 2. Invariants imposés par le code

**Provenance (ADR 0010, 0034 §4).** `weakest_origin` : `SIMULATED` < `EXTERNAL_HISTORICAL` < `XM_DEMO` < `XM_REAL`.
Une seule entrée `SIMULATED` interdit un résultat `SUPPORTED`, une connaissance `SUPPORTED`, une expérience
`CONFIRMATORY` et un modèle de régime `VALIDATED`. `RegimeState.data_origin` est la provenance la plus faible de
`input_origins`.

**Catalogue.** Instantané acquis après sa dernière donnée (`acquired_at >= period_end`, borne la date de connaissance
des modèles d'IA) ; historique externe : droits de recherche et de conservation prouvés et vérifiés par le propriétaire
(`DatasetLicence.checked_by = OWNER`) ; `SIMULATED` si et seulement si un générateur est décrit ; empreinte du contenu
= `dataset_content_digest(files)` ; fichiers bruts reçus (`source_files`) conservés avec leurs empreintes ; verdict
qualité = `quality_verdict(findings)`.

**Trois buts distincts, plus l'étude descriptive.**

| But | Correction | Données | Ce qu'il peut établir |
| --- | --- | --- | --- |
| `EXPLORATORY` | Benjamini-Hochberg | Toutes, étiquetées | Un tri d'hypothèses ; jamais une qualification |
| `CONFIRMATORY` | Holm | Aucune entrée simulée ; test scellé nommé (`holdout_id`) | Une confirmation sur le passé, ouverte une seule fois |
| `PROSPECTIVE` | Holm | XM seulement, postérieures à l'enregistrement (`STRATEGY_FORWARD`) | La mesure qui alimente les portes |
| `DESCRIPTIVE` | Aucune | Toutes | Régularités, profils, autopsies |

Le registre (2.2) refusera de rouvrir un segment scellé déjà ouvert (`ExperimentResult.opened_holdout_id`) : un
échantillon usé ne sert plus qu'à l'exploration.

**Préenregistrement.** Test principal unique ; graine, critères de succès, d'échec et de futilité, taille minimale et
son unité, budgets ; versions exactes des jeux de données ; pour une stratégie : version précise, coûts déclarés,
scénarios majorés au moins aux planchers (spreads ×1,5, coûts +25 %), échantillon en trades ; backtest : séparation
chronologique avec embargo en jours de trading.

**Résultats.** Tout essai est conservé : `COMPLETED`, `FUTILE`, `ABORTED`, `ABANDONED` (retiré avant exécution, compté
dans sa famille), `INVALIDATED` (cite le résultat invalidé, qui reste) ; `analysis` obligatoire. `SUPPORTED` exige un
essai mené à terme, un code commité propre et aucune entrée simulée. Scénarios de coûts : `REALISTIC` et au moins un
scénario majoré, conservés ensemble. p ajusté jamais inférieur au p brut. Aucun résultat ne prédit une rentabilité.

**Bibliothèque.** `StrategySpec` sans statut ; signal ou entrée, et sortie ; règle de stop serveur ; paramètres bornés
(type, bornes, pas) ; la taille n'est jamais un composant ; commit complet. `StrategyStatusChange` : naissance en
`DRAFT` ; le laboratoire propose au plus `LAB_CANDIDATE` ; `DEMO_ADMITTED`, `OFFENSIVE_QUALIFIED` (après admission,
avec l'empreinte du certificat) et `SUSPENDED` sont des actes du propriétaire ; `RETIRED` est définitif.

**Mémoire sans rétroactivité.** `KnowledgeEntry` versionnée ; hors hypothèse, preuves, provenances et
`evidence_data_until` obligatoires. `usable_at(t)` : révision connue à t et preuves antérieures à t ;
`knowledge_as_of(entries, t)` rend la dernière révision utilisable de chaque connaissance. Une connaissance réfutée ou
usée reste en mémoire.

**Régimes.** Portée `SYMBOL`, `ASSET_CLASS`, `UNIVERSE` ou `MARKET` avec sa seule référence ; unité de temps et
horizon ; `confidence` obligatoire si estimé ; `INSUFFICIENT_DATA` motivé, sans régime ni probabilité ;
`valid_until > as_of` ; `model_trained_until <= available_at`. `usable_at(t)` : encore valide, et publié à t ou
recalculé par un modèle entraîné avant `as_of <= t`.

## 3. Reste à faire pour ces contrats

- Après la fusion de la PR 1.3 : importer `Timeframe` depuis `traderia.core.contracts.market` à la place du `Literal`
  local (ADR 0035 §2 d), puis rebase.
- `docs/contracts/README.md` (section Laboratoire, comptes `FROZEN_V1` 63, `DRAFT_V0` 13, 76 schémas) : mis à jour par
  la coordination après la fusion.
