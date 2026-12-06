# Protection de la branche main (proposition, non appliquée)

**État constaté le 2026-12-06** : dépôt `Phataf/ai-trader` **public** ; `main` sans protection de branche (`Branch not
protected`) et sans ensemble de règles (`rulesets` vide). Rien n'empêche donc techniquement une fusion avant la fin
de la CI.

**Constat** : la PR n°2 a été fusionnée par le compte du propriétaire à 12:16:36 UTC. Le job
`quality (windows-latest)` de son dernier commit (`dc79b0c`, exécution 47648286322) ne s'est terminé, vert, qu'à
12:17:02 UTC. La fusion a donc précédé la fin de la CI de 26 secondes. GitHub n'enregistre aucune demande de fusion
automatique sur cette PR (`autoMergeRequest` nul). La CI de `main` après fusion (exécution 47648336679) est verte.

## Mécanisme proposé : ensemble de règles sur la branche par défaut

Fichier : `ops/github/ruleset-main.json`. Les ensembles de règles sont disponibles sans frais sur un dépôt public.

| Règle | Effet |
| --- | --- |
| `pull_request` | Toute modification de `main` passe par une PR ; les fils de discussion doivent être résolus. Zéro approbation exigée : GitHub n'accepte pas qu'un auteur approuve sa propre PR, et le propriétaire valide seul |
| `required_status_checks` (`strict`) | Le bouton de fusion reste **désactivé** tant que `quality (ubuntu-latest)`, `quality (windows-latest)` et `secrets-scan` ne sont pas terminés et verts **sur le dernier commit**, avec une branche à jour par rapport à `main` |
| `non_fast_forward` | Aucun force-push sur `main` |
| `deletion` | `main` ne peut pas être supprimée |
| `bypass_actors` vide | Même le compte administrateur ne contourne pas les règles depuis l'interface ; seule une désactivation explicite de l'ensemble de règles le permet |

Les contrôles sont rattachés à l'application GitHub Actions (`integration_id` 15368). Un contrôle portant le même nom
mais publié par une autre source ne compte donc pas.

Compléments possibles, au choix du propriétaire :

- la fusion automatique est déjà désactivée dans les réglages du dépôt (`allow_auto_merge=false`, constaté le
  2026-12-06) : la garder ainsi ;
- garder la fusion en un seul commit ou par commit de fusion selon sa préférence ;
- ajouter plus tard une approbation obligatoire, si un second relecteur rejoint le projet.

## Application (par le propriétaire, ou par Claude Code sur son autorisation explicite)

Modifier les réglages du dépôt est une décision du propriétaire. Commandes, depuis la racine du dépôt :

```powershell
& "C:\Program Files\GitHub CLI\gh.exe" api -X POST repos/Phataf/ai-trader/rulesets --input ops/github/ruleset-main.json
```

Contrôle :

```powershell
& "C:\Program Files\GitHub CLI\gh.exe" api repos/Phataf/ai-trader/rulesets
```

Retrait, en cas de besoin, avec l'identifiant renvoyé par la commande précédente :

```powershell
& "C:\Program Files\GitHub CLI\gh.exe" api -X DELETE repos/Phataf/ai-trader/rulesets/<id>
```

## Règle de travail, indépendante du mécanisme

Aucune fusion automatique. Claude Code ne fusionne jamais une PR et n'active pas la fusion automatique. Le
propriétaire fusionne lui-même, après avoir consulté la CI du dernier commit et le rapport correspondant.
