# Boucle du service de contrôle simulé

Pour la **simulation** seulement : base de type `SIMULATION` et courtier factice. Code :
`traderia.control_service.loop`. Aucun point d'entrée ne la lance encore.

## Un passage

1. Cotations.
2. Reconstruction de la passerelle, si elle est fermée.
3. Balayage des commandes échues, à sa période.
4. Lecture des positions.
5. Sorties dues, puis celles que le mandat vient d'exiger.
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

## Fermetures exigées par le mandat

Code : `traderia.control_service.mandate_exits`. Aucune règle nouvelle : le mandat et `control/risk/rules.py` décident.

| Règle du mandat | À fermer |
| --- | --- |
| `weekend_positions_allowed: false` | toutes les positions, dès vendredi 18:00 UTC et tout le week-end |
| la même, heure limite ou décalage du serveur inconnu | toutes, dès vendredi 00:00 UTC |
| `max_holding_days: N` | la position, N jours calendaires après son ouverture |
| `max_holding_days: 0` | la position, dès son ouverture : lecture littérale |
| `max_holding_days` absent | rien : la règle de la stratégie n'est appliquée par personne |

| Événement | Sens | Que faire |
| --- | --- | --- |
| `mandate_exits.decided` | des sorties viennent d'être inscrites, avec leur motif | rien |
| `mandate_exits.no_mandate` | aucun mandat, plusieurs, ou registre illisible : rien n'est décidé | lire `signed_mandate.unread` ou `register_mandate_ambiguous` ; sinon, faire signer un mandat |
| `mandate_exits.foreign_position` | une position d'un autre programme : jamais fermée par ce service | dire au propriétaire laquelle, par son ticket |

- Le mandat lu est le dernier signé, **même expiré**. C'est admis pour la simulation seulement : la décision du
  propriétaire sur un mandat expiré ne couvre que la comptabilité. Pour XM, la question reste ouverte.
- L'heure de 18:00 UTC est une hypothèse (`H-XM-SESSION-FRI-CUTOFF`).
- Une position sans stop, un budget de perte épuisé ou un ordre en attente échu ne sont pas traités ici.

## Limites

- **Sans prix à jour, une fermeture due ne part pas.** Le courtier factice l'exécuterait au dernier prix connu, donc à
  un prix inventé. Chez un vrai courtier, le serveur a son propre prix et une sortie part toujours : la boucle refuse
  donc toute base d'un autre type que `SIMULATION`.
- L'âge du prix se relit avant chaque fermeture et chaque intention. Un passage plus long que `quote_max_age_seconds`
  retient donc les suivantes jusqu'au passage d'après, et se dit dégradé.
- **Sans prix entre vendredi 18:00 et la fermeture du marché, la position passe le week-end**, avec son seul stop.
  L'alerte la nomme à chaque passage, et elle part au premier prix. Un service arrêté vendredi soir ne ferme rien.
- **À l'arrêt sur un défaut, les sorties dues ne partent pas.** L'alerte les nomme par ticket. Seuls les stops déjà
  posés chez le courtier protègent encore les positions.
- Une vérification d'intégrité lente retarde jusqu'au passage suivant une sortie décidée pendant qu'elle tourne. Sa
  durée est au compte rendu du passage.
- Un service arrêté n'écrit plus de battement : l'écran le montre dégradé après 30 s, puis arrêté après 60 s.
