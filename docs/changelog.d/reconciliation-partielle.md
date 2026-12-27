## [Non publié] — 2026-12-24, réconciliation d'un ordre exécuté en partie

- Passerelle : après une réponse perdue, une commande n'est plus réglée tant que le volume que l'ordre dit exécuté n'est
  pas celui des transactions lues. Avant, un ordre annulé après une exécution partielle, dont la transaction tardait,
  passait pour « rien exécuté ». La commande reste `UNKNOWN` : les entrées attendent, les sorties partent. Aucun contrat
  ni migration.
