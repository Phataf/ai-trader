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

## 6. Avancement (2026-12-12, branche locale `lot2/jalon-2.5`, rien de publié)

| Incrément | État | Preuve exécutée |
| --- | --- | --- |
| 1. Bibliothèque et statuts | fait | tests unitaires ; tests PostgreSQL écrits, **jamais exécutés** (créneau à demander) |
| 2. Composants et stratégies | fait | tests unitaires, hors ligne |
| 3. Variantes sous budget | fait | tests unitaires, hors ligne ; test PostgreSQL écrit, **jamais exécuté** |
| 4. Parité FakeBroker | côté laboratoire fait ; test de bout en bout en attente du jalon 1.7 | `tests/strategy_parity_support.py`, attendus vérifiés par un calcul indépendant |
| 5. Fixtures pour la 3.3 | fait, à relire par le chantier 3 | `tests/lab_memory_support.py`, tests d'anticipation |

Suite hors ligne sur la branche, le 2026-12-12 (`-m "not demo and not integration"`) : **2360 réussis, 1 ignoré**
(`test_vault.py:37`), 0 échec ; ruff, mypy strict (357 fichiers) et lint-imports (12 contrats) propres. Ces résultats sont **techniques** : données fictives `SIMULATED`, aucun avantage de marché affirmé, aucune
qualification.

Choix faits à l'écriture :

- **Liste fermée de composants** (`traderia.strategies.components`). Aucun composant ne gère une position, n'y ajoute
  ou ne choisit une taille. Le livre lu par une stratégie se réduit à « ce symbole est-il exposé ? ».
- **Une version ne s'exécute que si le code présent dit la même chose** que la version enregistrée (règles, composants,
  domaine, famille). Sinon : refus, avant toute expérience.
- **Décision à l'instant exact d'une clôture.** Une barre manquante ne fait pas rejouer la précédente. L'appelant du
  parcours FakeBroker (incrément 4) fournira donc cet instant, pas l'heure murale.
- **Provenance** : une intention de provenance autre que `SIMULATED` exige des barres de cette même provenance.
- **Budget** : toute version enregistrée compte, écrite à la main ou générée, base et retirées comprises. La famille
  garde le budget en vigueur à sa première version. Le plafond de 24 est aussi une borne du code.
- **Ordre d'exploration** fixé par la configuration : l'appelant demande un nombre de variantes, jamais lesquelles.
- **Aucune variante générée après une première lecture de données par la famille** (lecture stricte du § 3).

Limites connues :

- Le plafond de 24 est encore appliqué en Python, pas par la base. La garde atomique demandée par le propriétaire le
  2026-12-12 est proposée dans `docs/lab/budget-variantes-garde.md` (migration `0014` provisoire, DDL à revoir, jamais
  exécuté).
- **Parité, état du chantier 1 (2026-12-12)** : aucun point d'entrée unique ne reçoit encore une `TradeIntent` ;
  `RiskEngine.evaluate`, `ComplianceEngine.evaluate` et `CommandIssuer.issue` sont séparés, et la passerelle vers
  `FakeBroker` est le jalon 1.7, non commencé. `has_exposure` n'existe pas de leur côté. Exigence retenue par eux pour
  la 1.7 : vrai pour une position, un ordre en attente, une commande envoyée ou `UNKNOWN` non réconciliée, et vrai si
  l'état ne peut être lu.
- Les fixtures de la 3.3 sont fictives de bout en bout : elles ne viennent pas de résultats de la 2.4. La publication
  depuis des résultats enregistrés reste couverte par `tests/integration/test_lab_visibility.py`.
- **Tendance journalière à jour (2026-12-13, demande de la coordination)** : `trend-breakout` n'entre pas si la dernière
  barre journalière n'est pas celle de la dernière journée de marché. Sans calendrier : une journée sans barre
  journalière mais avec des barres de décision est une barre manquante, donc un refus ; sans aucune barre, c'est une
  fermeture (week-end, jour férié), admise jusqu'à 4 journées de suite. Faute de 24 heures de barres de décision pour
  trancher, refus. Limites : une panne qui efface **toutes** les barres d'une à quatre journées ressemble à une fermeture ;
  une journée manquante plus ancienne, à l'intérieur de la fenêtre, n'est vue qu'au-delà de 4 journées ; une journée
  manquante dont les seules barres sont dans la première ou la dernière heure de l'intervalle (séance d'une heure le
  dimanche soir) n'est pas vue. Le maximum de 4 journées est une règle de recherche,
  fixée avant tout résultat ; la changer donne une nouvelle version du composant. Composant `daily-trend` en `1.1.0`.
- **Stop et objectif ancrés sur l'exécution (2026-12-17, choix de la coordination, option 1)** : `trend-breakout`
  comptait ses distances depuis la clôture de la barre (l'offre), alors que l'ordre au marché s'exécute à la demande
  pour un achat. Le spread et l'écart depuis la clôture allongeaient le stop réel et raccourcissaient l'objectif réel :
  dans la séance simulée, 0,48 à 1,15 R à l'objectif au lieu de 1,5 R. La stratégie lit désormais la cotation
  exécutable à la décision (`MarketReader.quote`) : demande pour un achat, offre pour une vente ; sans cotation, ou avec
  une cotation antérieure à la décision, aucune entrée ; une cotation d'une autre provenance qu'une intention non
  simulée est refusée. Les niveaux restent posés une seule fois, avant l'ordre, et ne bougent plus : aucun
  réancrage après l'exécution, qui pourrait élargir un stop. Le Risk Engine dimensionne toujours sur son propre tick.
  Composants `range-stop` et `range-target` en `1.1.0` ; `mean-reversion` garde la clôture (son objectif est la
  moyenne, un niveau absolu ; son stop a le même biais, à traiter à part). Tests : `test_strategies_execution_anchor.py`.
- **Changements d'heure du serveur, limites connues et non corrigées.** La stratégie compte des journées de 24 heures et
  ne connaît pas le jour du serveur. Heures données pour un serveur fictif dont la journée commence à 22 h UTC l'hiver et
  à 21 h l'été :
  - en hiver, refus pendant l'heure qui précède la clôture de la journée : le lundi si le marché ferme le week-end, le
    dimanche et le lundi s'il est coté en continu ; le mardi si le marché ferme le week-end et que ce lundi est férié.
    L'AI Trader en direct perdra les mêmes heures, car il utilise le même composant ;
  - en été, aucun refus de trop, mais une barre du lundi manquante n'est constatée qu'une heure plus tard. Sur un marché
    continu, la barre de la journée de 23 heures est connue une heure en retard : les entrées du dimanche entre 21 h et
    22 h UTC reposent sur une tendance vieille d'un jour.
- **Date de création d'une version** : refusée à plus de 5 minutes avant ou 1 minute après l'heure d'enregistrement, donc
  une date antidatée ne choisit plus un budget de variantes plus ancien. Contrôle de la bibliothèque seulement ; une
  écriture SQL directe y échappe, sans pouvoir dépasser 24 une fois la garde en base intégrée.
- `traderia.strategies` ne dépend que du noyau : un test unitaire et, depuis le 2026-12-13, un contrat `import-linter`
  ajouté avec l'accord de la coordination.
