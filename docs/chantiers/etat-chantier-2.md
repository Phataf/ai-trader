# État du chantier 2 — AI Research Lab (lot 2, jalons 2.1 à 2.8)

Fichier de continuité **propre à ce chantier**, tenu par sa session à chaque fin de jalon, décision du propriétaire
ou pause. Il prime sur la mémoire de la conversation. La coordination le reporte dans `docs/PROGRESS.md`,
`docs/NEXT_STEPS.md` et `CHANGELOG.md`.

| Élément | État |
| --- | --- |
| Prompt | `prompts/CHANTIER-2-research-lab.md` |
| Worktree | `C:\Users\Administrateur\Downloads\tia-lab` |
| Branche en cours | `lot2/jalon-2.1`, rebasée sur `origin/main` `81ec0c9` (PR 1.3 fusionnée) |
| PR en cours | PR 2.1 (numéro dans le compte rendu à la coordination) ; aucune fusion par le chantier |
| Jalon en cours | 2.1 — contrats gelés à la fusion (ADR 0035 acceptée, points 1 à 6), `traderia.lab.data` |
| Prochain point d'arrêt | Revue et fusion de la PR 2.1 par le propriétaire ; puis jalon 2.2 (registre, migration `0002`) |

## Fait

- 2026-12-06 : contrats `lab` stabilisés selon le propriétaire et la coordination, puis complétés des points 5 et 6
  de l'ADR 0035 : segments scellés identifiés par leur contenu (`SealedSegment`, `segments_overlap`,
  `price_source`, `holdout_symbols`, segment obligatoire pour toute confirmation) et nature de l'affirmation
  (`claim` : `MARKET`, `TECHNICAL`, `SYNTHETIC`). Huit contrats dans `FROZEN_V1`. Détail : `docs/lab/contrats.md`.
- 2026-12-06 : `Timeframe` importé de `core/contracts/market.py` (ADR 0035 §2.4) après la fusion de la PR 1.3.
- 2026-12-06 : paquet `traderia.lab.data` (catalogue immuable et empreintes, import CSV MT5, contrôle qualité,
  générateur simulé), testé sur données fictives seulement. Détail : `docs/lab/donnees.md`.
- 2026-12-06 : `.gitignore` : exception `!src/traderia/lab/data/` (la règle `data/` excluait le paquet source),
  acceptée par la coordination ; seuls des fichiers Python y sont suivis.
- 2026-12-06 : vérification des droits de l'historique FTMO terminée côté chantier (`docs/lab/donnees.md` §5) :
  conditions FTMO du 1er novembre 2026 lues (5.2, 9.1, 9.3, 9.4.3, 9.4.5) ; droits **non établis**, conditions
  contraires à la copie ; recommandation : ne pas importer. Contradictions consignées (fuseau horaire non confirmé,
  spreads « compte réel » inexpliqués, collecte non reproductible). Rien téléchargé.

## En cours

- PR 2.1 ouverte, en attente de revue. Jalon 2.2 à démarrer après la fusion.

## Préparation du jalon 2.2 (après fusion de la 2.1)

- Registre persistant (migration `0002`, sous coordination ; une migration appliquée n'est plus modifiée) :
  préenregistrements, résultats de tous les essais (interrompus, abandonnés, invalidés compris), journal en ajout seul
  des ouvertures de segments scellés, consigné avant toute lecture, avec refus des chevauchements entre expériences
  distinctes (tests dédiés) ; liens de preuve contrôlés (`MARKET` ne cite que du `MARKET`).
- Reproductibilité : empreinte canonique des spécifications, commit, verrou des dépendances, empreintes des jeux.
- Données XM : lecture des instantanés de la collecte du chantier 1 (`origin=XM_DEMO`) dans le catalogue, avec
  `price_source` `xm-demo…` ; source prioritaire de validation pour XM dès qu'elle existe.
- Boucle de recherche automatisable (hypothèse, préenregistrement, données, exécution, analyse, causes d'échec,
  mémoire, nouvelles hypothèses), ouverte à des générateurs d'hypothèses humains, statistiques ou IA sous budgets.

## Décisions du propriétaire propres au chantier

- 2026-12-06 : démarrer le jalon 2.1 sans refaire le cadrage ; laboratoire autonome non limité à des stratégies
  prédéfinies ; résultats négatifs conservés ; provenances séparées ; aucune rentabilité déduite de données
  historiques ou synthétiques ; aucun service payant ; aucune promotion ni fusion automatique.
- 2026-12-06 : orientation des huit contrats validée ; exploration, confirmation et qualification prospective
  distinctes ; coûts réalistes et majorés conservés ; `RegimeState` par instrument et horizon.
- 2026-12-06 (validation du jalon 2.1) : gel à la fusion validé ; protection persistante et globale des échantillons
  scellés contre la réutilisation indirecte ; toutes les tentatives conservées ; données simulées pour tests techniques
  et hypothèses synthétiques seulement ; FTMO : téléchargement non autorisé, la source ne bloque pas le laboratoire ;
  données XM prioritaires dès que le chantier 1 les fournit ; jalon 2.2 après intégration de la 2.1, cycle de recherche
  progressivement automatisé, ouvert aux modèles d'IA sous limites de ressources et de coûts.

## Décisions de la coordination

- 2026-12-06 : `contracts/__init__.py` modifiable par la PR 2.1 pour ce seul objet ; ADR 0035 rédigée par la
  coordination ; migration `0002` réservée au schéma `lab` du jalon 2.2 (`0003` à la coordination) ; `RegimeState`
  relu par le chantier 3 sans pouvoir bloquer ; `docs/contracts/README.md` mis à jour par la coordination.
- 2026-12-06 : ADR 0035 acceptée avec les points 5 et 6 ; exception `.gitignore` acceptée ; créneau PostgreSQL
  accordé avant la PR ; la coordination termine aussi la vérification FTMO de son côté.
- Ressources : tests ciblés et `pytest -m "not demo and not integration"` pendant le développement ; suite complète
  avant une PR seulement, après avoir prévenu la coordination et vérifié 1,5 Go libres.

## Propositions à la coordination

- Registre 2.2 : signaler (et refuser pour une confirmation `MARKET`, si acceptée) un segment qui couvre le même
  marché et la même période sur un autre flux de prix (par exemple l'or XM et l'or d'un autre courtier).
- `research/sim_v2` a utilisé l'historique FTMO : ses droits ne sont pas établis (conditions FTMO 9.4.3).

## Points ouverts pour le propriétaire

- FTMO : décision finale (recommandation du chantier : abandonner cette source).

## Anomalies ouvertes

- (aucune)

## Résultats de tests réellement exécutés

- 2026-12-06, avant rebase (base `efd28e6`) : non représentatifs de l'état intégré, conservés pour mémoire (651
  réussis hors PostgreSQL).
- 2026-12-06, état intégré (rebase sur `81ec0c9`, `Timeframe` commun, points 5 et 6), Windows 10, Python 3.13 :
  `uv run pytest -m "not demo"` (PostgreSQL compris) → **895 réussis, 1 ignoré** (`test_vault.py:37`, hors Windows) ;
  `tests/contract/test_lab_contracts.py` et `tests/unit/test_lab_data.py` → 187 réussis ; `ruff check .` et
  `ruff format --check .` propres ; `mypy` strict sans erreur (136 fichiers) ; `lint-imports` 9 contrats respectés ;
  76 schémas exportés (4 mis à jour).
