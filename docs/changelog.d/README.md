# Fiches du journal des modifications

Une PR n'écrit plus dans `CHANGELOG.md` : deux PR qui ajoutent chacune une section au même endroit entrent en conflit,
et chaque fusion bloque alors la suivante.

- Une PR qui change quelque chose de visible ajoute **un nouveau fichier** ici : `<sujet>.md`, par exemple
  `import-des-couts.md`. Le nom vient du sujet, pas du numéro de la PR.
- Le contenu est exactement la section voulue : une ligne `## [Non publié] — AAAA-MM-JJ, titre`, puis les points.
- La coordination recopie les fiches dans `CHANGELOG.md`, la plus récente en haut, et les supprime, dans sa PR de
  continuité.

Une PR ouverte dont le `CHANGELOG.md` est en conflit déplace sa section dans une fiche et rend `CHANGELOG.md` identique
à `main`.
