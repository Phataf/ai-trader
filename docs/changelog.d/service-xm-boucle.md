## [Non publié] — 2026-12-24, boucle d'un compte XM, sur le courtier factice

- Service de contrôle : la boucle d'un compte XM (ADR 0058), reliée à rien pour l'instant. Une base ou un terminal
  perdu interrompt le passage, puis une reprise complète précède toute entrée. Une sortie due s'essaie à chaque passage,
  même si une étape des entrées échoue.
- Trois règles de sortie : une position du programme sans stop se ferme par son numéro, après deux lectures ; sous un
  arrêt d'urgence « tout fermer », chaque position se ferme par son numéro, une fois l'arrêt copié en base ; une longue
  coupure de la base pose cet arrêt pour ce compte seul, seulement si le gardien est qualifié.
- Passerelle : une entrée écrit, avec son départ, les numéros des positions déjà ouvertes. Une position plus ancienne ne
  peut plus passer pour la sienne. Une liste non prouvée retient l'entrée, jamais une sortie.
- Aucun contrat ne change. Aucun chemin d'envoi vers XM : le courtier factice seulement.
