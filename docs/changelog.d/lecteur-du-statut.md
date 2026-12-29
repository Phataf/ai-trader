## [Non publié] — 2026-12-26, lecteur du statut d'une stratégie

- Stockage : `PgStrategyStatuses` lit, sous le rôle du service de contrôle, le statut d'une version, le blocage de ses
  entrées quand une preuve d'admission est tombée, et son horizon enregistré. Chaque signature est revérifiée hors de la
  base, chaque requête est bornée, et une lecture impossible n'est jamais lue comme « aucun blocage ». Aucun service ne
  l'emploie encore. Aucun contrat ni migration.
