# ADR 0051, amendement 2 : le gardien se tait hors du mode de couverture

Statut : Proposé le 2026-12-29.

## Contexte

Le gardien et le connecteur désignent une position par son ticket. Cela suppose un compte en couverture (« Hedge »).
Le connecteur refuse la session entière dans un autre mode, fermetures comprises. Le gardien, lui, ne regardait pas ce
mode : il aurait envoyé des fermetures là où elles peuvent ouvrir une position inverse.

## Décision

> Sur un compte qui n'est pas en mode Hedge, le gardien n'envoie rien et se tait ; seul le stop chez le courtier
> protège.

- **Tant que le mode Hedge n'est pas lu, le gardien ne protège rien.** Un mode illisible a le même effet qu'un autre
  mode, mais il s'annonce par un autre mot : « illisible », et non « pas Hedge ».
- Le mode se lit à chaque passage, puis juste avant chaque demande. Il ne compte qu'entre deux lectures du même numéro
  de compte, car une lecture échouée peut rendre la valeur « compensation » sans erreur.
- « Se tait » : il n'écrit plus son état. Le connecteur refuse alors toute entrée au bout de 10 secondes. Aucun champ
  n'est ajouté : les cinq autorisations de `can_close` restent cinq.
- Il l'annonce au terminal, par une fenêtre et au journal, dès le premier passage ; le journal le redit chaque minute.
- Rien n'est définitif : dès que le mode Hedge est relu, le gardien reprend, et une fermeture due part.

## Conséquences

- **C'est une exception à la règle du propriétaire selon laquelle le programme ne retarde aucune sortie protectrice tant
  que la base répond** : hors du mode Hedge, une fermeture due ne part pas, aussi longtemps que cela dure.
- Hors du mode Hedge, **ni le service ni le gardien ne ferment rien**. Une position sans stop n'est alors protégée par
  rien : le propriétaire la ferme lui-même.
- Le gardien se charge quand même sur un tel compte. Personne ne le voit si le propriétaire n'est pas devant le
  terminal, sauf par le refus des entrées.

## Alternative écartée

- **Refuser le chargement, ou un retrait définitif après deux lectures**, comme dans le connecteur : un gardien refusé
  ou retiré sur une lecture fausse ne reviendrait pas seul, et rien ne fermerait plus.

Le reste de l'ADR 0051 est inchangé.
