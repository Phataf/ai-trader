## [Non publié] — 2026-12-23, journal des appels aux modèles : un échec d'écriture ne passe plus

- Passerelle de modèles : PostgreSQL sait désormais écrire le journal des appels et des coûts (aucune migration). Aucun
  service ne l'utilise encore, et aucun appel à un fournisseur n'est fait.
- Si une écriture échoue (journal, coût, ou régularisation au grand livre), la passerelle se ferme : la réponse est un
  statut, jamais une exception, et n'est pas rendue au demandeur ; le montant réservé ou inscrit reste compté ; plus
  aucun appel ne part avant un redémarrage. Un appel déjà parti ne se rappelle pas. Ce verrou est en mémoire : il ne
  survit pas au redémarrage. Un échec de réservation n'est pas encore couvert.
