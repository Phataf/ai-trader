## [Non publié] — 2026-12-27, une fermeture signée illisible en base ne bloque plus les autres

- Une seule fermeture signée dont le texte était abîmé en base faisait échouer la signature de **toutes** les fermetures
  du compte. Elle est maintenant mise à part : les positions dont l'indépendance est prouvée se ferment.
- La position qu'elle visait, et toute position dont on ne peut pas prouver qu'elle est une autre, attend tant que son
  issue n'est pas connue. Jamais une seconde fermeture dans le doute.
- Une alerte critique le dit, puis se redit au journal toutes les cinq minutes. Le programme n'ouvre plus de position
  tant qu'une ligne reste abîmée.
- Son issue inconnue est un doute qui dure, et non plus une panne : les autres sorties restent examinées.
