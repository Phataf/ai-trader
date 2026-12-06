# ADR 0021 — Gestion des bénéfices et capital de dimensionnement plafonné

Statut : acceptée, 2026-12-06.

## Contexte

Le propriétaire veut qu'à l'atteinte d'un objectif l'agent analyse la situation et propose de poursuivre, réduire
l'exposition, sécuriser une partie des bénéfices, conserver les gains, proposer un retrait ou suspendre les nouvelles
opérations ; et qu'une forte progression du capital n'entraîne pas une hausse incontrôlée des tailles.

Sur l'historique externe, à 10 % de risque sur 3 mois, arrêter les entrées après +100 % porte la probabilité de finir
au-dessus de +100 % de 17 à 43 %, et plafonner les tailles à 30 % ; laisser les tailles grandir avec le capital donne
la pire distribution de fin de période (`research/sim_v3`).

## Décision

- Le Risk Engine applique le risque par trade au capital de dimensionnement (`SizingRules`) : par défaut
  `CAPPED_CAPITAL`, soit le capital de trading plafonné à la référence fois un multiple signé (1 par défaut). Relever le
  multiple exige un nouveau mandat signé, avec le délai de 24 heures des hausses de risque.
- À chaque seuil de `ProfitTargets` atteint, le système applique l'action prévue au mandat (`CONTINUE` par défaut,
  `REDUCE_EXPOSURE`, `SECURE_PART`, `KEEP_GAINS` ou `PAUSE_NEW_ENTRIES`), journalise un `TargetEvent` et notifie le
  propriétaire avec toutes les options. `PROPOSE_WITHDRAWAL` n'est jamais une action automatique : le contrat la refuse ;
  le propriétaire retire lui-même, hors du système.
- Au lot 1, l'action et la notification sont déterministes ; au lot 3, l'agent ajoute son analyse et sa
  recommandation au `TargetEvent`, sans pouvoir modifier le mandat.
- La réserve (sécurisation, gains conservés) fait partie de la valeur du compte mais n'entre pas dans le
  dimensionnement (`MandateLedgerState.reserve`, `sizing_capital`).

## Conséquences

Les gains s'accumulent sans faire grossir les positions au-delà de ce que le propriétaire a signé. Les politiques se
comparent en ombre au lot 5 sur les trades réels de la démo.

## Alternatives écartées

Dimensionnement sur le capital courant sans plafond (tailles incontrôlées après une série gagnante) ; retrait
automatique à l'objectif (mouvement de fonds interdit) ; arrêt obligatoire à l'objectif (prive l'agent d'une
opportunité que le propriétaire peut vouloir laisser courir).
