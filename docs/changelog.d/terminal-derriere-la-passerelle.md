## [Non publié] — 2026-12-27, service XM : une panne du terminal n'accuse plus la base

- La passerelle d'un compte relit les positions pour se rouvrir. Si le terminal manquait cette lecture à chaque passage,
  alors que la base allait bien, le temps comptait comme une base coupée. Au bout de 15 minutes, l'arrêt « tout fermer »
  pouvait être posé à tort. La règle distingue maintenant les deux pannes. Une base qui refuse compte toujours.
