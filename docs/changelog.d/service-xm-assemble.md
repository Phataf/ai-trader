## [Non publié] — 2026-12-27, service XM assemblé, sur le courtier factice

- La boucle d'un compte XM (ADR 0058) est maintenant reliée : le service la réunit aux fermetures, aux issues inconnues,
  aux alertes et au signe de vie. Au courtier factice seulement.
- Un programme de démarrage monte le service en huit étapes ; un refus rend tout ce qui était pris. Aucune commande ne
  le lance, et il refuse de partir sans le courtier factice et une base d'essai.
- Un compte déclaré à l'heure UTC est refusé au démarrage : ses heures seraient fausses de plusieurs heures, sans
  erreur.
- Une fermeture ne se signe pas sous un bail trop ancien. Quand un passage dure, la preuve du bail se redemande d'abord.
  Si la base ne la donne pas, rien n'est signé et la fermeture reste due.
- ADR 0058, § 8 : le texte distingue le type de l'ordre, choisi par le programme, et le mode d'exécution du symbole,
  fixé par le courtier. La règle du pire prix ne change pas.
- Aucun contrat figé ni migration ne change. Aucun chemin d'envoi vers XM.
