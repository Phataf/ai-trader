## [Non publié] — 2026-12-27, horaires de XM : « fermé à coup sûr »

- Les séances d'un symbole se déclarent dans `config/demo/market_sessions.yaml`, compte par compte, avec la date du
  relevé et sa date de fin. Sans ce fichier, rien ne change : aucun marché n'est tenu pour fermé.
- Un symbole n'est « fermé à coup sûr » que si le relevé est en cours, que le prix est immobile et relu, qu'un écart
  de l'heure du serveur a été mesuré et qu'aucune séance n'est possible. Sinon, les essais espacés continuent.
- Aucun envoi ni contrat ne change. Le service ne l'emploie pas encore : l'assemblage reste à faire.
- Mode d'emploi : `docs/runbook/horaires-xm.md`.
