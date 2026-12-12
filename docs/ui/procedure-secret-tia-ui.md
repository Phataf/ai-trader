# Procédure ciblée du secret `db.tia-ui` : proposition

**Statut : proposition du chantier 4 à la coordination (2026-12-12), non validée. Aucune commande n'est à lancer.**
Les commandes nouvelles décrites ici n'existent pas encore.

## Pourquoi `secrets-init` et `db migrate` ne conviennent pas

- `traderia db secrets-init` crée un secret pour **chaque** rôle qui n'en a pas, `tia_models` compris.
- `traderia db migrate` ouvre ensuite la connexion de **chaque** rôle dont le secret existe.

Enchaînées, elles activent tous les rôles, dont la passerelle de modèles, alors qu'un seul est voulu. Le propriétaire
a interdit `secrets-init` le 2026-12-12 jusqu'à la validation d'une procédure ciblée.

## Ce que la procédure doit garantir

1. Un seul rôle est touché, `tia_ui`. Tout autre nom est refusé par une liste fermée dans le code.
2. Le secret est tiré au hasard (32 octets) et n'est jamais affiché, saisi, journalisé ni passé en argument.
3. Un secret existant n'est remplacé que sur demande explicite et confirmée.
4. La connexion s'ouvre par un acte distinct, et seulement si la base porte déjà les droits réduits.
5. La connexion se referme en une commande.
6. Une migration n'ouvre plus aucun rôle d'elle-même.

## Commandes proposées

Le fichier `src/traderia/cli/db.py` n'appartient pas au chantier 4 : la coordination décide qui les écrit.

| Commande | Effet | Qui |
| --- | --- | --- |
| `traderia db role-secret tia_ui` | crée `db.tia-ui` s'il manque ; `--replace` le remplace après confirmation ; n'ouvre aucune connexion à la base | propriétaire |
| `traderia db role-open tia_ui` | `ALTER ROLE tia_ui LOGIN PASSWORD …` pour ce seul rôle ; refuse si la révision est antérieure à la réduction des droits ou si le secret est faible | coordination, après accord du propriétaire |
| `traderia db role-close tia_ui` | `ALTER ROLE tia_ui NOLOGIN` et fin de ses sessions | coordination ou propriétaire |
| `traderia db migrate` | n'ouvre plus aucune connexion (changement de comportement, à arbitrer) | coordination |

Tests attendus : après `role-open tia_ui`, aucun autre rôle n'a changé de `rolcanlogin` ; un autre nom est refusé ; la
valeur n'apparaît ni dans la sortie, ni dans un journal, ni dans une erreur.

## Déroulé une fois validé

1. La coordination relève l'état **par nom seulement** : secrets présents et `rolcanlogin` de chaque rôle.
2. La coordination applique la migration des droits réduits, par une voie qui n'ouvre aucun rôle.
3. Le propriétaire crée ou remplace `db.tia-ui`.
4. La coordination ouvre `tia_ui` seul, puis relève de nouveau l'état : une seule ligne a changé.
5. Le propriétaire autorise la recette (`recette-locale-reelle.md`).

## Questions à la coordination

- La `0009` a été appliquée à `traderia_dev` le 2026-12-08. Quels rôles ont été ouverts ce jour-là ? Si `tia_models` ou
  un autre rôle non déployé a un secret, sa connexion est peut-être déjà ouverte.
- `db.tia-ui` existe dans le coffre, mais son origine est inconnue. Je recommande de le remplacer à l'étape 3.
