# Chantier 2 — AI Research Lab (lot 2)

Prompt de session Claude Code, rédigé à la clôture du jalon 1.2 (2026-12-06). À lire avec `CLAUDE.md`,
`docs/PROGRESS.md`, `docs/NEXT_STEPS.md`, `docs/REFERENCE.md` (laboratoire, portes, biais), `docs/ROADMAP.md`
(lot 2), les ADR 0009, 0020, 0021, 0031, 0033 et `docs/reports/jalon-1.2.md` (§12).

## Branche et worktree

```powershell
git worktree add ..\tia-lab -b lot2/research-lab main
```

PR par incrément cohérent, fusionnée par le propriétaire seulement, CI verte.

## Périmètre

- `src/traderia/lab/` et `src/traderia/strategies/` (stratégies déterministes : intentions seulement) ;
- tables `lab.*` (`experiment_specs`, `experiment_results`, `strategy_specs`, `knowledge_entries`) : écriture sous le
  rôle `tia_lab` ; toute nouvelle table passe par une migration `0002` présentée au propriétaire ;
- `research/` pour les études reproductibles.

Interdit (contrats `import-linter`) : importer `traderia.mt5`, `traderia.vault`, `traderia.control`,
`traderia.notify`. Le laboratoire ne passe aucun ordre, n'écrit ni intention ni décision, et n'a pas accès aux
commandes, au registre comptable ni aux registres de documents (droits PostgreSQL).

## Interfaces stabilisées à utiliser

- `MarketStore.as_of(kind, at, origins=[...], basis="event"|"ingested")` et `MarketStore.connect()` (vues DuckDB
  `ticks`, `bars`, `spreads`, dédoublonnées) : **toujours** nommer les provenances ; une barre n'est visible qu'à sa
  clôture ; ne jamais présenter un résultat `SIMULATED` ou `EXTERNAL_HISTORICAL` comme une mesure XM.
- `ContractStore.symbol_spec_as_of`, `ContractStore.calendar_as_of` : métadonnées à une date (pas d'anticipation).
- Lecture des transactions (`deals`, `trades`) et des résultats d'expériences sous `tia_lab`.
- File `lab.jobs` (`PgQueue`) pour les travaux longs ; consommateurs idempotents (livraison au moins une fois).

## Travail attendu

1. Registre d'expériences (`ExperimentSpec` déclarée **avant** de voir les résultats, famille de tests, correction
   de Holm), bibliothèque de stratégies (`StrategySpec`), mémoire des connaissances (`KnowledgeEntry`).
2. Moteur de backtest événementiel sur Parquet : coûts (spread, commission, swap, glissement), exécution réaliste,
   aucune information future (tests dédiés d'anticipation), résultats en R avec `data_origin`.
3. Reproduction de `research/sim_v2` et `sim_v3` comme tests de non-régression ; contrôle aléatoire (témoin).
4. Études : événements du calendrier, régimes, dérive, opportunités manquées, autopsies de trades.
5. Planification autonome des expériences dans un budget de calcul, sans jamais modifier une stratégie en service.

## Indépendant du connecteur XM

Tout le moteur et les études se développent sur données `SIMULATED` (générateurs déterministes, graine fixe) et
`EXTERNAL_HISTORICAL`. Les preuves de la porte 2 exigent des données `XM_DEMO` collectées au jalon 1.5 : ne jamais
conclure sur une stratégie à partir d'autres provenances.

## Ressources

DuckDB et pyarrow en mémoire : borner les requêtes (fenêtres de dates), `PRAGMA memory_limit='2GB'` au plus sur le
poste de 16 Go ; pas de backtest massif pendant la collecte continue ou une session d'interface.

## Compte rendu

Format de `prompts/LOT-1.md` §7 ; `docs/PROGRESS.md` et `docs/NEXT_STEPS.md` à jour.
