## [Non publié] — 2026-12-27, service XM : annuler les ordres en attente

- Des pièces neuves annulent les ordres d'ouverture en attente : ceux du programme à un arrêt demandé, et tous ceux du
  compte sous l'arrêt « tout fermer ». Elles sont essayées sur le courtier factice seulement, et **pas encore reliées
  au service**.
- Une annulation sans réponse n'est jamais doublée. Un ordre disparu a pu s'exécuter : son sort se cherche dans
  l'historique du compte. Tant qu'il n'est pas prouvé, les entrées restent fermées et un arrêt demandé ne finit pas.
- Comme une fermeture, une annulation ne se signe pas sous un bail trop ancien. Sans preuve du bail, rien n'est lu ni
  signé, et l'ordre reste à annuler.
- ADR 0058, § 8, et ADR 0045, règle 2 : pendant une pause des entrées demandée par le propriétaire, le programme
  annulera ses propres ordres en attente. **Ce texte n'est pas encore codé.**
- Aucun contrat figé ni migration ne change.
