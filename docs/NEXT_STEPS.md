# Prochaines étapes

**Mis à jour le 2026-12-15 vers 08:00 UTC** (prompt V12). À lire après `docs/PROGRESS.md`. La version du 2026-12-08
(procédure de première lecture du compte A, actions S2 et clé `owner-2026`) reste dans l'historique git ; la procédure
du compte A est remplacée par `docs/runbook/observation-compte-a-checklist.md` (PR n°57).

## Point d'arrêt : décisions du propriétaire

Rien n'avance sur `main` sans lui. La coordination ne fusionne rien.

| Catégorie | Objet | Branche, SHA | État |
| --- | --- | --- | --- |
| Fusion | Réparation de la n°55 | PR n°56, `coord/reparation-pr55` `096fb2860fdf150c38a0e8b8186a3c3fa7e0b3aa` | Brouillon ; à sortir du brouillon avec 5/5 et votre accord |
| Fusion | Mode observation du compte A | PR n°57, `lot1/mode-observation` `beb88c3239658837ef7402a16fbaf8b91addb1c2` | Brouillon ; idem |
| 2 | Texte n°6, ADR 0043, troisième version | `lot1/adr-drafts-1.6` `3e67e82`, SHA-256 `5bda45e454c16a78418279df72b36bcf6b1ef48dc39915a4d825524b1a1ccd69` | À approuver ou corriger |
| 2 | Texte n°11, codes de retour qui ne prouvent pas l'absence d'exécution | `lot1/constat-codes-retour` `ed9b39f`, SHA-256 `e2520b169fa13de1c25e686ae2d2269e580a4595bbf5eed1586c3a72b93bdcde` | À approuver ou corriger ; bloquant avant tout premier ordre |
| 2 | Droits PostgreSQL de `tia_ui` | chantier 4, présentation en cours | Publication en brouillon sur votre accord |
| 2 | Quatre branches du chantier 1 : registre `5a9029b`, préparation d'envoi `48c5f21`, contextes `affb786`, service de contrôle `098d690` | empilées sur `84c27c5` | Présentées après la fusion de la n°56 ; une PR chacune, la base de chacune devient `main` à son tour |
| 2 | Sauvegarde chiffrée des branches locales | `docs/reports/2026-12-15-propositions-sauvegarde-ci-visibilite.md` § 1 | Méthode et support à choisir |
| 2 | Contrôle informatif `base-is-main` | même document, § 2 | Option |
| 2 | Passage en privé | même document, § 3 | Vérifier d'abord le maintien de `main-protegee` |
| 3 | Première lecture du compte A | après fusion de la n°57 et la checklist | Feu vert distinct |
| — | Mesure en lecture seule de l'horloge de Windows (70 min, veille comprise) | `docs/reports/2026-12-15-etude-horloge-postgresql.md` § 5 | Décide entre PostgreSQL natif et une machine indépendante |

Déjà autorisé, à faire au bon moment : corrections 2.5 du laboratoire (`f2fc220`), puis garde (`fa11ae6`), en brouillon,
après la fusion de la n°56, chacune avec une tête Alembic unique et la CI PostgreSQL complète.

## Développements parallèles (hors ligne, sans attendre)

| Chantier | Travail | Notes |
| --- | --- | --- |
| 1 | Journal durable 1.7.3 ; tests des textes n°1, 3, 4, 10 ; constat P1-2 | Rien de branché sur un terminal |
| 2 | Corrections du laboratoire ; familles, qualité des données, version du moteur 1.3.0 avant toute expérience persistante | Numéro de migration à l'atterrissage |
| 3 | N°7 premier mode : N7-1 (lecture de l'autorisation, plafonds, trois enveloppes), N7-2 (témoin quotidien, anti-rejeu), N7-3 (contrat, `SignedEnvelope` version suivante, provisoire « 3 ») ; base `lot3/passerelle-anthropic` `b4b38d6` | Clés éphémères dans les tests seulement ; aucun appel, aucune clé réelle |
| 4 | Droits minimaux de `tia_ui` ; confidentialité des données des comptes (cinq tables, six si le n°6 est approuvé) | Sauvegardes chiffrées à concevoir |

**Une seule chaîne Alembic.** Tête `0011`. Une migration prend tête + 1 à son atterrissage ; les numéros provisoires
(« 0012 », « 0014 », « 0015 », « 9999 ») ne fixent aucune priorité. La version de `SignedEnvelope` suit la même règle.

## Avant tout premier ordre XM, même en démo

À établir et prouver hors ligne et en CI, puis en recette (`docs/reports/2026-12-15-protocole-recette-1.11.md`) :

1. journal durable 1.7.3 ;
2. réconciliation d'une réponse perdue (exécution comparée au prix signé ; inconnu = blocage) ;
3. exécutions partielles et issues inconnues ;
4. **codes de retour qui peuvent masquer une exécution** (texte n°11) ;
5. partage du quota et exclusivité gardien/connecteur (n°10) ;
6. recalcul des coûts dans les décisions de gestion (n°3) ;
7. tenue face aux redémarrages et aux opérations concurrentes ;
8. horloge de la base qualifiée ;
9. mandat de recette signé, distinct, compte de démo dédié de préférence ; phase 1 (un ordre par propriété), puis phase 2
   (au moins 300 ordres sur au moins cinq jours de marché).

## Règles en vigueur

- Une PR dont la base n'est pas `main` reste en brouillon.
- Une branche publiée se met à jour par fusion de `main`, jamais par force-push.
- Aucune suite PostgreSQL locale sans un contrôle de 60 s sans recul ; la CI est la preuve PostgreSQL.
- Gitleaks sur toute la plage avant chaque demande de publication.
- Aucune connexion XM, aucun ordre, aucun `order_check`, aucun appel à un fournisseur d'IA, aucune dépense, aucune
  migration appliquée à une base persistante sans autorisation spécifique.
- Compte rendu de la coordination : hors dépôt, dans l'espace de supervision.
