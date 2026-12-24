# File de fusion des PR

La file met à jour et fusionne, dans l'ordre, les PR d'une liste que le propriétaire a approuvée. Programme :
`scripts/merge_queue`, lancé par `.github/workflows/merge-queue.yml`. Aucune IA n'y décide quoi que ce soit.

**État au 2026-12-24 : écrite et testée, jamais ouverte.** Elle ne peut rien fusionner tant que les réglages ci-dessous
n'existent pas. Fusionner n'autorise ni une séance, ni la montée d'une base, ni un ordre XM.

## Ce qu'elle fait à chaque passe

Une passe part à la fin de chaque CI, et environ toutes les 10 minutes en secours.

1. Elle s'arrête si une protection de `main` manque par rapport à `ops/github/ruleset-main.json`, ou si le dernier
   résultat connu de `main` est rouge.
2. Elle juge chaque PR de la liste.
3. Elle agit sur la première PR possible : mise à jour de la branche, ou fusion si tout est vert. Après une fusion, elle
   passe tout de suite à la suivante. Une seule PR est en CI à la fois, puisque `main` exige une branche à jour.

| Constat | Suite |
| --- | --- |
| Brouillon, PR fermée, PR qui ne vise pas `main` depuis ce dépôt | Bloquée |
| Commit ajouté, conflit résolu ou branche réécrite depuis l'approbation | Bloquée, nouvel accord nécessaire |
| Conflit avec `main` | Bloquée ; jamais résolu par la file |
| Contrôle exigé rouge, annulé ou ignoré | Bloquée ; jamais relancé par la file |
| Contient une autre PR ouverte non déclarée, ou en brouillon | Bloquée |
| Touche une catégorie sensible que la liste ne nomme pas | Bloquée |
| Dépend d'une PR pas encore fusionnée | Attend ; les autres continuent |
| ADR, contrat, migration, règle de travail, contrôle | Mise à jour en dernier, puis fusion par le propriétaire |

Une mise à jour depuis `main` ne retire pas l'accord : la file refait elle-même cette fusion et exige un contenu
identique. L'empreinte jugée est aussi transmise à GitHub, qui refuse la fusion si la branche a bougé.

## La liste

```
LISTE-FUSIONS v1
valable 2030-01-07T06:00Z a 2030-01-08T06:00Z
gel 2030-01-07T20:00Z a 2030-01-07T21:00Z
221 tete=<40 caractères> inclut=219
211 tete=<40 caractères> sensible=control
216 tete=<40 caractères> sensible=mt5,config apres=211
```

- Exemple fictif. Heures en UTC. Durée de validité : 7 jours au plus. Une ligne douteuse fait refuser toute la liste.
- `inclut` : PR contenues dans celle-ci, fusionnées avec elle.
- `apres` : PR de la liste à fusionner avant.
- `sensible` : `control`, `mt5`, `vault`, `config`, `storage`, `ops`, `dependances`, `essais` (essai existant modifié
  ou supprimé).

La liste se prépare en lecture seule, sans recopier une empreinte à la main :

```bash
uv run python -m scripts.merge_queue propose 221 211 216 --start 2030-01-07T06:00Z --end 2030-01-08T06:00Z
```

## Réglages, par le propriétaire

Rien de tout cela ne touche aux protections de `main`.

1. **Ticket** : créer un ticket « Journal des fusions » dans le dépôt et noter son numéro.
2. **Application** : photo de profil → Settings → Developer settings → GitHub Apps → New GitHub App.
   - Webhook : décocher « Active ». Installation : « Only on this account ».
   - Droits du dépôt : Checks en lecture ; Contents, Issues et Pull requests en écriture. Rien d'autre, en particulier
     ni Workflows ni Administration.
   - Noter le « Client ID », puis « Generate a private key » : un fichier `.pem` est téléchargé.
   - Install App → « Only select repositories » → `ai-trader`.
3. **Environnement** : dans le dépôt, Settings → Environments → New environment, nom `fusions`.
   - « Deployment branches and tags » → « Selected branches and tags » → ajouter `main` seulement.
   - Secrets : `APP_PRIVATE_KEY` (contenu du fichier `.pem`) et `LISTE_FUSIONS` (la liste).
   - Variables : `APP_CLIENT_ID`, `JOURNAL` (numéro du ticket) et `GEL` avec la valeur `oui`.
   - Supprimer ensuite le fichier `.pem` téléchargé. Une clé perdue se remplace depuis l'application.
4. **Activation** : Settings → Secrets and variables → Actions → Variables → `FILE_DE_FUSION` avec la valeur `active`.

Avec `GEL=oui`, chaque passe est une lecture seule. Son résultat se lit dans l'onglet Actions, workflow « merge-queue ».
La file ne s'ouvre qu'avec `GEL=non`, écrit exactement ainsi.

La clé ne se colle jamais dans une conversation, une PR ou un ticket. La liste, elle, porte les horaires des séances :
elle est rangée comme un secret pour ne pas paraître dans les journaux publics d'Actions.

## Arrêter

- **Séance prévue** : une ligne `gel` dans la liste.
- **Tout de suite** : `GEL` à `oui`. Une passe déjà partie peut encore finir l'action en cours, en quelques minutes au
  plus. Onglet Actions → la passe → « Cancel workflow » l'interrompt.
- **Définitivement** : supprimer l'application, ou la variable `FILE_DE_FUSION`.

## Journal

Chaque fait est écrit une fois par liste : liste reçue, PR fusionnée, PR bloquée avec sa raison, PR à fusionner par le
propriétaire, arrêt de la file, liste terminée ou expirée. Un blocage mentionne le propriétaire. Le dépôt est public :
le journal ne donne ni horaire de séance ni détail au-delà des numéros de PR.

## Limites

- **Même identité.** Les sessions publient avec l'identité GitHub du propriétaire. Une session qui en aurait les droits
  pourrait fusionner sans la file, ou changer la liste. La file n'ajoute pas ce risque et ne le retire pas ; l'empreinte
  de la liste au journal rend un changement visible.
- **Une CI par PR.** La file supprime les attentes et les gestes, pas la durée de la CI.
- **Changement de `.github` dans `main`.** L'application n'a pas le droit de toucher aux workflows. GitHub peut donc
  refuser la première mise à jour d'une branche antérieure à ce changement : la file le signale, et le propriétaire
  clique une fois sur « Update branch ». À vérifier pendant l'essai.
- **À vérifier aussi pendant l'essai** : la mise à jour faite par l'application lance bien les cinq contrôles, et la fin
  de cette CI relance bien la file.
- La file lit le dépôt sans jeton : s'il devenait privé, chaque passe s'arrêterait en erreur, sans rien fusionner.
- GitHub suspend les réveils programmés d'un dépôt public après 60 jours sans activité.
