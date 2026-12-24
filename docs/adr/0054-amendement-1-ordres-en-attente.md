# ADR 0054, amendement 1 — Annulation des ordres d'ouverture en attente à l'arrêt demandé

Statut : **Approuvé le 2026-12-22**, version 1, pour la simulation seulement.
L'ADR 0054 reste en vigueur ; cet amendement ajoute deux précisions à sa décision C et réécrit une de ses limites.

## Contexte

La décision C, point 10, dit déjà qu'à l'arrêt demandé, « un ordre d'ouverture en attente chez le courtier est annulé
par une commande signée ». Elle ne dit ni sous quel motif, ni ce que devient le reste d'un ordre exécuté en partie.
L'annulation n'est pas encore codée.

## Texte ajouté à la décision C

**11 bis. Le motif de ces annulations.** Une annulation décidée à l'arrêt demandé porte le code existant
`PENDING_EXPIRY` : c'est un usage étendu, le contrat figé ne change pas, et le journal comme le compte rendu de fin
disent « annulé à l'arrêt demandé », jamais « expiré ».

**11 ter. Le reste d'un ordre exécuté en partie.** À l'arrêt demandé, et là seulement, le reste encore en attente d'un
ordre du programme est annulé par une commande décidée et signée, et la partie exécutée suit le chemin ordinaire des
fermetures. L'ADR 0045 ne change pas : hors d'un arrêt demandé, aucun reste n'est annulé d'office. Un reste illisible ou
incertain n'est jamais annulé à l'aveugle ; s'il l'est encore à la fin du délai, la fin est « non constatée ».

## Limite réécrite

Ce texte remplace, à la fusion du code, la limite « L'arrêt n'annule pas encore un ordre d'ouverture en attente » :

- **La décision d'annuler un ordre en attente vit en mémoire.** Cela suffit en simulation, où un compte dont la session
  a commencé ne redémarre jamais. Cela ne suffit pas pour XM : un service XM devra d'abord l'écrire en base. Le service
  simulé refuse toujours toute intention qui n'est pas au marché.

## Preuves exigées avant la fusion

Un essai par ligne, écrit et constaté en échec avant le code :

- le journal et le compte rendu de fin disent « annulé à l'arrêt demandé », et « expiré » n'y figure pas ;
- à l'arrêt demandé, le reste est annulé et la partie exécutée est fermée ;
- sans arrêt demandé, le reste n'est pas annulé ;
- un reste illisible ou incertain ne donne aucune annulation, et la fin est « non constatée ».

## Ce qui ne change pas

Aucun contrat figé, aucun schéma, aucune migration, aucun plafond et aucune règle d'un compte XM. L'arrêt d'urgence
garde ses propres règles (ADR 0052). Ce texte n'autorise le lancement d'aucune session.
