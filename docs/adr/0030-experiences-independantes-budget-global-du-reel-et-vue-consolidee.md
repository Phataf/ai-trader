# ADR 0030 — Expériences de démo indépendantes, budget global de perte du réel et vue consolidée

Statut : proposée, 2026-12-06. Principes fixés par le propriétaire le 2026-12-06 ; acceptation au point d'arrêt du
jalon 1.0 (gel des contrats), avec les ADR 0022 à 0029.

Précise les ADR 0020, 0021 et 0025, et REFERENCE §20.1.

## Contexte

Le propriétaire mène en démo trois expériences : le trader A (approche déterministe), le trader B (hybride) et le
trader C (agent décisionnaire). Chacune dispose de 100 USD de capital virtuel de référence, de son mandat et de son
budget de perte, et les pertes de l'une ne doivent jamais réduire le capital des autres. Il veut aussi une vue
consolidée : résultats, pertes, coûts et performance comparée, avec les coûts partagés comptés sans doublon.

En réel, un mandat vise un seul compte (ADR 0025, C3). Rien n'empêchait cependant de créer plusieurs mandats réels
pour additionner leurs budgets de perte au-delà de ce que le propriétaire accepte de perdre au total.

## Décision

1. **Expériences de démo indépendantes.** Chaque expérience a son compte de démo, son mandat signé, son registre
   virtuel (une chaîne par couple mandat et compte, ADR 0025), son capital de référence et son budget de perte :

   | Expérience | Compte | Approche | Mandat d'exemple |
   | --- | --- | --- | --- |
   | Trader A | `xm-demo-a` | `DETERMINISTIC` | `m1-demo` |
   | Trader B | `xm-demo-b` | `HYBRID` | `hybrid-demo` |
   | Trader C | `xm-demo-c` | `AGENT` | `agent-demo` |

   Aucun capital, budget ou verrou n'est mutualisé entre expériences. Les budgets de 100 USD des exemples sont à
   confirmer par le propriétaire. Il n'existe pas de budget global de démo ; la vue consolidée informe, elle ne
   bloque rien.
2. **Budget global de perte du réel** (`GlobalLossBudget`, contrat v1, signé par une clé `owner-*`). Il ne nomme aucun
   mandat et couvre d'office tous les mandats réels, présents et futurs. `real_loss_budget_refusals` refuse :
   - un mandat réel sans budget global signé ;
   - un mandat réel sans budget propre ;
   - un budget de mandat supérieur au plafond global ;
   - une somme des budgets des mandats réels actifs ou en attente supérieure au plafond global ;
   - deux mandats réels sur un même compte.

   L'état `GlobalLossBudgetState`, tenu par le Risk Engine sans IA, additionne la consommation de chaque mandat réel
   depuis l'ouverture du budget, y compris celle des mandats clos. Les gains d'un mandat ne compensent jamais les
   pertes d'un autre. Le plafond atteint impose le verrou `exhausted_at`, qui bloque toute entrée sur tous les comptes
   réels. Une baisse du plafond s'applique immédiatement, toute autre modification après le délai de 24 heures
   (`global_loss_budget_change_is_tightening`). Aucune version ne remet la consommation à zéro.
3. **Vue consolidée** (`portfolio` : `CostEntry`, `TradingExperimentResult`, `PortfolioReport`, brouillon v0, figé
   avec les rapports consolidés). Les coûts se répartissent en deux catégories :
   - **directs** (`EXPERIMENT`) : ils appartiennent à une seule expérience, par exemple les appels d'IA de C ;
   - **partagés** (`SHARED`) : VPS, sauvegardes, données communes, comptés une seule fois au niveau du projet.

   Total des coûts = coûts directs + coûts partagés, chaque écriture une seule fois (identifiant unique, période
   incluse dans celle du rapport). La comparaison entre approches se fait sur le résultat de trading diminué des coûts
   directs. Le résultat net du projet retranche tous les coûts. Les coûts de transaction restent dans le résultat de
   trading. Un rapport ne mélange jamais les provenances : la démo n'est jamais additionnée au réel.
4. **Mode réel.** Seuls ces contrats et ces refus existent (ADR 0006 et 0026) : aucun budget global effectif, aucune
   configuration réelle, aucun mandat réel n'est créé.

## Conséquences

- Le registre et les verrous restent par couple mandat et compte : la perte de B n'affecte ni A ni C.
- Le Risk Engine du jalon 1.1 vérifie `real_loss_budget_refusals` à l'acceptation de tout mandat réel et le verrou
  global avant toute entrée réelle. Ces vérifications sont sans effet tant que le réel reste verrouillé.
- La consommation globale est volontairement prudente. Un propriétaire qui veut un mandat réel supplémentaire doit
  baisser un autre budget ou relever le plafond global, après le délai de 24 heures.
- Trois schémas v1 (`GlobalLossBudget`, `GlobalLossBudgetState`, `MandateLossConsumption`) et trois schémas v0
  (`CostEntry`, `TradingExperimentResult`, `PortfolioReport`) sont ajoutés.

## Alternatives écartées

- **Budget global en somme nette des résultats des mandats** : les gains d'un mandat masqueraient les pertes d'un
  autre.
- **Budget global listant les mandats couverts** : un mandat créé plus tard pourrait échapper à la limite.
- **Répartition des coûts partagés entre expériences** : une clé de répartition arbitraire fausserait la comparaison
  et risquerait un double comptage. Les coûts partagés sont montrés une seule fois, à part.
- **Un seul compte de démo pour A, B et C** : les pertes et les marges se mêleraient, et les expériences ne seraient
  plus comparables.
