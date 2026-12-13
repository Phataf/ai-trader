# Procédure ciblée : secret et connexion de `tia_ui` seul

**Statut : préparée le 2026-12-13, à ne pas lancer.** Les commandes `role-secret`, `role-open` et `role-close` sont
écrites par la coordination sur la branche `coord/db-login-cible`, pas encore fusionnée. Chaque étape sur
`traderia_dev` demande l'accord du propriétaire. Référence des commandes : `docs/runbook/postgresql.md`.

## Deux interdits

- **Jamais `traderia db secrets-init`** : il crée un secret pour tous les rôles, `tia_models` compris. La branche de la
  coordination le supprime.
- **Jamais `traderia db migrate` depuis un ancien code.** Avant `coord/db-login-cible`, cette commande ouvre la connexion
  de **chaque** rôle dont le secret existe. La migration des droits ne s'applique donc que depuis un `main` qui contient
  cette branche, jamais depuis un worktree en retard.

## Ordre

| N° | Étape | Qui |
| --- | --- | --- |
| 1 | `main` contient `coord/db-login-cible` **et** la réduction des droits | fusions par le propriétaire |
| 2 | Relevé par nom seulement : secrets présents, rôles ouverts, sessions de `tia_ui` | coordination |
| 3 | Sauvegarde, puis `traderia db migrate` depuis ce `main` : aucun rôle n'est ouvert | coordination |
| 4 | Contrôle des droits effectifs de `tia_ui` : les dix objets, rien d'autre | coordination |
| 5 | Remplacement du secret, dans la console du propriétaire | propriétaire |
| 6 | Ouverture de `tia_ui` seul | coordination, après accord |
| 7 | Nouveau relevé : seul `tia_ui` a pu changer, `tia_models` reste fermé | coordination |
| 8 | Autorisation de la recette (`recette-locale-reelle.md`) | propriétaire |

Étape 5. `db.tia-ui` existe déjà, mais son origine est inconnue : je recommande de le remplacer. La commande demande
confirmation, tire 32 octets au hasard et n'affiche jamais la valeur.

```powershell
uv run traderia db role-secret tia_ui --replace
```

Étape 6. Elle refuse un secret faible et tout rôle absent de la liste fermée `login_roles`.

```powershell
uv run traderia db role-open tia_ui
```

Retrait, à tout moment : la connexion est fermée et les sessions de `tia_ui` sont terminées.

```powershell
uv run traderia db role-close tia_ui
```

## À savoir

- `tia_ui` **est déjà ouvert** selon le relevé de la coordination. Entre les étapes 5 et 6, la base garde l'ancien
  secret. La coordination peut le fermer dès l'étape 2, car rien ne l'utilise encore.
- Un rôle vaut pour toute la grappe : `tia_ui` ouvert peut aussi se connecter aux bases restaurées
  (`etude-connect-bases-restaurees.md`). Je recommande de trancher ce point avant l'étape 6.
- **Condition à ajouter dans la PR des droits**, une fois `coord/db-login-cible` fusionnée : `role-open tia_ui` refuse si
  la base n'a pas encore la réduction des droits. Elle ne peut pas être écrite avant, faute du fichier.
