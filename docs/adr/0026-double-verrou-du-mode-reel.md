# ADR 0026 — Double verrou du mode réel

Statut : proposée, 2026-12-06. Principe validé par le propriétaire le 2026-12-06 ; acceptation au point d'arrêt du jalon 1.0
(gel des contrats).

Numérotation reconstituée : le texte d'origine d'une ADR 0026 évoquée dans l'audit en ligne n'a jamais été transmis ;
cette ADR ne prétend pas le reproduire (voir `docs/reports/2026-12-06-audit-claude-code-online.md`, C.3).

Complète l'ADR 0006 sans la remplacer.

## Contexte

L'ADR 0006 rend le réel inaccessible par défaut : configuration distincte, document de déverrouillage signé, porte
statistique (ADR 0009). Le propriétaire demande une protection supplémentaire qui ne remplace aucune des précédentes,
et qu'aucune opération réelle ne puisse s'exécuter pendant le développement et les tests du lot 1.

## Décision

- Constante de code `REAL_TRADING_AVAILABLE: Final = False` (`traderia.core.safety`). Tant qu'elle est fausse :
  `TradeIntent`, `OrderCommand` et `ManagementCommand` en mode `REAL` sont refusés à la validation ;
  `AccountSnapshot.blocking_reasons` contient `REAL_TRADING_LOCKED` pour tout compte réel ;
  `ensure_real_trading_unlocked()` lève `RealTradingLockedError`.
- La passer à vrai exige un changement de code revu, une ADR et une version ; aucune configuration, variable
  d'environnement, option de ligne de commande ni document signé ne la modifie.
- Le verrou de code s'ajoute aux protections existantes : même vrai, le réel exige toujours la configuration réelle
  séparée, le `RealUnlockDocument` signé (fenêtre de 30 jours au plus, reconnaissance explicite), le certificat de la
  porte statistique pour tout mandat offensif et un budget total de perte.
- Le dépôt ne contient ni configuration réelle, ni document de déverrouillage, ni script d'activation ; un test le
  vérifie (`tests/contract/test_documents.py`).

## Conséquences

Aucune opération réelle n'est possible au lot 1, quelle que soit la configuration. Les contrats du réel (déverrouillage,
contrôles du mandat réel) restent testés par leurs refus.

## Alternatives écartées

Drapeau de configuration (modifiable sans revue de code) ; retrait complet du code réel (empêcherait de tester les
refus et de figer les contrats).
