## [Non publié] — 2026-12-24, une position reconnue à ses deux numéros

- Contrôle et passerelle : une position se reconnaît à son ticket et à son identifiant. Si le courtier change le ticket,
  une fermeture déjà partie n'est jamais suivie d'une seconde. Deux positions possibles pour une même sortie : rien
  n'est signé, avec une alerte critique.
- Passerelle : l'issue d'une entrée et son numéro d'ordre s'écrivent ensemble. Une exécution annoncée sans numéro reste
  sans issue connue. Une écriture en échec ne retient que les entrées, jamais les sorties.
- Service simulé : une fermeture due depuis 60 secondes se signale au journal, avec sa cause, puis toutes les 5 minutes.
- Levée d'un déplacement de stop sans issue (ADR 0048, amendement 1) : code et base prêts ; aucun service ne s'en sert.
- Base : la migration `0022` crée `tia.stop_move_releases`, `tia.position_tickets` et `tia.release_stop_move`, et change
  une condition de `tia.move_command`. Chaque table a sa propre garde de provenance. Elle ne s'applique qu'aux bases
  jetables de la CI. Le service exige une base à la révision du code, donc `0022` à partir de cette version.
