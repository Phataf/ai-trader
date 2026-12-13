# Étude : retirer `CONNECT` sur les bases restaurées

**Statut : étude du 2026-12-13, rien n'est exécuté.** Ces commandes modifient des bases persistantes. Elles demandent un
accord du propriétaire séparé de celui de la migration, et seule la coordination les lance.

## Le problème

- PostgreSQL accorde par défaut `CONNECT` et `TEMPORARY` à `PUBLIC` sur toute base neuve. `traderia db restore` crée sa
  base sans retirer ces droits.
- Un rôle appartient à toute la grappe. Ouvrir la connexion de `tia_ui` pour `traderia_dev` l'ouvre donc aussi pour
  chaque `traderia_restore_*`.
- Une base restaurée porte **les droits de la date de sa sauvegarde**. Avant la réduction, `tia_ui` y lit toutes les
  tables `tia`, dont `deals` (numéro de compte et serveur) et les photographies brutes.
- Les réglages du rôle (lecture seule par défaut, délais) sont propres à chaque base : `pg_restore` ne les recrée pas.

La réduction des droits ne protège donc que la base où elle est appliquée. Selon le relevé de la coordination, aucune
base restaurée ne contient aujourd'hui de photographie de compte : le risque porte sur les prochaines sauvegardes.

## Commandes exactes

D'abord le relevé, en lecture seule, qui donne la liste nominative à soumettre au propriétaire :

```sql
SELECT d.datname, d.datacl, has_database_privilege('tia_ui', d.oid, 'CONNECT') AS tia_ui_connect
FROM pg_database AS d WHERE left(d.datname, 17) = 'traderia_restore_' ORDER BY d.datname;
```

Puis, pour **chaque base nommée dans l'accord**, jamais par une boucle sur un motif :

```sql
REVOKE CONNECT, TEMPORARY ON DATABASE "traderia_restore_<nom exact>" FROM PUBLIC;
```

Puis de nouveau le relevé : `tia_ui_connect` doit valoir `false` partout.

Retour arrière, base par base :

```sql
GRANT CONNECT, TEMPORARY ON DATABASE "traderia_restore_<nom exact>" TO PUBLIC;
```

## Effets

| Qui | Effet |
| --- | --- |
| Tous les rôles de service, `tia_ui` compris | connexion refusée à cette base (`42501`) |
| `traderia` (administration, propriétaire de la base) | aucun : restauration, vérification et sauvegarde continuent |
| Sessions déjà ouvertes | elles survivent ; le relevé de `pg_stat_activity` doit être vide avant |
| Données, tables et droits internes | inchangés |
| `traderia_dev` | aucun |

**Point d'attention : la reprise après sinistre.** Si une base restaurée doit devenir la base active, les services ne
pourront plus s'y connecter. Il faudra alors, avec l'accord du propriétaire :

1. appliquer les migrations jusqu'à la tête, réduction des droits comprise ;
2. accorder `CONNECT` nommément aux seuls rôles ouverts, jamais à `PUBLIC`.

Cette étape doit entrer dans `docs/runbook/postgresql.md` en même temps que le retrait, sinon une reprise urgente
échouerait sans explication.

## Pour les restaurations futures

Retirer les droits une fois ne suffit pas : la prochaine restauration les rendrait. Je propose à la coordination, dans
`storage/db/backup.py`, d'ajouter cette commande juste après `CREATE DATABASE` et avant `pg_restore` :

```sql
REVOKE CONNECT, TEMPORARY ON DATABASE "<base neuve>" FROM PUBLIC;
```

La base est encore vide à cet instant : aucune donnée n'est exposée, même brièvement. Tests attendus, sur bases
jetables : `tia_ui` est refusé sur une base restaurée, `traderia db verify` y passe toujours.

## Autres voies écartées

- **`pg_hba.conf`** (n'admettre `tia_ui` que sur `traderia_dev`) : plus strict, mais c'est un fichier du conteneur, hors
  des migrations et facile à perdre. À garder comme seconde barrière pour le VPS.
- **Réappliquer la réduction à chaque base restaurée** : cela modifierait une base censée rester la copie fidèle d'une
  sauvegarde.
- **Supprimer les bases restaurées** : irréversible, et sans rapport avec la question.

## Décision demandée au propriétaire

1. Retirer `CONNECT` et `TEMPORARY` à `PUBLIC` sur les bases restaurées existantes, d'après la liste nominative que la
   coordination présentera.
2. Faire de même automatiquement à chaque restauration future.

Je recommande les deux, et de traiter le point 1 **avant** la recette locale réelle.
