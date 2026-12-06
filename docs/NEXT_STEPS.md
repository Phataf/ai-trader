# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-06 (fin du jalon 1.1).

## Point d'arrêt en cours : revue et fusion du jalon 1.1

Les huit étapes du jalon 1.1 sont réalisées sur `lot1/jalon-1.1`. Rapport complet : `docs/reports/jalon-1.1.md`
(fonctionnalités, preuves, S2, risques, plan du 1.2).

1. **À faire par le propriétaire :** relire le rapport, puis fusionner lui-même la PR du jalon 1.1 une fois les trois
   contrôles verts sur son dernier commit. Même chose pour la PR n°5 (Gitleaks v3), déjà verte. Fusionner la n°5
   d'abord oblige à mettre à jour la branche du 1.1 (règle « branche à jour »).
2. Ensuite seulement : jalon 1.2, après les accords ci-dessous.

## Questions en attente pour le propriétaire

1. **S2, compte de service.** Autorisez-vous les actions suivantes sur votre poste ?
   - créer un compte Windows local de test, non administrateur, dont vous saisissez vous-même le mot de passe ;
   - créer une tâche planifiée « exécuter même si l'utilisateur n'est pas connecté », qui lance
     `scripts/s2_vault_probe.py` ;
   - essayer la lecture depuis votre compte ;
   - redémarrer (au moment que vous choisissez) ;
   - changer puis réinitialiser le mot de passe ;
   - supprimer le compte et la tâche à la fin.

   Sans ces actions, AC1-05 et H-VAULT-01 restent ouverts.
2. **Premier mandat et délai de 24 heures.** Interprétation prudente retenue : une version 1 attend aussi 24 heures,
   car passer de « aucun mandat » à un mandat est une hausse. La confirmez-vous ? L'autre choix serait une prise
   d'effet immédiate de la version 1 en démo.
3. **ADR 0031** (comparaison contrôlée et recherche libre en démo) : acceptez-vous de la passer de « proposée » à
   « acceptée » ?
4. **Clé du propriétaire.** Générez `owner-2026` vous-même, hors du dossier de profil, puis ajoutez la clé publique
   à `config/keys` par une PR. Procédure : `docs/runbook/cli-administration.md`.
5. **Dossier de profil sous git.** `C:\Users\Administrateur` est un dépôt git avec un dépôt distant. Vérifiez ce qu'il
   suit et où il pousse ; je n'y ai rien modifié.
6. **Actions Node 20 du job `quality`** (`actions/checkout` v4.2.2, `astral-sh/setup-uv` v6.4.3) : autorisez-vous
   leur mise à jour, épinglée par SHA, dans une PR dédiée ?
7. **Branche locale `backup/jalon-1.1-avant-fixup`**, jamais poussée (sauvegarde d'avant la correction d'un faux
   positif Gitleaks) : puis-je la supprimer ?
8. **Prérequis du jalon 1.2**, chacun sur votre accord explicite :
   - application de `ops/dev/wslconfig.proposed.ini`, qui arrête WSL2 et tous les conteneurs ;
   - démarrage de PostgreSQL 16 dans Docker sur le port 5434.
9. **Visibilité du dépôt** : après vérification de votre abonnement GitHub Pro, confirmez le passage en privé
   (procédure : `docs/runbook/protection-branche-main.md`).
10. **MT5** : installation du terminal de démo XM et de MetaEditor avant S1 et S3 (jalon 1.4).

## Jalon 1.2 — stockage (plan détaillé)

Voir `docs/reports/jalon-1.1.md`, §6 :
- socle SQLAlchemy 2 et Alembic, avec le mot de passe lu dans le coffre ;
- schéma des tables, avec migrations montantes et descendantes ;
- rôles en moindre privilège testés par de vraies requêtes refusées (AC1-06) ;
- files `SKIP LOCKED` et `LISTEN/NOTIFY` ;
- portage sur PostgreSQL de l'audit, des registres et du budget global, avec les mêmes tests ;
- Parquet et DuckDB ;
- service PostgreSQL dans la CI Linux ;
- rapport, puis signal du démarrage possible des lots 2 à 4 en parallèle.

## Ensuite

Après le jalon 1.2 : proposition des quatre chantiers parallèles (prompt du lot 1, section 6), puis jalon 1.3 (port
courtier et `FakeBroker`) et jalon 1.4 (connecteur MT5, S1 et S3).
