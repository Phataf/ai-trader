# Contrats du laboratoire (v1, jalon 2.1)

Version du 2026-12-06, chantier 2. Décision : **ADR 0035 « Gel des contrats du laboratoire (v1) »**, rédigée par la
coordination et acceptée par le propriétaire le 2026-12-06, avec ses exigences ajoutées (§2, points 5 et 6) ; le gel
devient effectif à la fusion de la PR du jalon 2.1. Code : `src/traderia/core/contracts/lab.py` (huit contrats dans
`FROZEN_V1`) ; schémas : `schemas/` ; tests : `tests/contract/test_lab_contracts.py`. Après le gel, toute modification
passe par une ADR et une montée de version.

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
`RegimeState.data_origin` est la provenance la plus faible de `input_origins`. Chaque jeu de données déclare sa source
de prix (`price_source`), préfixée selon la provenance (`xm-demo`, `xm-real`, `ext-`, `sim-`) : une source externe ou
simulée ne peut pas porter le nom d'un flux XM.

**Nature de l'affirmation (ADR 0035 §2.6).** `ExperimentSpec`, `ExperimentResult` et `KnowledgeEntry` portent `claim` :

| `claim` | Objet | Données simulées |
| --- | --- | --- |
| `MARKET` (par défaut) | Marchés réels : rentabilité, avantage, comportement d'un instrument, régime | Une seule entrée simulée interdit `SUPPORTED`, une confirmation et un régime `VALIDATED` |
| `TECHNICAL` | Exactitude d'un calcul ou d'une chaîne, puissance, calibrage, robustesse d'un outil | Peut conclure |
| `SYNTHETIC` | Hypothèse explicitement synthétique | Données simulées seulement |

Une affirmation `TECHNICAL` ou `SYNTHETIC` ne prouve jamais une affirmation `MARKET`, un changement de statut ni un
certificat : le contrat ne voit pas la nature des expériences citées, le registre (2.2) l'impose. La qualification
prospective est toujours `MARKET` ; `RegimeState` est une affirmation de marché.

**Catalogue.** Instantané acquis après sa dernière donnée (`acquired_at >= period_end`, borne la date de connaissance
des modèles d'IA) ; historique externe : droits de recherche et de conservation prouvés et vérifiés par le propriétaire
(`DatasetLicence.checked_by = OWNER`) ; `SIMULATED` si et seulement si un générateur est décrit ; empreinte du contenu
= `dataset_content_digest(files)` ; fichiers bruts reçus (`source_files`) conservés avec leurs empreintes ; verdict
qualité = `quality_verdict(findings)`.

**Trois buts distincts, plus l'étude descriptive.**

| But | Correction | Données | Ce qu'il peut établir |
| --- | --- | --- | --- |
| `EXPLORATORY` | Benjamini-Hochberg | Toutes, étiquetées | Un tri d'hypothèses ; jamais une qualification |
| `CONFIRMATORY` | Holm | Segment scellé obligatoire, jamais ouvert ; aucune entrée simulée pour `MARKET` | Une confirmation sur le passé, une seule fois par segment |
| `PROSPECTIVE` | Holm | XM seulement, postérieures à l'enregistrement (`STRATEGY_FORWARD`) | La mesure qui alimente les portes |
| `DESCRIPTIVE` | Aucune | Toutes | Régularités, profils, autopsies |

**Segments scellés identifiés par leur contenu (ADR 0035 §2.5).** `ChronologicalSplit` nomme le segment (`holdout_id`)
et en donne les instruments (`holdout_symbols`, présents dans les jeux cités). `ExperimentSpec.sealed_segment()` en
déduit un `SealedSegment` canonique : tous les jeux de données de l'expérience et leurs sources de prix, les
instruments, la période `[validation_end, end)`. `segments_overlap(a, b)` : même jeu ou même source de prix, un
instrument commun et une période commune, quels que soient les noms. `ExperimentResult.opened_holdout` consigne le
segment ouvert par son contenu. Registre global (2.2, en ajout seul) : ouverture consignée avant toute lecture ; un
segment ouvert, ou qui en chevauche un ouvert, ne confirme plus jamais (réplication comprise) et ne sert qu'à
l'exploration déclarée. Les données XM arrivées après l'enregistrement d'une expérience prospective sont neuves par
construction.

Limite assumée : deux flux différents du même marché sur la même période (par exemple l'or chez XM et chez un autre
courtier) ne se chevauchent pas au sens de l'ADR, alors que leurs trajectoires sont presque identiques. Proposition
pour le registre 2.2 : signaler ce cas, et le refuser pour une confirmation `MARKET` si la coordination l'accepte.

**Préenregistrement.** Test principal unique ; graine, critères de succès, d'échec et de futilité, taille minimale et
son unité, budgets ; versions exactes des jeux de données ; pour une stratégie : version précise, coûts déclarés,
scénarios majorés au moins aux planchers (spreads ×1,5, coûts +25 %), échantillon en trades ; backtest : séparation
chronologique avec embargo en jours de trading.

**Résultats.** Tout essai est conservé : `COMPLETED`, `FUTILE`, `ABORTED`, `ABANDONED` (retiré avant exécution, compté
dans sa famille), `INVALIDATED` (cite le résultat invalidé, qui reste) ; `analysis` obligatoire. `SUPPORTED` exige un
essai mené à terme, un code commité propre et, pour une affirmation `MARKET`, aucune entrée simulée. Scénarios de coûts : `REALISTIC` et au moins un
scénario majoré, conservés ensemble. p ajusté jamais inférieur au p brut. Aucun résultat ne prédit une rentabilité.

**Bibliothèque.** `StrategySpec` sans statut ; signal ou entrée, et sortie ; règle de stop serveur ; paramètres bornés
(type, bornes, pas) ; la taille n'est jamais un composant ; commit complet. `StrategyStatusChange` : naissance en
`DRAFT` ; le laboratoire propose au plus `LAB_CANDIDATE` ; `DEMO_ADMITTED`, `OFFENSIVE_QUALIFIED` (après admission,
avec l'empreinte du certificat) et `SUSPENDED` sont des actes du propriétaire ; `RETIRED` est définitif.
Depuis l'ADR 0036, amendement 1, le registre refuse une admission dont les preuves ne sont pas recevables, même signée,
et bloque les nouvelles entrées si une preuve tombe ensuite. Le contrat ne change pas.

**Mémoire sans rétroactivité.** `KnowledgeEntry` versionnée ; hors hypothèse, preuves, provenances et
`evidence_data_until` obligatoires. `usable_at(t)` : révision connue à t et preuves antérieures à t ;
`knowledge_as_of(entries, t)` rend la dernière révision utilisable de chaque connaissance. Une connaissance réfutée ou
usée reste en mémoire.

**Régimes.** Portée `SYMBOL`, `ASSET_CLASS`, `UNIVERSE` ou `MARKET` avec sa seule référence ; unité de temps et
horizon ; `confidence` obligatoire si estimé ; `INSUFFICIENT_DATA` motivé, sans régime ni probabilité ;
`valid_until > as_of` ; `model_trained_until <= available_at`. `usable_at(t)` : encore valide, et publié à t ou
recalculé par un modèle entraîné avant `as_of <= t`.

## 3. Reste à faire pour ces contrats

- Fait : `Timeframe` importé de `traderia.core.contracts.market` (ADR 0035 §2.4), après la fusion de la PR 1.3.
- Registre 2.2 : refus des segments qui chevauchent un segment ouvert ; nature `MARKET` exigée des preuves citées par
  une connaissance `MARKET`, un changement de statut ou un certificat.
- `docs/contracts/README.md` (section Laboratoire, comptes `FROZEN_V1` 63, `DRAFT_V0` 13, 76 schémas) : mis à jour par
  la coordination après la fusion.
