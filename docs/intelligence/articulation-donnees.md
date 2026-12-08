# Articulation des données : courtier, sources, laboratoire et décisions de l'AI Trader

Date : 2026-12-07. Contexte : les comptes de démonstration XM A, B et C sont créés (100 USD virtuels chacun). Le
compte A est connecté dans MetaTrader 5, en mode Hedging, sur XMGlobal-MT5 9. Le chantier 1 prépare les premiers
tests en lecture seule. Ce document décrit comment les données se rejoignent jusqu'à une décision. Il ne change aucun
contrat.

## 1. Les quatre flux et leur provenance

| Flux | Produit par | Contrat | Provenance | Lu par l'agent via |
| --- | --- | --- | --- | --- |
| Marché et compte XM : cours, écarts, symboles, positions, refus | Connecteur MT5 et collecte (chantier 1) | Contrats de marché et de compte, figés | `XM_DEMO` (mesure XM), jamais confondu avec autre chose | `MarketStore.as_of`, état du compte en lecture seule |
| Informations financières : actualités, calendriers, macroéconomie, fondamentaux, sentiment, positionnement | Gestionnaire de sources (chantier 3) | `SourceItem` (ADR 0038) | `EXTERNAL_HISTORICAL` ou `SIMULATED`, plus le mode d'acquisition, le fondement de la disponibilité, la révision et le millésime | Market Intelligence Engine (3.3), jamais directement |
| Connaissances et régimes du laboratoire | AI Research Lab (chantier 2) | `KnowledgeEntry`, `RegimeState` | Selon l'étude | `LabReadPort` (option C) |
| Décisions de l'agent et refus du contrôle | AI Trader (3.6), Risk et Compliance (chantier 1) | `AgentDecision` (brouillon), `TradeIntent`, `RiskDecision`, `CheckResult` | La plus faible des entrées | Mémoire de décision (3.5), vue des refus en lecture seule |

## 2. Une seule règle de temps

Toute décision se prend à un instant `t` unique, **enregistré tel quel** (jamais « maintenant » recalculé).

- **Marché XM** : les données arrêtées à `t` (`MarketStore.as_of(t)`).
- **Sources** : contenus avec `recorded_at <= t` et `available_at <= t`, en dernière révision visible à `t`. Un
  historique dont la disponibilité n'est qu'affirmée (`PROVIDER_CLAIM`) n'entre jamais dans une évaluation
  confirmatoire.
- **Laboratoire** : `recorded_at <= t`, `visible_from <= t` (0006) et `usable_at(t)` ; refus typé dans les 5 dernières
  secondes en direct, traduit en abstention.
- **Synthèse** : l'`IntelligenceSnapshot` à `as_of = t` refuse tout fait non utilisable à `t`.

Le rejeu d'une décision relit tout avec le même `t` : il doit être égal au direct (ticket B3).

## 3. De la source à la décision

```
SourceItem (quarantaine, untrusted)
   │  normalisation par type, déduplication (grappes), révisions, fraîcheur, contradictions
   ▼
IntelligenceFact (OBSERVED, ESTIMATED, MISSING, STALE, CONFLICTING ; untrusted si tiré d'un contenu externe)
   │  + faits de marché XM (TECHNICAL, LIQUIDITY, EXECUTION_COST), + régimes et connaissances du laboratoire
   ▼
IntelligenceSnapshot à t (lacunes déclarées, provenance la plus faible)
   │  agent : observer, analyser, sélectionner les instruments, évaluer, ou s'abstenir
   ▼
AgentDecision (ACT, ABSTAIN ou ESCALATE ; justification, références des faits et des modèles, t enregistré)
   │  seulement si ACT
   ▼
TradeIntent ─► Risk Engine ─► Compliance Engine ─► OrderCommand signée ─► passerelle d'exécution
```

- **Symboles.** Un contenu de source cite des symboles génériques (EURUSD, US500, AAPL). Le rapprochement avec les
  symboles XM (suffixes et noms des CFD) passe par l'univers publié par le contrôle. Les noms exacts sont une
  hypothèse nommée, vérifiée en démo et consignée dans `docs/runbook/xm-facts.md`.
- **Coûts réels.** Écarts, commissions et swaps viennent des mesures XM (`XM_DEMO`), jamais d'une source externe.
- **Mode Hedging du compte A.** Il permet plusieurs positions sur un même symbole. Il n'ouvre aucune exception : le
  contrôle juge chaque intention. Une couverture ne sert jamais à contourner un stop ou une limite de risque, et il n'y
  a ni grille ni moyenne à la baisse (règle 6).

## 4. Quand l'agent s'abstient

L'abstention est une décision à part entière, enregistrée avec ses motifs. Elle est obligatoire quand :
- un fait nécessaire à la thèse est `MISSING`, `STALE` ou `CONFLICTING` sans résolution, par exemple un calendrier
  absent avant une publication majeure ;
- la seule preuve est une actualité non confirmée par une source indépendante, alors que la thèse en dépend ;
- les données XM du symbole sont incomplètes ou anciennes (cotation figée, écart anormal) ;
- le laboratoire refuse la lecture (marge de visibilité) ;
- la passerelle de modèles rend un refus de budget ou une sortie invalide ;
- le contrôle a refusé une intention de même thèse : pas de variante pour contourner (ADR 0037 §8).

## 5. Étapes suivantes, par jalon

| Jalon | Apport |
| --- | --- |
| 3.2 (en cours) | Sources : quarantaine, droits, budgets, révisions, déduplication, fraîcheur ; essais des sources gratuites sur accord |
| 3.3 | Market Intelligence Engine : normalisation en `IntelligenceFact`, résolution des contradictions pondérée par la fiabilité, synthèse à `t` avec lacunes |
| 3.4 | Sélection des instruments sur l'univers éligible publié par le contrôle ; mémoire de décision avec le `t` interrogé (B3) |
| 3.5 et 3.6 | Mémoire décisionnelle, puis agent B et C ; abstention calibrée ; lecture des refus |
| 3.8 | Branchement en démo sur les comptes B et C, sur accord du propriétaire |
