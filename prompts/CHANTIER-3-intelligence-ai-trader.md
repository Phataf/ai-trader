# Chantier 3 — Market Intelligence Engine et AI Trader (lot 3)

Prompt de session Claude Code, rédigé à la clôture du jalon 1.2 (2026-12-06). À lire avec `CLAUDE.md`,
`docs/PROGRESS.md`, `docs/NEXT_STEPS.md`, `docs/REFERENCE.md` (intelligence, sources, modèles, budgets), les ADR 0031
et 0033, et `docs/reports/jalon-1.2.md` (§12).

## Branche et worktree

```powershell
git worktree add ..\tia-intelligence -b lot3/intelligence main
```

PR par incrément, fusionnée par le propriétaire seulement, CI verte.

## Périmètre

- `src/traderia/models_gateway/` : passerelle multi-fournisseurs, registre des modèles, budgets, journal des appels
  (contrats `ModelRequest` / `ModelResponse`) ; fournisseurs factices pour les tests, aucun appel réseau en CI ;
- `src/traderia/sources/` : gestionnaire de sources, quarantaine, marquage `untrusted` de tout contenu externe ;
- `src/traderia/agent/` : Market Intelligence Engine et AI Trader (approches hybride B et agent C).

Interdit : importer `traderia.mt5`, `traderia.vault`, `traderia.control`, `traderia.notify` (import-linter). Aucun
modèle ne reçoit un secret ; les clés d'API sont lues par l'amorçage du service et passées par le port
`SecretStore`. L'agent n'est jamais limité aux décisions des algorithmes déterministes (ADR 0031), mais **toute**
proposition est un `TradeIntent` ou un `ManagementIntent` qui passe par le Risk Engine, le Compliance Engine et une
commande signée ; aucun raccourci.

## Interfaces stabilisées à utiliser

- `ContractStore` sous le rôle `tia_agent` : écrire des intentions (`TradeIntent`, `ManagementIntent`), idempotentes
  par identifiant ; publier sur `control.intents` dans la même transaction (`PgQueue.publish(..., connection=)`).
- Lecture : `MarketStore.as_of` (provenances nommées), métadonnées à une date, schéma `lab` (connaissances,
  résultats).
- Audit : `AuditLog` sur `PgChainedStream("audit_events", ...)` ; charges rédigées, jamais de contenu d'abonnement.

## Travail attendu

1. Passerelle de modèles : routage, budgets par jour et par expérience (`CostEntry`), délais, reprise, journal.
2. Sources : ingestion, quarantaine, évaluation sur 40 jours de marché (fenêtre indépendante du cycle, ADR 0020).
3. Market Intelligence Engine : synthèses horodatées avec `available_at`, sans anticipation.
4. AI Trader B et C : intentions motivées (`rationale`, `evidence_refs`, `model_refs`), calibration des
   probabilités, comparaison contrôlée A/B/C et recherche libre jamais mélangées (ADR 0031).

## Ce qui dépend du connecteur XM

Le branchement en démo exige la porte 1 (lot 1). Avant : rejeu sur données `SIMULATED` ou `EXTERNAL_HISTORICAL`,
intentions écrites dans une base de test, aucune commande signée (le contrôle n'est pas dans ce chantier).

## Ressources

Pas de modèle local lourd sur le poste de 16 Go sans accord ; appels de modèles réels seulement sur accord du
propriétaire et dans un budget signé.

## Compte rendu

Format de `prompts/LOT-1.md` §7 ; `docs/PROGRESS.md` et `docs/NEXT_STEPS.md` à jour.
