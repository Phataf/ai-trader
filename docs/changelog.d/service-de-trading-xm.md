## [Non publié] — 2026-12-24, service de trading XM

- ADR 0058 acceptée : le service de trading XM se développe avec le faux courtier seul. Le brancher sur XM, même pour
  lire, demandera un amendement.
- ADR 0058, cinq précisions : une sortie part aussi sans prix du symbole, au dernier prix de la position ; une position
  du programme restée sans stop se ferme 60 secondes après, même si la réponse de son entrée manque ; une sortie que la
  panne du programme bloque prévient le gardien ; durée d'une coupure de la base, et coupure juste après le lancement.
- Contrôle : un vingt et unième contrat d'import interdit à tout paquet hors du connecteur d'atteindre l'envoi réel. Le
  service en développement refuse de démarrer sans le faux courtier et une base d'essai. Il n'a aucune commande.
