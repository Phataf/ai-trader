# Jalon 2.5 — Espace de stratégies évolutif (plan validé)

Statut : **accepté en principe par le propriétaire le 2026-12-08** (réponses au § 4), relu par la coordination.
Dépend de la 2.4 (PR #34, fusionnée). Hors ligne : aucune donnée XM nouvelle, aucun ordre, aucun appel d'IA, aucun import FTMO.

## 1. Objet (prompt du chantier 2, § 3)

Une bibliothèque versionnée de stratégies (`StrategySpec`, statuts `DRAFT` à `RETIRED`) ; des stratégies décrites
par composants (signal, filtre, entrée, sortie, horizon, gestion) aux paramètres bornés ; un générateur de variantes
sous budget, qui passe toujours par le registre ; des stratégies déterministes dans `traderia.strategies`, qui ne
produisent que des intentions.

## 2. Ce que la 2.5 ne fait pas

- **Aucune stratégie ne devient opérationnelle.** Le laboratoire ne donne que `DRAFT`, `LAB_CANDIDATE` et `RETIRED`
  (`LAB_SETTABLE_STATUSES`, contrat figé). `DEMO_ADMITTED`, `OFFENSIVE_QUALIFIED` et `SUSPENDED` sont des actes du
  propriétaire, et `OFFENSIVE_QUALIFIED` passe par la porte statistique du contrôle (ADR 0009) sur des mesures
  prospectives XM (jalon 2.8). Un résultat de la 2.5 est un **résultat technique ou une conclusion de recherche**,
  jamais une qualification.
- Aucune donnée nouvelle : uniquement les jeux `SIMULATED` à graine fixe, les reproductions historiques déjà
  autorisées (`research/sim_v2`, `research/sim_v3`, empreintes épinglées) et les jeux `EXTERNAL_HISTORICAL` déjà au
  catalogue. Aucun import ni collecte FTMO. Aucun segment scellé ouvert pour régler un paramètre.
- Aucune martingale, grille, moyenne à la baisse ni élargissement de stop (règle absolue 6) : refusés à la
  composition, pas seulement au contrôle.

## 3. Incréments

1. **Bibliothèque et journal de statuts (Python, sans migration).** `traderia.lab.library` enregistre une version
   (`lab.strategies`, schéma de la 0002) et ses changements de statut (`lab.strategy_status_changes`, ajout seul),
   sous le verrou `lab.strategy:` déjà réservé. Transitions du laboratoire seulement : naissance en `DRAFT`, puis
   `LAB_CANDIDATE` ou `RETIRED`. `LAB_CANDIDATE` exige, pour chaque expérience citée, un résultat non invalidé
   `SUPPORTED` de prudence justifiée (`has_evidence_prudence`, règle de la 2.4) ; un résultat historique y reste une
   conclusion de recherche. Une version est figée : un changement de règle est une nouvelle version
   (`parent_version`), jamais une modification.
2. **Composants déterministes dans `traderia.strategies`.** Un composant est une fonction pure des barres closes
   visibles (aucune barre future, tests d'anticipation de la 2.3 réutilisés) ; une stratégie compose ses
   composants et ne rend que des intentions avec un stop serveur. Garde de composition : sortie obligatoire, stop
   initial obligatoire, aucun ajout à une position perdante, aucune taille qui dépend du résultat précédent. Un
   adaptateur unique la présente au moteur de backtest (`BacktestStrategy`) ; le même objet servira le parcours
   d'intentions du chantier 1 (incrément 4).
3. **Paramètres bornés et générateur de variantes sous budget.** Les variantes se tirent dans `parameter_space`
   (bornes et pas du contrat), dans un ordre déterministe et à graine fixe. Chaque variante est une expérience
   **préenregistrée dans la famille de la stratégie avant tout résultat**. Le budget est un nombre maximal de
   variantes par famille, versionné dans `config/lab/variants.yaml` comme les seuils de la 2.4 (ajout seul,
   empreinte épinglée). Toutes les variantes comptent dans la correction de famille, le PBO et le nombre d'essais du
   Sharpe dégonflé, y compris les abandonnées (règle de la 2.4). Un budget épuisé arrête la génération ; il ne se
   relève pas en cours de famille.
4. **Préparation du premier parcours FakeBroker (avec le chantier 1).** Le laboratoire fournit la stratégie et un
   test de parité : sur les mêmes barres, les intentions rendues par l'adaptateur de backtest et celles rendues au
   parcours `TradeIntent` -> Risk Engine -> Compliance Engine -> `OrderCommand` -> `FakeBroker` sont identiques
   (instants, sens, niveaux, stop). Le laboratoire n'importe ni `traderia.mt5` ni `traderia.control` ; le test de
   parité vit dans `tests/integration/` sous la responsabilité partagée fixée par la coordination. La parité porte sur
   les intentions, jamais sur des tailles ou des ordres.
5. **Préparation de la consommation par le jalon 3.3, sans fuite temporelle.** Les connaissances et états de
   régime publiés pour l'agent passent par `LabReadPort` (visibilité de la 0006). Ajouts : un test de conformité qui
   publie depuis des résultats de la 2.4 et vérifie qu'à tout instant `t`, l'agent ne voit que des lignes
   visibles à `t`, dont chaque donnée utilisée a un `available_at` antérieur ou égal (`as_of`, `model_trained_until`,
   `valid_until` de `RegimeState`) ; un jeu de fixtures `InMemoryLabReader` pour le chantier 3, `SIMULATED`
   seulement, chaque ligne marquée recherche, jamais qualification.

## 4. Décisions du propriétaire (2026-12-08)

1. **Budget** : au plus **24 variantes par famille**, tous les essais comptés (abandonnés, interrompus, futiles).
2. **Premières familles** : une **cassure de tendance** et un **retour à la moyenne**, sur données autorisées ou
   synthétiques seulement. XAU-ORB reste au chantier 1 (jalon 1.12).
3. **Ordre** : incréments 1 à 3 d'abord ; puis la parité FakeBroker avec le chantier 1 (fichier de test tenu par le
   chantier 1, stratégie et intentions attendues fournies par le chantier 2, après la partie 2 du jalon 1.6) et la
   visibilité du laboratoire pour le jalon 3.3 (fixtures `InMemoryLabReader` `SIMULATED` seulement).
4. Aucune qualification XM par simulation ; préenregistrement de chaque variante et séparation de la confirmation
   (segment scellé jamais ouvert pour régler) ; aucun FTMO. La publication (PR) est autorisée séparément par le
   propriétaire.

## 5. Coordination

- Aucune migration prévue : les tables `lab.strategies` et `lab.strategy_status_changes` existent (0002). Si un
  besoin apparaît, numéro réservé auprès de la coordination, DDL revu avant écriture.
- Tests PostgreSQL seulement dans un créneau strict (commande exacte, échéance, libération explicite), sur bases
  jetables ; jamais `traderia_dev`.
- Dépendances : aucune (bibliothèque standard).
