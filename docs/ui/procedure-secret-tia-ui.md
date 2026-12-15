# Procédure ciblée : secret et connexion de `tia_ui` seul

**Statut : préparée, à ne pas lancer.** Les commandes `role-secret`, `role-open` et `role-close` sont sur `main` depuis
la PR n° 53 (`2fd5edc`) ; `secrets-init` est supprimée. Chaque étape sur `traderia_dev` demande l'accord du
propriétaire. Référence des commandes : `docs/runbook/postgresql.md`.

## Un interdit

**Jamais `traderia db migrate` depuis un ancien code.** Avant la PR n° 53, cette commande ouvrait la connexion de
**chaque** rôle dont le secret existe. La migration des droits ne s'applique que depuis un `main` à jour, jamais depuis
un worktree en retard.

## Ordre

| N° | Étape | Qui |
| --- | --- | --- |
| 1 | `main` contient la réduction des droits | fusion par le propriétaire |
| 2 | Relevé par nom seulement : secrets présents, rôles ouverts, sessions de `tia_ui` | coordination |
| 3 | Sauvegarde, puis `traderia db migrate` depuis ce `main` : aucun rôle n'est ouvert | coordination, sur accord |
| 4 | Contrôle des droits effectifs de `tia_ui` : les dix objets, rien d'autre | coordination |
| 5 | Contrôle du secret : `vault check`. Le secret existant est **conservé** | propriétaire |
| 5 bis | Remplacement, seulement si le propriétaire l'accepte, avec sa raison | propriétaire |
| 6 | Alignement de `tia_ui` seul sur le coffre (`role-open`) | coordination, après feu vert |
| 7 | Nouveau relevé : seul `tia_ui` a pu changer, `tia_models` reste fermé | coordination |
| 8 | Autorisation de la recette (`recette-locale-reelle.md`) | propriétaire |

Étape 5. La commande dit seulement si le secret existe, et dans quel coffre (`keyring` attendu).

```powershell
uv run traderia vault check db.tia-ui
```

Étape 5 bis. Le propriétaire a demandé de conserver les entrées existantes du coffre. L'origine de `db.tia-ui` est
inconnue : un remplacement peut lui être proposé, jamais imposé. S'il l'accepte, la commande demande confirmation, tire
32 octets au hasard et n'affiche jamais la valeur.

```powershell
uv run traderia db role-secret tia_ui --replace
```

Étape 6. `tia_ui` **est déjà ouvert** selon le relevé de la coordination : ce n'est pas une première ouverture. La
commande remet dans la base le mot de passe du coffre ; elle est obligatoire après un remplacement. Elle refuse un
secret faible et tout rôle absent de la liste fermée `login_roles`.

```powershell
uv run traderia db role-open tia_ui
```

Retrait, à tout moment : la connexion est fermée et les sessions de `tia_ui` sont terminées.

```powershell
uv run traderia db role-close tia_ui
```

## À savoir

- Entre les étapes 5 bis et 6, la base garde l'ancien mot de passe. La coordination peut fermer `tia_ui` dès l'étape 2,
  car rien ne l'utilise encore.
- Un rôle vaut pour toute la grappe : `tia_ui` ouvert peut aussi se connecter aux bases restaurées. Le retrait de
  `CONNECT` se décide base par base, sur accord ; rien n'est supprimé. L'étude suit dans une PR de documentation
  distincte.
- **Proposition à la coordination**, propriétaire de `traderia db` : que `role-open tia_ui` refuse tant que la base n'a
  pas la réduction des droits. Le chantier 4 ne modifie pas cette commande.
