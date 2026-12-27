### Textes corrigés : ce qui retient une fermeture

- Le runbook et l'en-tête de `exit_recovery.py` disaient que les sorties partent toujours. Trois cas n'étaient pas
  dits : une fermeture sans réponse retient la suivante sur sa position ; sans carnet relu, ou base coupée, aucune
  fermeture ne part de Python. Le stop serveur protège alors. Aucun comportement ne change.
