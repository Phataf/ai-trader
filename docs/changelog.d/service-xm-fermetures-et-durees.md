## [Non publié] — 2026-12-27, service XM : fermetures, durées et réglages du risque

- **Une base qui répond, mais empêche toute fermeture, compte comme une base coupée** dans la règle des 15 minutes
  (ADR 0058, § 8). Sans gardien qualifié, une alerte demande au propriétaire de fermer lui-même. Avec lui, l'arrêt
  « tout fermer » est posé. Un terminal perdu, base saine, ne compte pas.
- Les entrées, les fermetures du mandat et la durée d'une coupure emploient un seul jeu de réglages du risque. Des
  réglages différents empêchent d'assembler le service XM. Le service simulé suit la même règle.
- Signer une fermeture relit les fermetures passées en une seule requête, et non plus une par une.
- La base ferme une transaction restée ouverte sans rien demander : après 5 secondes pour l'envoi, 60 pour le contrôle.
  Un programme figé ne garde donc plus ses verrous sans fin. La durée d'une signature après 0, 60 et 600 fermetures
  reste à mesurer sur PostgreSQL.
- Un programme figé pendant qu'il prépare une ligne d'audit, ou qu'il copie l'arrêt d'urgence, ne retient plus les
  fermetures d'un autre.
- Service simulé : une liste d'ordres en attente illisible ne retient plus une fermeture (ADR 0058, § 5, point 9). Une
  entrée l'exige toujours entière.
- Aucun contrat, schéma ni migration ne change. Le courtier factice seulement.
