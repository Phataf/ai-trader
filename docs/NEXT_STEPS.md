# Prochaines étapes

**Mis à jour le 2026-12-15 vers 10:40 UTC** (prompt V14). À lire après `docs/PROGRESS.md`. La version du 2026-12-08
(procédure de première lecture du compte A, actions S2 et clé `owner-2026`) reste dans l'historique git ; la procédure
du compte A est remplacée par `docs/runbook/observation-compte-a-checklist.md` (sur `main` depuis la PR n°57).

## Point d'arrêt : décisions du propriétaire

Rien n'avance sur `main` sans lui. La coordination ne fusionne rien. `main` de référence :
`8c1ae7bddb38cf793f52b3d9f90cc99a766694c7` (tête Alembic `0011`).

| Catégorie | Objet | Branche, SHA | État |
| --- | --- | --- | --- |
| P0, 2 | Sauvegarde chiffrée des branches locales et de l'espace de supervision (V13-f, autorisée) | inventaire du 2026-12-15 | **Le propriétaire désigne et branche le support**, puis saisit lui-même la phrase de passe ; ensuite essai de restauration |
| 3 | Première lecture du compte A | `main` `8c1ae7b`, checklist `docs/runbook/observation-compte-a-checklist.md` | Demande de feu vert préparée ; fenêtre de lancement de `initialize()` à traiter d'abord (chantier 1) |
| 2 | Texte n°6, ADR 0043, **version 4** | chantier 1, en rédaction | v3 refusée (V13-c) ; aucun code avant approbation |
| 2 | Confidentialité des cinq tables (V14-a) | conception texte du chantier 4 | Ligne non remplie : code non autorisé |
| 2 | Compte de démo dédié à la recette (V14-b) | protocole de recette 1.11 | Ligne non remplie : non autorisé |
| 2 | Quatre branches du chantier 1 : registre `5a9029b153b41e180364e8ccb6f76e5270ed84fc`, préparation d'envoi `48c5f21db920d27842590ba3dc911f0b9393893c`, contextes `affb7867895a28678e18fce577187fa971850cc2`, service de contrôle `098d690d4cc3e476aeea58ee0a79a4c950b9340b` | empilées | Accord groupé à présenter (V13-b) avec SHA, dépendances et périmètres |
| 2 | Renommage de la migration de `tia_ui` en `0012` | PR n°59, commit à venir | Changement autre qu'une fusion de `main` : soumis avant la sortie du brouillon |
| 2 | Pile du n°7 (autorisation de dépense, premier mode) | chantier 3, `81db590` sur `3af69bd` | Après la passerelle (n°58) ; rôle d'écriture du registre à décider |
| Fusion | PR n°58 (passerelle Anthropic), n°59 (`tia_ui`), continuité, `base-is-main` | brouillons | Sortie du brouillon avec 5/5 et votre accord |
| 2 | Passage en privé | `docs/reports/2026-12-15-propositions-sauvegarde-ci-visibilite.md` § 3 | Étude seulement |
| — | Mesure en lecture seule de l'horloge de Windows (70 min, veille comprise) | `docs/reports/2026-12-15-etude-horloge-postgresql.md` § 5 | Décide entre PostgreSQL natif et une machine indépendante |

Déjà autorisé : corrections 2.5 du laboratoire (`f2fc220`) en brouillon ; garde du budget de variantes (`fa11ae6`) au
rang de migration suivant, après l'atterrissage de `tia_ui`.

## Développements parallèles (hors ligne, sans attendre)

| Chantier | Travail | Notes |
| --- | --- | --- |
| 1 | Code hors ligne du n°11 (V13-d) ; lecture 2 sans la marge (V13-e) ; n°6 v4 (texte) ; note du témoin hors PostgreSQL ; journal durable 1.7.3 | Rien de branché sur un terminal |
| 2 | Corrections du laboratoire ; familles, qualité des données, version du moteur 1.3.0 avant toute expérience persistante | Numéro de migration à l'atterrissage |
| 3 | Pile n°7 complète en local ; tests de non-connexion ; lecture paresseuse du coffre (proposée, catégorie 2) | Clés éphémères dans les tests seulement ; aucun appel, aucune clé réelle |
| 4 | PR n°59 ; conception texte de la confidentialité des cinq tables | Code après V14-a |

**Une seule chaîne Alembic.** Tête `0011`. Registre des réservations : `docs/chantiers/COORDINATION.md` § 4. Une seule PR
avance la tête à la fois ; le numéro définitif est tête + 1 à l'atterrissage. La version de `SignedEnvelope` suit la
même règle ; aucune n'est réservée.

## Avant tout premier ordre XM, même en démo

À établir et prouver hors ligne et en CI, puis en recette (`docs/reports/2026-12-15-protocole-recette-1.11.md`) :

1. journal durable 1.7.3 ;
2. réconciliation d'une réponse perdue (exécution comparée au prix signé ; inconnu = blocage) ;
3. exécutions partielles et issues inconnues ;
4. **codes de retour qui peuvent masquer une exécution** (texte n°11 approuvé hors ligne ; qualification de tous les
   codes restants) ;
5. partage du quota et exclusivité gardien/connecteur (n°10) ;
6. recalcul des coûts dans les décisions de gestion (n°3) ;
7. tenue face aux redémarrages et aux opérations concurrentes ;
8. horloge de la base qualifiée ;
9. témoin hors PostgreSQL du blocage des pertes (n°6 v4) ;
10. sauvegarde chiffrée qualifiée par un essai de restauration ;
11. mandat de recette signé, distinct, compte de démo dédié de préférence ; phase 1 (un ordre par propriété), puis phase 2
   (au moins 300 ordres sur au moins cinq jours de marché).

## Règles en vigueur

- Une PR dont la base n'est pas `main` reste en brouillon (contrôle informatif `base-is-main`).
- Changement de SHA d'une branche autorisée : fusion de `main` seule tracée (même patch-id) et revue par Principal ;
  tout autre changement soumis de nouveau au propriétaire.
- Une branche publiée se met à jour par fusion de `main`, jamais par force-push.
- Aucune suite PostgreSQL locale sans un contrôle de 60 s sans recul ; la CI est la preuve PostgreSQL.
- Gitleaks sur toute la plage avant chaque demande de publication.
- Aucune connexion XM, aucun ordre, aucun `order_check`, aucun appel à un fournisseur d'IA, aucune dépense, aucune
  migration appliquée à une base persistante sans autorisation spécifique.
- Compte rendu de la coordination : hors dépôt, dans l'espace de supervision.
