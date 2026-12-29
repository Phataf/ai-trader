## [Non publié] — 2026-12-27, statut d'une stratégie : attente bornée pour l'appelant

- `traderia.storage.db.bounded_status` lit le statut d'une stratégie sur un fil à part. Sans réponse à temps, le statut
  est illisible : l'entrée est refusée, et les sorties n'attendent pas une base figée. Une borne vaut pour chaque
  lecture, une autre pour tout un passage. Branché nulle part.
