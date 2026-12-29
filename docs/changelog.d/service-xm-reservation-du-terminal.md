## [Non publié] — 2026-12-27, le service XM réserve son terminal (ADR 0058, § 7 ; ADR 0055, § B3)

- `traderia.mt5.terminal_hold` : les deux verrous que le démarrage du service attend. Le verrou des lectures, et une
  réservation du terminal par son dossier, vue de toutes les sessions Windows du poste. Le terminal doit être ouvert et
  seul. Un refus ne garde rien, et rien n'est encore demandé au terminal.
- Le verrou des lectures (`traderia.mt5.read_lock`) refuse toujours une seconde prise du même nom, et accepte deux noms
  différents dans un même programme.
- L'écran de refus dit de chercher un service figé dès l'étape `READ_LOCK`. La page du service donne le geste.
- Limite : rien n'est encore branché. Le programme de lancement donnera ces verrous au démarrage.
