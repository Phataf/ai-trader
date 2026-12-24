"""Contrôle d'activité 1.0.0 de la règle H1 2.0.0 (§ 4) : paramètres figés sur des jeux FICTIFS, avant tout contrôle du
jeu réel, et jamais retouchés après sa lecture.

- Fenêtres à l'heure du serveur, fin exclue : européenne 07:00-13:00, américaine 14:00-18:00 (texte de la règle).
- Avance minimale d'un décalage sur le suivant : 0,05 de corrélation. Sans elle, une pente régulière « gagne » sur un
  écart d'arrondi ; avec elle, aucun jeu fictif sans forme (bruit, plat, pente) ne conclut.
- Une fenêtre conclut si le même décalage gagne dans au moins quatre semaines d'écart retenues sur cinq.

Jeux fictifs (bosses de Londres, New York et Tokyo, bruit à graine fixe, 2023-2026) : les deux bases sont retrouvées
dans 8 graines sur 8. Avec une clôture de Londres dominante sur un serveur d'Europe de l'Est, la fenêtre américaine ne
retrouve plus -1 h : le contrôle refuse alors, sans jamais annoncer l'autre base. Une fenêtre 14:00-17:00 y résistait
mieux ; la changer est une décision du propriétaire.
"""

from __future__ import annotations

from datetime import time
from typing import Final

ACTIVITY_VERSION: Final = "1.0.0"
EUROPEAN_WINDOW: Final = (time(7), time(13))
AMERICAN_WINDOW: Final = (time(14), time(18))
SHIFTS_HOURS: Final = (-1, 0, 1)
MIN_LEAD: Final = 0.05
AGREEING_OUT_OF_FIVE: Final = 4
