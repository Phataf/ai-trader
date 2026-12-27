## [Non publié] — 2026-12-27, vérification de la règle du second segment scellé

- Laboratoire : `sealed_opening_refusals` refuse un segment scellé à une stratégie dont une étape, écriture comprise,
  vient d'un modèle dont les connaissances atteignent le premier jour de ce segment (2026-07-01 ou 2027-01-01), et
  refuse les deux segments si le code ou les réglages ont changé depuis la note d'origine. Aucun chemin d'ouverture
  n'existe encore. Un essai garde les fichiers des deux stratégies candidates. Aucun contrat ni migration.
