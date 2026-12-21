# Boucle du service de contrôle simulé

Pour la **simulation** seulement : base de type `SIMULATION` et courtier factice. Code :
`traderia.control_service.loop`. Aucun point d'entrée ne la lance encore.

## Un passage

1. Cotations.
2. Reconstruction de la passerelle, si elle est fermée.
3. Balayage des commandes échues, à sa période.
4. Lecture des positions.
5. Sorties dues.
6. Issues inconnues, puis réouverture aux entrées.
7. Vérification d'intégrité, à sa période.
8. Registre du compte.
9. Intentions.
10. Photographie du compte, pour l'écran.
11. Battement.

Les sorties passent toujours avant ce qui ne sert qu'aux entrées. Les réglages sont dans
`config/ops/simulation-loop.yaml` et la période de l'intégrité dans `config/ops/simulation-control.yaml`.

## Ce que disent les journaux

| Événement | Sens | Que faire |
| --- | --- | --- |
| `loop.step_failed` | une étape a échoué ; le passage a continué et se dit dégradé | lire l'événement précédent, qui dit pourquoi |
| `loop.exits_held` | des sorties dues n'ont pas pu partir ; elles restent dues et seront retentées | voir `why` |
| `loop.account_stopped` | défaut : le compte est arrêté, sans battement | arrêter le service, garder le journal, prévenir la coordination |

`why` vaut `GATEWAY_CLOSED` (journal des commandes à reconstruire), `NO_CURRENT_PRICE` (marché fermé, source en échec ou
prix trop vieux) ou `POSITIONS_UNREAD`. `longest_wait_seconds` compte depuis l'instant où la sortie est devenue due.

## Limites

- **Sans prix à jour, une fermeture due ne part pas.** Le courtier factice l'exécuterait au dernier prix connu, donc à
  un prix inventé. Chez un vrai courtier, le serveur a son propre prix et une sortie part toujours : la boucle refuse
  donc toute base d'un autre type que `SIMULATION`.
- L'âge du prix se relit avant chaque fermeture et chaque intention. Un passage plus long que `quote_max_age_seconds`
  retient donc les suivantes jusqu'au passage d'après, et se dit dégradé.
- **À l'arrêt sur un défaut, les sorties dues ne partent pas.** L'alerte les nomme par ticket. Seuls les stops déjà
  posés chez le courtier protègent encore les positions.
- Une vérification d'intégrité lente retarde jusqu'au passage suivant une sortie décidée pendant qu'elle tourne. Sa
  durée est au compte rendu du passage.
- Un service arrêté n'écrit plus de battement : l'écran le montre dégradé après 30 s, puis arrêté après 60 s.
