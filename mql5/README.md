# Gardien MQL5 (lot 1, jalon 1.8)

Un Expert Advisor `Experts/TraderIA/Guardian.mq5` attaché à un graphique de chaque terminal. Il protège le compte même
si les services Python sont arrêtés (ADR 0011). Il peut fermer ou réduire, **jamais ouvrir**.

## Comportement

| Fonction | Détail |
| --- | --- |
| Battement de cœur | Lit `traderia_<login>_heartbeat.json` (dossier commun) chaque seconde ; au-delà de 60 s, événement `HEARTBEAT_STALE` ; action selon le paramètre `OnStaleHeartbeat` (`REPORT` par défaut, `CLOSE_ALL` possible) |
| Verrou | Si `traderia_<login>_lock.json` existe avec `CLOSE_ALL_AND_LOCK` : ferme toutes les positions, supprime les ordres en attente, puis referme toute nouvelle position tant que le verrou existe |
| Positions sans stop | Compte et signale ; la fermeture relève du connecteur, sauf verrou |
| Marge | Sous le seuil `MarginLevelLockPct`, écrit un verrou `CLOSE_ALL_AND_LOCK` d'origine `GUARDIAN` |
| État | Écrit `traderia_<login>_guardian.json` chaque seconde (contrat `GuardianStatus`) |
| Calendrier | Exporte chaque jour et à chaque changement `traderia_calendar_<AAAAMMJJ>.json` (fonctions `CalendarValueHistory` et associées) |

## Règles de fabrication

- Source en UTF-8, fins de ligne CRLF ; versionnée dans le dépôt ; le `.ex5` compilé n'est pas versionné.
- Écritures de fichiers atomiques : fichier temporaire, puis renommage.
- Aucun secret, aucune requête réseau depuis l'EA.
- Paramètres d'entrée documentés en tête de fichier ; version `ea_version` écrite dans l'état.

## Tests

- Testeur de stratégies : compilation, absence d'erreurs, comportement du verrou sur données historiques.
- Procédure manuelle en démo (AC1-25) : battement de cœur interrompu, verrou posé, position ouverte pendant le verrou,
  export du calendrier ; résultats consignés dans le rapport de porte 1.
