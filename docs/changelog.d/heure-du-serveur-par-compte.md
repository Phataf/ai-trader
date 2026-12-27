## [Non publié] — 2026-12-23, heure du serveur

- L'heure d'un compte déclaré à l'heure du serveur ne se convertit en UTC que dans une période confirmée par deux
  mesures concordantes. Hors de cette période, ou si elle reste ambiguë, elle est refusée, jamais devinée.
- La convention horaire d'un compte se déclare ; elle n'a plus de valeur par défaut. Un compte à l'heure du serveur,
  sans mesure, ne rend ni heure, ni prix, ni état, ni historique. Aucun compte XM n'a encore de convertisseur branché.
- La convention UTC est réservée à la simulation : toute autre source est refusée sous cette
  convention, même après une mesure nulle.
- Service simulé : il vérifie au démarrage que sa source est bien simulée, avant toute conversion.
- La collecte lit les parties dont l'heure est sûre et nomme les autres dans son compte rendu (`time_refused`). Une
  heure refusée sur un flux n'arrête plus les autres.
- Documentation : une commande d'essai sur terminal nomme toujours le fichier que le propriétaire a accordé.
- Aucun contrat figé, aucune migration, aucune limite ne change.
