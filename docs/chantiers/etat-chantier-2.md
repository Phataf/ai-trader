# État du chantier 2 — AI Research Lab (lot 2, jalons 2.1 à 2.8)

Fichier de continuité **propre à ce chantier**, tenu par sa session à chaque fin de jalon, décision du propriétaire
ou pause. Il prime sur la mémoire de la conversation. La coordination le reporte dans `docs/PROGRESS.md`,
`docs/NEXT_STEPS.md` et `CHANGELOG.md`.

| Élément | État |
| --- | --- |
| Prompt | `prompts/CHANTIER-2-research-lab.md` |
| Worktree | `C:\Users\Administrateur\Downloads\tia-lab` |
| Branche en cours | `lot2/jalon-2.1` (base `efd28e6` = `origin/main` au 2026-12-06 ; rien de commité) |
| PR en cours | Aucune : à ouvrir après la fusion de la PR 1.3 et le rebase |
| Jalon en cours | 2.1 — contrats revus par la coordination (ADR 0035), paquet `traderia.lab.data` écrit et testé sur données fictives |
| Prochain point d'arrêt | Fusion de la PR 1.3, puis rebase, `Timeframe` importé, suite complète annoncée à la coordination, commit, PR |

## Fait

- 2026-12-06 : synchronisation vérifiée (`lot2/jalon-2.1` = `origin/main`).
- 2026-12-06 : contrats `lab` stabilisés puis ajustés selon le propriétaire (trois buts distincts, segment scellé
  nommé, essais abandonnés, scénarios de coûts réaliste et majorés, régimes par instrument et horizon avec
  incertitude) et la coordination (ADR 0035 §2 a, b, c : portée, validité et rejeu des régimes ; connaissances sans
  rétroactivité ; provenance la plus faible partout ; recommandations `checked_by = OWNER` et commit complet). Les huit
  contrats passent dans `FROZEN_V1` (gel effectif à la fusion). Détail : `docs/lab/contrats.md`.
- 2026-12-06 : paquet `traderia.lab.data` : catalogue immuable avec empreintes et vérification d'intégrité,
  instantanés Parquet lisibles par `MarketStore.as_of`, adaptateur CSV MT5 (droits, provenance `ext-…`, empreintes
  attendues, convention horaire New York + décalage), contrôle qualité en douze constats, générateur `SIMULATED`
  déterministe à régimes de volatilité. Détail : `docs/lab/donnees.md`.
- 2026-12-06 : vérification documentaire des droits de l'historique FTMO (`docs/lab/donnees.md` §5) : droits **non
  encore suffisamment établis** ; rien téléchargé.

## En cours

- Jalon 2.1 : finalisation (rebase après 1.3, `Timeframe`, suite complète, PR). Reste éventuel du périmètre : commande
  `traderia lab data` (import, génération, vérification, liste) — à faire dans cette PR ou au 2.2 selon le temps.

## Décisions du propriétaire propres au chantier

- 2026-12-06 : démarrer le jalon 2.1 sans refaire le cadrage ; laboratoire autonome non limité à des stratégies
  prédéfinies ; résultats négatifs conservés et exploités ; provenances séparées ; aucune rentabilité réelle déduite
  de données historiques ou synthétiques ; aucun service payant ; aucune promotion ni fusion automatique.
- 2026-12-06 : orientation des huit contrats validée ; gel après revue ciblée de la coordination ; exploration,
  confirmation et qualification prospective distinctes ; un test scellé ne sert pas indéfiniment ; trace de tous les
  essais ; coûts réalistes et majorés conservés ; `RegimeState` par instrument et horizon, avec incertitude et
  absence d'information.
- 2026-12-06 : historique FTMO utilisable pour la recherche préliminaire sous réserve des droits sur les données
  elles-mêmes ; conclusions à présenter avant le téléchargement ; jamais assimilé à XM. Commit, push et PR après
  validation des contrats par la coordination.

## Décisions de la coordination

- 2026-12-06 : `contracts/__init__.py` modifiable par la PR 2.1 pour ce seul objet ; ADR 0035 rédigée par la
  coordination (à citer, pas à dupliquer) ; migration `0002` réservée au schéma `lab` du jalon 2.2 (la `0003` à la
  coordination ensuite) ; `RegimeState` complet dès le gel, relu par le chantier 3 sans pouvoir bloquer ;
  `docs/contracts/README.md` mis à jour par la coordination après fusion ; `Timeframe` importé de
  `core/contracts/market.py` après la PR 1.3 (ordre : PR 1.3, PR 2.1 rebasée, contrats v2 et migration 0003).
- Ressources : tests ciblés et `pytest -m "not demo and not integration"` pendant le développement ; suite complète
  avant la PR seulement, après avoir prévenu la coordination et vérifié 1,5 Go libres.

## Propositions à la coordination

- Aucune en attente (les cinq demandes du 2026-12-06 ont reçu réponse).

## Points ouverts pour le propriétaire

- **FTMO** : lire les conditions générales de FTMO (PDF sur `cdn.ftmo.com`, à ouvrir avec votre accord) et épingler
  le commit du dépôt ; puis décider de l'import (votre décision sera consignée dans la `DatasetLicence`).

## Anomalies ouvertes

- (aucune)

## Résultats de tests réellement exécutés

- 2026-12-06, worktree `tia-lab`, Windows 10, Python 3.13 : première étape, `uv run pytest -m "not demo"` → 698
  réussis, 1 ignoré.
- 2026-12-06, après les ajustements et `traderia.lab.data` : `uv run pytest -m "not demo and not integration"` → 651
  réussis, 1 ignoré (`test_vault.py:37`, hors Windows), 100 désélectionnés ; `tests/contract` → 467 réussis ;
  `tests/unit/test_lab_data.py` → 27 réussis ; `ruff check .` et `ruff format --check .` propres ; `mypy` strict sans
  erreur (129 fichiers) ; `lint-imports` 9 contrats respectés ; 76 schémas exportés. Suite complète avec PostgreSQL
  non relancée depuis (réservée à l'étape avant la PR).
