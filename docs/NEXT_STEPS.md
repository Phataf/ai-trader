# Prochaines étapes

**Mis à jour le 2026-12-25** (`main` = `a1c6463`). À lire après `docs/PROGRESS.md`. La version du
2026-12-08 (procédure de première lecture du compte A, actions S2 et clé `owner-2026`) reste dans l'historique git ; la
procédure du compte A est remplacée par `docs/runbook/observation-compte-a-checklist.md` (sur `main` depuis la PR n°57).

## Mise à jour du 2026-12-25 (`main` = `a1c6463`) — prime sur les sections suivantes

Aucune date n'est une heure d'attente : une tâche dont les prérequis sont réunis commence.

### Ordre des fusions

Une à la fois, par le propriétaire, à jour sur `main`, avec les contrôles requis verts. Une PR bloquée passe après la
suivante prête. Aucune fusion pendant une séance.

1. n°220, journal des appels aux modèles.
2. n°206, heure du serveur par période mesurée.
3. n°233, deux précisions à l'ADR 0046, avant tout service XM.
4. n°230, règlement d'une commande par les transactions.
5. n°231, ADR 0036 renforcé et sa migration **0021**. DEV-SIM ne passe en 0021 que sur un accord distinct.
6. n°209, plan de phase signé ; n°207, garde du dernier compte.
7. Ensuite : n°234, 235, 236 et 237, puis le numéro d'ordre des positions et le service XM.

La n°232 (file de fusion) reste en brouillon et inactive.

### Avant le premier ordre en démo XM

La liste du 23/12, dans `docs/PROGRESS.md`, reste entière. S'y ajoutent :

- la trace d'une fermeture par stop, avec sa cause et son heure ;
- l'alerte d'une fermeture due qui attend depuis plus de 60 secondes, et celle de fermetures refusées, reçues par un
  canal qui marche ;
- le cas du marché fermé, et une limite au temps de retenue du bail d'envoi ;
- la réservation du terminal par le service XM ;
- un essai PostgreSQL de l'admission en démo, et l'essai d'origine de l'agent.

### Points d'arrêt (25/12)

- Aucune séance, aucun import et aucune lecture sans la confirmation du jour.
- Aucune migration de DEV-SIM ni de la base du propriétaire sans accord distinct.
- Aucun ordre, aucun `order_check`, aucun accès au coffre, aucun gardien chargé, aucune fusion par une session.

## Mise à jour du 2026-12-23 au soir (`main` = `7614e82`)

Heures UTC. Ce sont des échéances maximales, jamais des heures d'attente.

| Quand | Quoi | Accord du jour demandé |
| --- | --- | --- |
| 23/12, après la sauvegarde de 22:30, ou 24/12 après `sim-s02` | Import HISTO-XM : contrôle à blanc, puis import | oui, deux fois |
| 24/12 matin, lancement au plus tard à 09:50 | Séance de quatre passages sur A, lue à l'écran | oui |
| 24/12, 11:30 | Tout est arrêté sur A et B | — |
| 24/12, 12:00 à 16:00 | Session `sim-s02`, à la version `437a9e8b` | oui |
| 24/12, après `sim-s02` | Comparaison de l'écran et de la base, puis déclaration de mise en service si M1 à M5 sont constatés | — |
| 24/12 après `sim-s02`, ou ensuite | Première lecture de B | oui |
| 25/12 | `sim-s03`, seulement si `sim-s02` ne finit pas normalement | oui, et un mandat signé |

Pendant une séance, aucun autre programme Python du projet ne tourne, et un seul terminal de démo est ouvert.

### Ordre des fusions

Une à la fois, à jour sur `main`, verte en CI. Aucune fusion pendant la séance sur A, ni le 24/12 de 11:30 à la fin de
la comparaison qui suit `sim-s02`.

1. Sans dépendance : cette documentation ; les rapports exploratoires XM, après accord sur leurs essais modifiés.
2. Écrans : incidents, arrêt d'urgence, intentions et positions perdues.
3. Preuve d'audit et sa migration (0020).
4. Correctif du service : console, journal, motif des refus. Il ouvre l'exploitation continue.
5. Copie en base de l'arrêt d'urgence.
6. Sorties quand l'heure du serveur est refusée, bail d'envoi, expositions par instrument, puis heure du serveur par
   compte.
7. ADR 0048, choix B, et sa migration (0021).
8. Plan de phase ; pire prix ; libellés de l'interface ; garde du dernier compte.
9. Ensuite : amendement 2 de l'ADR 0046, annulation des ordres en attente, branchement du pire prix, ADR 0036 renforcé.

### Gestes du propriétaire

1. Confirmer chaque séance le jour même.
2. Fusionner, une PR à la fois, six contrôles verts sur le SHA final.
3. Répondre aux textes présentés : admission des stratégies, identification des comptes, règle des swaps, courtier
   simulé en exécution instantanée, conditions d'une première utilisation du fournisseur d'IA.

### Points d'arrêt (23/12 au soir)

- Aucune séance, aucun import et aucune lecture sans la confirmation du jour. Une session finie ou coupée ne reprend
  pas.
- Aucune migration de DEV-SIM ni de la base du propriétaire sans accord distinct.
- Aucun ordre, aucun `order_check`, aucun accès au coffre, aucun gardien chargé, aucune fusion par une session.

## Mise à jour du 2026-12-22 à 21:17 UTC (`main` = `212203e`)

Cible : **le 24 décembre**, plateforme d'observation et de simulation avec interface. Heures UTC, visées, sans engagement.

| Quand | Quoi | Accord du jour demandé |
| --- | --- | --- |
| 22/12, soir | **Fait** : fichiers de session, pré-vol de DEV-SIM sans session, mandats `sim-s01` et `sim-s02` signés, constat H-OBS-1, fichier de licence HISTO-XM | — |
| 23/12, 08:00 à 09:00 | Lecture HISTO-XM, une seule fois ; puis essai à blanc et import, si la licence est écrite | oui |
| 23/12, 09:45 à 11:30 | Séance courte sur A, lue à l'écran par l'API 8765 | oui |
| 23/12, 11:30 | **Gel** : SHA de l'essai lu sur `main`. Aucune fusion jusqu'à la fin de l'essai ou du repli, sauf un correctif de l'essai, sans migration | — |
| 23/12, 11:30 à 12:45 | Dossier de l'essai au SHA du gel ; DEV-SIM montée de 0018 à 0019, droits relus ; mandat `sim-s01` enregistré ; calendrier du jour | oui, pour la montée |
| 23/12, 13:00 à 17:00 | Répétition avec `sim-s01` ; premières intentions simulées à 16:00 et 16:45 | oui |
| 24/12, 13:00 à 16:00 | Essai avec `sim-s02` | oui |
| 25/12, avant 12:00 | Repli avec `sim-s03`, si l'essai a échoué | oui |

L'observation de A et la simulation ne tournent jamais en même temps. Un seul terminal de démo est ouvert à la fois.

### Ordre des fusions

1. **Avant le gel** : tout ce qui était nécessaire à la répétition est fusionné. Seule cette mise à jour de continuité
   peut encore l'être, avant 09:15 ; sinon après l'essai.
2. **Après l'essai** : segment scellé, erreurs sans prix, fermeture d'un calcul interrompu, commande de backtest ; preuve
   d'audit ; expositions par instrument ; écrivain de l'état de l'arrêt d'urgence ; annulation des ordres d'ouverture en
   attente ; protocole 2 du gardien et sa migration ; garde du dernier compte connecté ; heure du serveur par compte.

Une seule tête Alembic : chaque migration prend le numéro tête + 1 à son atterrissage. L'API du propriétaire doit continuer
de démarrer sur sa base en 0016 : un test de la CI le prouve, et la liste de ses droits ne change pas.

### Gestes du propriétaire

1. Confirmer chaque séance le jour même : HISTO-XM, A, répétition, essai, repli, installation de B et de C.
2. Déclarer le calendrier simulé chaque jour ; signer de nouveau `sim-s02` si la répétition ne finit pas normalement.
3. Fusionner, une PR à la fois, six contrôles verts sur le SHA final.
4. D2, après l'essai : donner la clé et le support.
5. Au point du 23/12 vers 18:00 : question 4 de l'ADR 0048, exécution au marché et budget de la première phase sur R,
   mesure des coûts XM.
6. Au point du 24/12 : expositions par instrument et leurs deux changements de tests ; annulation des ordres en attente à
   l'arrêt demandé.

### Points d'arrêt (22/12, 21:17)

Ceux de la section suivante restent valables. S'y ajoutent :

- Aucune session simulée, ni répétition ni essai, sans l'accord du jour. Une session finie ou coupée ne reprend pas.
- Aucun import HISTO-XM sans lecture conforme, contrôle à blanc conforme et confirmation du propriétaire.
- Aucune compilation nouvelle du gardien.

## Mise à jour du 2026-12-22 à 02:34 UTC (`main` = `336afa2`)

Cible : le 26 décembre, une plateforme en observation et en simulation avec une interface exploitable ; le 28 décembre,
une première séance continue. Dates visées, sans engagement.

| Résultat | Reste à faire | Qui |
| --- | --- | --- |
| R1. Interface démarrable, reliée aux données disponibles | API de simulation sur le port 8766, qui ne lit que DEV-SIM ; phase 2 des écrans | chantier 4 |
| R2. Observation périodique de A | Réouverture de A et relecture de ses protections ; H-OBS-1 ; arbre de lancement ; première séance courte, sur confirmation | le propriétaire, chantier 5, la coordination |
| R3. Préparation de B et de C | Installation, contrôle des réglages de protection identiques à ceux de A, première lecture ; lanceur par compte | le propriétaire, chantiers 5 et 6 |
| R4. Moteur de stratégie et de contrôle sur FakeBroker | Textes d'ADR des comptes simulés, puis composition et point d'entrée du service ; série D1 | chantiers 1 et 2 |
| R5. Décisions, intentions, positions simulées et incidents visibles | Dépend de R4 et de l'API de simulation. L'état affiché doit égaler l'exécution effective | chantiers 4 et 1 |
| R6. Démarrage, arrêt et reprise simples | `docs/runbook/demarrage-arret-reprise.md` : partie générale écrite, à éprouver ; partie interface et API à compléter | la coordination, chantier 4 |

### Ordre des travaux

1. HISTO-XM : code, relectures, suite complète, PR ; fusion au plus tard le 28/12, lecture visée le 23/12.
2. Contrôles à l'import, obligatoires avant tout import du jeu réel.
3. Reconnaissance d'un même instrument sous plusieurs noms, avant toute exploration sur des barres XM.
4. Dès que chacune est prête : journée D1 ; service en simulation et son point d'entrée ; API 8766 et écrans ; lanceur
   de B et C ; heure du serveur par compte ; protocole 2 du gardien et migration 0019.
5. Essai intégré du producteur, du contrôle, du FakeBroker et de l'interface sur DEV-SIM, visé le 26/12.

### Dépendances réelles

- La validation des textes d'ADR (compte simulé, statut, mandat par session, clé éphémère) avant la **fusion** du
  service en simulation, pas avant son développement.
- H-OBS-1 et la réouverture de A avant la séance courte ; la compilation d'essai ne la retarde pas.
- Une seule tête Alembic : chaque migration prend le numéro tête + 1 à son atterrissage.
- La boucle sur A et la simulation ne tournent pas en même temps : la boucle s'arrête si un autre programme Python du
  projet tourne.

### Gestes du propriétaire

1. Confirmer que tous les terminaux MT5 sont fermés, pour la compilation d'essai.
2. Relire la première bougie M15 d'`EURUSD#` sur A.
3. Rouvrir A selon la liste de revérification, puis faire H-OBS-1.
4. Valider ensemble les textes d'ADR.
5. Fusionner les PR prêtes, une à la fois, avec six contrôles verts sur le SHA final.
6. D2 : préciser le support et le créneau.
7. Confirmer séparément la séance courte sur A et la lecture HISTO-XM.

### Points d'arrêt (22/12)

- D11 et D12 ne se rejouent jamais. La boucle sur A, HISTO-XM et toute première lecture de B, de C ou de R demandent
  chacune la confirmation du propriétaire.
- Le compte réel du propriétaire n'est rattaché à rien. S'il apparaît dans un terminal du projet, rien n'est lancé.
- Aucun ordre, aucun `order_check`, aucun accès au coffre, aucun lancement de MT5 par une session.
- Aucune migration de la base du propriétaire. Aucun gardien chargé. Aucune fusion par une session.

## Mise à jour du 2026-12-21 à 12:35 UTC (`main` = `b1b27ac`)

Cible : le 26 décembre au plus tard, dans la mesure du réalisable. Six résultats, et ce qui manque à chacun :

| Résultat | Reste à faire | Qui |
| --- | --- | --- |
| R1. Interface démarrable, reliée aux données disponibles | Publier les écrans Simulation, Résultats exploratoires et Incidents ; API de simulation sur un port distinct de 8765 | chantier 4 |
| R2. Observation périodique de A | Verrou exclusif des lectures ; D12 ; constat H-OBS-1 ; confirmation du lancement | chantier 5, la coordination, le propriétaire |
| R3. Préparation de B et de C | Page d'installation, procédure de première lecture, lanceur par compte | la coordination, chantiers 5 et 6 |
| R4. Moteur de stratégie et de contrôle sur FakeBroker | Journal des commandes (0018) ; lectures de positions ; signataire des sorties ; producteur `strategy_runtime` ; puis la composition en simulation sur la base DEV-SIM | chantiers 1 et 2 |
| R5. Décisions, intentions, positions simulées et incidents visibles | Dépend de R4 et de l'API de simulation | chantiers 4 et 1 |
| R6. Démarrage, arrêt et reprise simples | Runbook du MVP | la coordination, chantier 4 |

### Dépendances réelles

- La PR n°166 (ADR) avant le code du producteur, des fichiers compagnons et du protocole 2.
- Le journal des commandes avant la composition ; la composition demande aussi les lectures de positions et le
  producteur.
- Le verrou avant toute boucle, toute importation HISTO-XM et toute première lecture de B ou de C.
- Les fichiers compagnons avant toute importation HISTO-XM.

### Gestes du propriétaire

1. D12 : confirmer le créneau, faire les contrôles de la fiche v1.5, puis lancer une seule fois.
2. Fusionner les PR prêtes, une à la fois, avec six contrôles verts sur le SHA final.
3. Constat H-OBS-1 et lancement de la boucle sur A, après D12 et la fusion du verrou.
4. D2 : préciser le support et le créneau.

### Points d'arrêt (21/12)

- D12 : une seule exécution, aucune relance après un appel effectif. D11 n'est jamais rejouée.
- Aucun ordre, aucun `order_check`, aucun accès au coffre, aucun lancement de MT5 par une session.
- Aucune migration de la base du propriétaire. Aucun service lancé contre DEV-SIM avant l'accord de la coordination.
- Aucun gardien chargé. Aucune fusion par une session.

## Mise à jour du 2026-12-20 à 09:41 UTC (`main` = `f111a19`)

Les n°137 à n°143 sont fusionnées ; aucune PR n'est ouverte. D11 a donné la première lecture XM réussie (voir
`docs/PROGRESS.md`). Les deux premières priorités du propriétaire passent avant tout le reste et ne dépendent ni du
bail, ni de S4/S5, ni du laboratoire : le chantier 4 a la priorité pour la suite complète. Chaque publication part sur
signal de la coordination, en brouillon ; le propriétaire seul fusionne.

| Priorité | Action | Qui | État |
| --- | --- | --- | --- |
| Fait | Démarrage réel de l'interface | le propriétaire, accompagné par le chantier 4 | Réussi le 2026-12-20 vers 06:02 UTC, après sauvegarde et migration de la base locale jusqu'à 0016 sur autorisation écrite du propriétaire. Toute migration ultérieure de cette base (une 0017, par exemple) demande une nouvelle autorisation. Rapport D11 affiché le même jour vers 08:32 UTC (n°145). Correction du runbook pour une base antérieure à la 0012 : n°150 |
| P1 | Observation périodique du compte de démo A, codage seul | chantiers 1 (boucle et lanceur), 4 (lecture et écran), 5 (spécification, tests attendus, relecture) | Lanceur D11 publié tel qu'exécuté ; boucle PowerShell au premier plan ; écran « dernière observation prouvée » et « dernière tentative ». Tests d'abord, données `SIMULATED`. Aucun lancement : la liste de lancement et la dérogation pour les passages prouvés relèvent d'une décision ultérieure du propriétaire |
| Fait | Affichage du rapport D11 | chantier 4, gestes du propriétaire | n°145 fusionnée ; rapport affiché le 2026-12-20 vers 08:32 UTC sur l'écran Système : preuve d'exécution établie, empreintes concordantes, aucun refus, libellé permanent « observation historique, pas une connexion active », montant « non disponible » |
| P0 | Relecture de `[Experts]` de A fermé | la coordination, après la fermeture du terminal par le propriétaire | Lecture du fichier seule, sans aucun appel à MT5. D11 n'est jamais rejouée |
| P1 | Fiche D12 | chantier 1, relecture de la coordination | Texte d'abord ; aucune exécution le 20/12. Le marché des changes est fermé le week-end : la fiche dit ce qu'une lecture faite marché fermé peut mesurer ou non. Le propriétaire confirme la fiche et le SHA avant toute exécution |
| P1 | Application de MANDAT-EXPIRÉ | chantier 1 | `refresh` tient le registre sur le dernier mandat signé ; `judge` refuse toute entrée sans mandat en vigueur ; un test garde le registre tenu sur un mandat expiré tout en refusant les entrées. Tests d'abord |
| P0 | Sauvegarde D2 | la coordination, puis le propriétaire | Préparée par la coordination ; le propriétaire précise le support et le créneau ; essai de restauration ; le moratoire ne se lève que sur son accord écrit |
| P2 | Échéance du bail (BAIL-PUB) | chantier 1 | Plan v2.3, puis brouillon sur signal. Le branchement opérationnel reste interdit |
| P2 | Journal 1.7.3 S4 et S5 (S4S5) | chantier 1 | Tests d'abord ; migration au numéro de tête plus un au moment de la PR, testée seulement sur les bases jetables de la CI, jamais appliquée à une base persistante |
| P2 | Calendrier, producteur | chantier 5 | Mise à jour depuis `main` faite en local ; suite complète, puis brouillon sur signal |
| P2 | Laboratoire | chantier 2 | Instants normalisés en UTC (jour du serveur, swaps), tests d'abord |

### Vérifications ultérieures

- **Droits de `tia_ui` au niveau du schéma et de la base** : le contrôle au démarrage de l'API
  (`api/startup_rights.py`) exclut le schéma `public` et ne lit pas les privilèges de la base. À vérifier sur la
  base du propriétaire : aucun droit de création de `tia_ui` dans le schéma `public` ; ses autres privilèges au
  niveau de la base (`CONNECT`, `CREATE`, `TEMPORARY`) limités à ce que l'API utilise. Lecture du catalogue seulement,
  aucune modification sans accord.
- **Relance de la CI de `main`** : geste du propriétaire ; aucune modification du workflow sans son accord.

### Points d'arrêt (20/12, 05:05)

- D11 n'est jamais rejouée. Aucune exécution contre MT5 sans autorisation ciblée ; aucun ordre, aucun `order_check`.
- Aucun accès au coffre ; aucune migration appliquée à une base persistante ; aucun programme MQL5 compilé ni chargé.
- Aucune fusion par une session. L'essai externe de l'alerte hors couverture est différé jusqu'à la qualification
  transactionnelle.

## Mise à jour du 2026-12-19 à 08:20 UTC (`main` = `89a0d04`)

Les n°130 à n°133 sont fusionnées. Le tableau de la section du 04:30 reste valable ; les lignes ci-dessous le
complètent ou le remplacent.

| Priorité | Action | Qui | État |
| --- | --- | --- | --- |
| P0 | Interface en lecture seule | le propriétaire, accompagné par le chantier 4 | Démarrage de la base, de l'API et de l'interface depuis une copie de `main` à jour, **distincte de l'arbre de D11** (`%USERPROFILE%\Downloads\tia-c1-paliers`). Cet arbre ne reçoit ni `git pull`, ni `uv sync`, ni `npm ci`, ni aucune commande du runbook. `accounts.yaml` est facultatif dans cette copie. Avant l'exécution de D11, l'API est arrêtée. Refus possibles au démarrage : « secret db.tia-ui absent » appelle l'autorisation ciblée A ; « base injoignable » alors que le conteneur est sain appelle l'autorisation ciblée B ; « droits de tia_ui différents de la liste exacte » se rapporte tel quel |
| P0 | Correction de `docs/runbook/demarrage-interface.md` | chantier 4 | Documentation seule : copie de `main` distincte de l'arbre de D11, `accounts.yaml` facultatif, API arrêtée avant D11, coffre choisi par défaut par `traderia api serve` et ce qu'il implique pour une copie neuve |
| P1 | Reprise du chantier 1 | le propriétaire (relance de la session), puis le chantier 1 | Une PR à la fois : ADR 0048 v1.3 (documentation seule, la fusion vaut adoption), journal 1.7.3 S1–S3, MANDAT-EXPIRÉ, plan v2 de l'échéance du bail avant tout code, alerte hors couverture |
| P2 | File locale du laboratoire | chantier 2 | Une branche à la fois : jour du serveur, garde des swaps, défauts de données, objectifs, puis les suivantes. Pour la branche du jour du serveur, avant sa publication et tests d'abord : la clé `server_day_measured` est toujours écrite, et une clé absente ou mal formée vaut « non mesurée ». Pour les branches déjà écrites, l'historique est gardé tel quel et décrit dans la PR ; tout travail nouveau commence par ses tests. La branche qui porte une migration attend D11 et un accord distinct |
| P2 | Jeux de données à contrôler de nouveau | chantier 2 | Avant tout essai sur un jeu contrôlé par une version antérieure du contrôle de qualité (`recheck_dataset`) |
| P2 | Mesure de H-XM-LIMIT-TICK | plus tard | Elle demande de vrais ordres limite sur le compte de démo : une campagne d'ordres soumise à une autorisation distincte du propriétaire, qui n'est pas accordée |

### Points d'arrêt (19/12, 08:20)

- Ceux de la section du 04:30, inchangés.
- L'arbre de D11 ne reçoit aucune commande du runbook de l'interface, ni `git pull`, ni `uv sync`, ni `npm ci`.
- Aucun accès nouveau au coffre hors des autorisations ciblées A ou B ; un refus de droits de `tia_ui` n'en est pas
  une.

## Mise à jour du 2026-12-19 à 04:30 UTC (`main` = `2a4bd0e`)

Les n°124 à n°129 sont fusionnées ; aucune PR n'est ouverte. Décisions du propriétaire du 19/12 à 04:07 UTC : voir
`docs/PROGRESS.md`. Priorité aux preuves opérationnelles : un premier JSON XM, une lecture effective du compte A, une
interface locale réellement utilisable. Chaque publication part sur signal de la coordination, au plus deux PR ouvertes
par chantier ; avant chaque fusion, la PR est mise à jour depuis `main` et ses contrôles repassent au vert ; le
propriétaire seul fusionne. Avancement en Conçu / Développé / Intégré / Qualifié / Opérationnel.

| Priorité | Action | Qui | État |
| --- | --- | --- | --- |
| P0 | Étape 0, constat, D11 | le propriétaire seul | Fiche v3.2-r1 et commande de l'étape 0 remises. Relecture de `[Experts]` de A fermé : une seule ligne `Api=0` donne l'étape 0, une seule ligne `Api=1` la rend sans objet, tout autre cas est un arrêt. Confirmation écrite du SHA `d3e053c` et de la fiche avant l'exécution. D4-bis 60 s, délai 120 s, aucune relance, aucun ordre, aucun `order_check`, aucun accès au coffre. Pendant l'exécution, aucun autre programme Python du projet (API, tests) ne tourne, et l'arbre de D11 n'est pas touché. Après D11, A fermé : relecture de `[Experts]` |
| P0 | Interface en lecture seule | le propriétaire, accompagné par le chantier 4 | Démarrage de la base, de l'API et de l'interface selon `docs/runbook/demarrage-interface.md`, dans une copie de `main` distincte de l'arbre de D11, avant ou après D11. Aucune migration. Un secret ou un droit réellement manquant donne une autorisation ciblée. Le chantier 4 corrige ce qui bloque le démarrage |
| P0 | Sauvegarde D2 | le propriétaire, la coordination | Chaque chantier commite avant le geste ; fenêtre sans commit annoncée ; essai de restauration ; le moratoire ne se lève que sur l'accord écrit du propriétaire |
| P1 | Après une lecture complète de A | la coordination | Liste des développements strictement nécessaires à un flux local d'observation affiché par l'interface, en séparant la validation d'un solde et l'affichage de son montant, avec les autorisations qu'ils demandent |
| P1 | ADR 0048 v1.3 | chantier 1 | Documentation seule : un document signé ne bloque jamais à lui seul une sortie ; le stop serveur réduit la perte sans la garantir ; le gardien n'est ni chargé ni qualifié. Fusion = adoption ; puis son code, tests d'abord |
| P1 | Journal 1.7.3 S1–S3 | chantier 1 | Fusion de `main`, mypy à 0, suite sous jeton. S2 : deux lectures complètes et distinctes à au moins 10 s, jamais un même résultat relu. S4 et S5 après D11 et un accord distinct : une lecture manquante ou partielle du journal n'autorise jamais une entrée, concurrence couverte avant l'envoi ; aucun fichier ni numéro de migration avant |
| P1 | MANDAT-EXPIRÉ ; échéance du bail, plan v2 | chantier 1 | Tests d'abord ; plan du bail soumis avant tout code (reprise contrôlée, exclusion effective de l'ancien processus) |
| P1 | Alerte hors couverture | chantiers 1 et 4 | Notification effective au propriétaire avant toute qualification transactionnelle ; mode de B et C vérifié à leur première lecture |
| P2 | File locale du laboratoire | chantier 2 | Une branche à la fois, tests d'abord ; la branche qui porte une migration attend D11. Preuves de marché du segment scellé : demande distincte, plus tard |
| P2 | Calendrier ; gardien S | chantiers 5 et 6 | À leur réouverture : producteur et amendement de l'ADR 0046 ; revue du gardien S et page de compilation écrite seulement |
| P2 | Après D11 | chantier 1 | Publication du lanceur à paliers |

### Points d'arrêt (19/12, 04:30)

- Étape 0, constat et D11 : le propriétaire seul. Une seule exécution de D11, aucune relance.
- Constat incomplet, A connecté : A quitté, sauvegarde remise et vérifiée par son empreinte, rapport. Jamais d'Algo
  Trading activé sur A.
- Après `ATTACH_FAILED` : aucune relance, aucune proposition avant examen.
- Aucune nouvelle séance N2 sans anomalie nouvelle démontrée.
- Toute migration, tout changement de version, tout chargement MQL5, tout nouvel accès au coffre, toute transaction XM.
- Toute divergence d'une valeur attendue se signale ; elle ne se corrige jamais pour passer un refus.

## Mise à jour du 2026-12-18 à 21:10 UTC (`main` = `1ad1c4b`)

Les n°119 à n°123 sont fusionnées ; aucune PR n'est ouverte au relevé de 20:55 UTC. Décisions du propriétaire du 18/12 à
16:52 UTC et résultat de N2-e : voir `docs/PROGRESS.md`. Priorité : étape 0 sur A, constat, puis D11 et sa lecture en
quatre niveaux. Chaque publication part sur signal de la coordination, au plus deux PR ouvertes par chantier ; le
propriétaire seul fusionne. Avancement en Conçu / Développé / Intégré / Qualifié / Opérationnel.

| Priorité | Action | Qui | État |
| --- | --- | --- | --- |
| P0 | Décision sur le dossier AppData créé en mode portable | le propriétaire | Attendue avant la remise de la fiche v3.2-r1 |
| P0 | Fiche D11 v3.2-r1 | la coordination | Rédigée. Remise après cette décision ; le propriétaire confirme ensuite par écrit le SHA `d3e053c` et la v3.2-r1 |
| P0 | Étape 0, constat, D11 | le propriétaire seul ; les trois peuvent se suivre dans une même séance | Étape 0 seulement si une relecture de A fermé montre une seule ligne `Api=0` (cas du 18/12 à 21:00). `config/demo/accounts.yaml` créé par le propriétaire (entrée unique `xm-demo-a`, sans mot de passe), jamais lu par une session. D4-bis 60 s, délai 120 s, aucune relance, aucun changement de version ni de levier, aucun ordre, aucun `order_check`, aucun accès au coffre. Après D11, A fermé : relecture de `[Experts]` en lecture seule |
| P1 | Continuité | la coordination | PR de documentation seule |
| P1 | Règle 173-Q3 | chantier 1 | Fusion de `main`, suite sous jeton au SHA final |
| P1 | Fermeture répétée et sa démonstration | chantier 1 | Exposition jamais accrue, jamais de position opposée, aucune seconde fermeture aveugle tant que la première est `UNKNOWN`, entrées refusées et alerte en mode de compte inattendu ; puis qualification de H-XM-CLOSE-BY-TICKET en démo |
| P1 | Levée du verrou R7 | chantier 2 | PR distincte, tests d'abord (ADR 0047 § 5) |
| P1 | Seconde PR de l'interface | chantier 4 | « heure simulée » et « fraîcheur du rapport inconnue » dans /lab ; procédure de démarrage essayée dans l'ordre ; scénario écran par écran. Objectif indicatif : 19/12 |
| P1 | Journal 1.7.3 S1–S3, S2 corrigée | chantier 1 | Après la fusion de 173-Q3. S4 et S5 après D11 et un accord distinct ; aucun fichier ni numéro de migration avant |
| P1 | Échéance du bail, plan v2 | chantier 1 | Reprise contrôlée ; un échec efface la preuve du bail ; test d'un ancien processus suspendu puis réveillé ; délai des sorties et alertes écrits dans le plan |
| P1 | ADR 0048 v1.2, puis son code ; MANDAT-EXPIRÉ | chantier 1 | Texte d'abord (fusion = adoption), puis code, tests d'abord |
| P2 | File locale du laboratoire | chantier 2 | La branche qui porte une migration attend D11 |
| P2 | Calendrier ; gardien S | chantiers 5 et 6 | À leur retour : producteur et amendement de l'ADR 0046 ; revue du gardien S et page de compilation écrite seulement |
| P2 | Après D11 | chantier 1 | Publication du lanceur à paliers |
| P2 | Sauvegarde D2 | le propriétaire | Inchangé ; le moratoire ne se lève que sur son accord écrit |

### Points d'arrêt (18/12, 21:10)

- Étape 0, constat et D11 : le propriétaire seul. Une seule exécution de D11, aucune relance.
- Constat incomplet, A connecté : A quitté, sauvegarde remise et vérifiée par son empreinte, rapport. Jamais d'Algo
  Trading activé sur A.
- Après `ATTACH_FAILED` : grille v3, aucune relance, aucune proposition avant examen.
- Toute migration, tout changement de version, tout chargement MQL5, tout nouvel accès au coffre, toute transaction XM.
- Toute divergence d'une valeur attendue se signale ; elle ne se corrige jamais pour passer un refus.

## Mise à jour du 2026-12-18 à 12:30 UTC (`main` = `5e61c54`)

Les n°114 à n°118 sont fusionnées ; aucune PR n'est ouverte au relevé de 12:07 UTC. Décisions du propriétaire du 18/12 à
11:40 UTC : 173-Q3 et 173-Q2/Q4 OUI, 173-COUPURE reportée (voir `docs/PROGRESS.md`). Priorité : N2, puis D11 et sa
lecture en quatre niveaux. Avancement en Conçu / Développé / Intégré / Qualifié / Opérationnel.

| Priorité | Action | Qui | État |
| --- | --- | --- | --- |
| P0 | N2 : V3 sur l'instance vierge | le propriétaire seul | Page v2 telle quelle, plus le contrôle C0 « Ouvrir le dossier des données » : le dossier montré doit être celui de l'instance vierge, sinon arrêt |
| P0 | Fiche D11 v3.2-r1 | la coordination | Après N2, seulement si une clé unique est identifiée : résultat N2 ; V2 sur A fermé (sauvegarde, essai de restauration, une seule ligne changée en UTF-16 LE, commande éprouvée sur une copie du fichier de l'instance vierge) ; constat A connecté ; ordre des relevés -10005 ; `accounts.yaml` créé par le propriétaire ; lecture en quatre niveaux |
| P0 | D11 | le propriétaire seul, une fois | Après sa confirmation écrite du SHA `d3e053c` et de la v3.2-r1. Aucune relance. Le lanceur ne lit ni le coffre ni aucun mot de passe |
| P0 | C11, puis AC1-18 | chantier 1 | Publication dans la limite de deux PR ouvertes, suite sous jeton au SHA final |
| P1 | Règle 173-Q3 | chantier 1 | Dans `control/`, tests d'abord, suite sous jeton ; ne retarde ni ne bloque jamais une sortie protectrice |
| P1 | ADR du document signé (173-Q2/Q4) | chantier 1 | Groupée avec l'ADR 0043 ; texte avant le code ; avant le premier ordre de démo |
| P1 | Deux risques | chantier 1 | D'abord les tests FakeBroker de la fermeture répétée ; l'échéance du bail avec le branchement de `ConnectorLease` |
| P1 | Journal durable 1.7.3 | chantier 1 | Étape 1 dès que C11 est sur `main` |
| P1 | Code de l'ADR 0047 et inventaire des écrivains | chantier 2 | Publication ; la levée du verrou R7 est une étape distincte |
| P1 | Interface | chantier 4 | PR B ; puis « aucune donnée XM », fraîcheur par séance, procédure de démarrage (le démarrage de l'API lit le coffre : geste du propriétaire), scénario de démonstration. Objectif indicatif : 19/12 |
| P1 | Gardien S | chantier 6 relit | Aucune compilation, aucun auto-test, aucun chargement |
| P1 | Calendrier | chantier 5 | Publication du producteur ; amendement de l'ADR 0046 |
| P2 | Sauvegarde D2 | le propriétaire | Commandes contrôlées prêtes ; geste sur support chiffré ; le moratoire ne se lève que sur son accord écrit |
| P2 | Après D11 | chantier 1, coordination | Publication du lanceur ; renforcement en base de la garde du lot (migration, demande distincte) ; terminal R |

### Points d'arrêt (18/12, 12:30)

- N2 et D11 sont exécutées par le propriétaire seul. Une seule exécution, sans relance automatique.
- Après `ATTACH_FAILED` : aucune relance, aucune proposition avant examen.
- Tout changement de version, tout chargement MQL5, toute migration persistante, tout nouvel accès au coffre, toute
  transaction XM.
- Toute divergence d'une valeur attendue : elle se signale et ne se corrige jamais pour passer un refus.

## Mise à jour du 2026-12-18 (`main` = `e83a6ae`) — prime sur les sections suivantes

Les n°104 à n°111 sont fusionnées et aucune PR n'est ouverte. Décisions du propriétaire du 17/12 à 23:51 UTC : BALANCE-READ
et AC1-18 OUI, SIM-BASE reportée (voir `docs/PROGRESS.md`). Priorité : le résultat N2, puis le premier JSON valide D11.
Avancement en Conçu / Développé / Intégré / Qualifié / Opérationnel.

| Priorité | Action | Qui | État |
| --- | --- | --- | --- |
| P0 | N2, V3 : instance vierge | le propriétaire seul, sur une page relue par le superviseur | Page préparée par la coordination : copie du seul `terminal64.exe` (empreinte, version 6410, signature MetaQuotes), réseau coupé (aucune carte physique active, aucune route par défaut), cycles de relevé avant et après le geste, arrêt sur toute preuve manquante ou tentative de mise à jour |
| P0 | N2, V2 : clé sur A fermé | le propriétaire seul | Seulement si V3 identifie la clé. Sauvegarde des fichiers concernés, restauration écrite et essayée, une seule clé modifiée, diff consigné. Jamais Algo Trading réactivé sur A authentifié |
| P0 | `balance_read` dans le lanceur | chantier 1, `lot1/lanceur-paliers`, tests d'abord, suite sur jeton | Vrai seulement si le solde déjà lu au palier compte passe sa validation ; aucun nouvel appel MT5 ; le montant n'apparaît dans aucune sortie. Le nouveau SHA remplace `07b7573` |
| P0 | D11 : fiche v3.2, puis exécution unique | la coordination, relecture du superviseur, puis le propriétaire | Au SHA final, avec ses preuves ciblées. Trois résultats : rattachement, compte lu et identité contrôlée, solde lu et validé. Double protection, exécution unique, attente de 60 s, `last_error`. Après `ATTACH_FAILED` : un rapport, aucune relance |
| P0 | C9 puis C11 | chantier 1, suite sur jeton à chaque SHA présenté | ADR 0045 publiée d'abord, puis C9 (fusion de `main`, assertion C9 de la recette mise à jour sur diff approuvé). C11 ensuite ; ADR si un contrat figé change |
| P1 | Démonstrations avant tout branchement transactionnel | chantier 1 | Journal durable 1.7.3, reconstruction après redémarrage, cohérence du registre et du journal, audit des émissions réussies, recette par `HmacKeyRing.from_store` avec un port de test |
| P1 | AC1-18 | chantier 1, après C9 | Note v2 alignée sur la décision, puis le code, tests d'abord |
| P1 | Calendrier | chantier 5 | Publication du producteur après la fusion de `main` et une suite sur jeton ; amendement court de l'ADR 0046 (catégories, horizon), puis le code |
| P1 | Gardien S, compilation | chantier 1 code, chantier 6 relit et prépare la page de compilation | Aucun chargement MQL5 ; la compilation est un geste du propriétaire |
| P1 | Interface | chantier 4 | Note courte : routes de consultation et écrans mandats, risques, résultats simulés ; lecture seule, sources existantes, aucune migration |
| P1 | Laboratoire | chantier 2 | Note sur la représentation structurée de R7 ; incrément B en local, sans décision fondée sur R7 avant son adoption |
| P2 | Publications prêtes | chantier 1 | Symbole de référence (`279c85c`), mandat en vigueur, 4.19, 4.17c, dès qu'une place se libère. La 4.3 porte une migration : accord distinct |
| P2 | Persistance des références (chantier 3) | le propriétaire | Migration `0017` : accord distinct de catégorie 1 |
| P2 | Après D11 | coordination | Fiche d'installation du terminal R ; projet ADR-R-amend |
| P2 | Sauvegarde (D2) et horloge (D3) | le propriétaire | Ouvertes |

### Points d'arrêt (18/12)

- N2 et D11 sont exécutées par le propriétaire seul. Une seule exécution, sans relance automatique.
- Tout changement de version : terminal, paquet MetaTrader5, Python, Windows, Docker.
- Tout chargement d'un programme MQL5, y compris GuardianSelfTest.
- Toute migration appliquée à une base persistante. Tout nouvel accès au coffre. Toute transaction XM.
- ADR-R-amend.
- Toute divergence d'une valeur attendue : elle se signale et ne se corrige jamais pour passer un refus.

## Mise à jour du 2026-12-17 (`main` = `ec447b1`)

Les n°69 à n°103 sont fusionnées et aucune PR n'est ouverte. Décisions du propriétaire du 17/12 à 21:42 UTC : D11-GO sous
conditions, D2-CODE, PUB2-ÉTENDU, C9 et CAL-ADR (voir `docs/PROGRESS.md`). Avancement en Conçu / Développé / Intégré /
Qualifié / Opérationnel.

| Priorité | Action | Qui | État |
| --- | --- | --- | --- |
| P0 | D11 : constat préalable de la case Python | le propriétaire, A ouvert réseau coupé ; la coordination relit `[Experts]` | La lecture de la coordination est faite (`Api=0`). Le relevé du propriétaire est attendu |
| P0 | D11 : N2 si la case est grisée et décochée | le propriétaire seul | V3 sur une instance vierge, jamais authentifiée, réseau coupé, au build 6410, sans mise à jour ; puis V2 sur A seulement si V3 identifie une clé. Arrêt si aucune clé n'est trouvée, si une ligne change hors de `[Experts]`, si un changement irait vers `tradeapi_disabled = false`, ou si une instance vierge au build 6410 est impossible sans télécharger une autre version |
| P0 | D11 : fiche v3.2, puis exécution unique | la coordination, relecture du superviseur, puis le propriétaire | v3.1 plus trois changements : contrôle de `config/demo/accounts.yaml` (créé par le propriétaire, lu par aucune session), constat en tête, trois résultats distincts (rattachement, lecture du compte, solde lu). Confirmation du SHA `07b7573` et de la v3.2, puis une seule exécution, sans relance |
| P0 | C9 : ADR 0045, puis le code | chantier 1, arbre neuf depuis `main`, tests d'abord | Conçu. Six tests exigés : partiel direct ou découvert par réconciliation, PENDING, suivi du reliquat, cohérence et reprise, aucun renvoi, sorties protectrices. Si la reprise exige le 1.7.3 ou une migration : accord distinct |
| P0 | Calendrier : ADR 0046, puis le producteur | chantier 5, arbre neuf, tests d'abord | Conçu. Nouveau contrat (aucune fausse provenance), tableau de couverture, `tzdata` épinglée, liste saisie à la main, aucune récupération par le réseau, aucune lecture effective d'EURUSD |
| P1 | Publications, chantier 1 | chantier 1, sur signal de la coordination | D'abord la recette FakeBroker (`d1ab059`) et le gardien PR1 (`6f805af`, quota de 9 déjà en place). Ensuite le symbole de référence (`279c85c`), le mandat en vigueur (`e72af76`), la 4.19 (`4f0e731`), la 4.17c (`0a2ba03`), puis C9. La 4.3 (`8cff657`) porte une migration : accord distinct |
| P1 | Publications, autres chantiers | chantiers 2 et 3 | Chantier 2 : `lot2/mean-reversion-stop` (`9e115ee`), puis le branchement de la validation v2 (R1 à R8), sur note de conception. Chantier 3 : les suites de la n°75, en priorité basse |
| P1 | Gardien S | chantier 1 code, chantier 6 relit | Après la publication du gardien PR1, dans un arbre neuf. Aucun chargement MQL5 sans accord distinct ; jamais sur A |
| P1 | Interface | chantier 4 | a) /system sur `/services` et `/integrity` ; b) bandeau « horloge non qualifiée ». Plus tard : c) compte A, après D11, l'écrivain de photographie et l'autorisation de persistance ; d) résultats de simulation, après une note des chantiers 2 et 4. L'objectif du 19/12 est indicatif |
| P1 | Base SIMULATION isolée et jetable | coordination et chantier 4 | Une note seulement (où la placer, comment la remplir, comment la détruire, gestes du propriétaire), présentée avant toute création. Jamais `traderia_dev`, aucune intervention Docker |
| P2 | Classement AC1 v2 (34 critères) | coordination, préparé par le chantier 6 | À l'état de `ec447b1` |
| P2 | Obstacles au premier ordre sur R, v2 | coordination | Après D11. Ajouts : C9, borne d'âge de l'heure du serveur, terminal R, `accounts.yaml`, couverture du calendrier, journal durable 1.7.3 |
| P2 | Journal durable 1.7.3 | chantier 1 | Recréation depuis `main` à planifier. Une éventuelle migration demande un accord distinct |
| P2 | Après D11 | coordination | Fiche d'installation du terminal R ; projet ADR-R-amend (fabrique MT5 dédiée, la racine ne reçoit aucun secret en clair) |
| P2 | Sauvegarde (D2) et horloge (D3) | le propriétaire | Ouvertes |

### Points d'arrêt (17/12)

- D11 et N2 sont exécutées par le propriétaire seul. Une seule exécution, sans relance automatique.
- Tout changement de version : terminal, paquet MetaTrader5, Python, Windows, Docker.
- Tout chargement d'un programme MQL5.
- Toute migration appliquée à une base persistante. Tout nouvel accès au coffre.
- ADR-R-amend.
- Toute divergence d'une valeur attendue (compte, levier, serveur, chemin) : elle se signale et ne se corrige jamais pour passer un refus.

## Mise à jour V21-r1 (2026-12-15, vers 23:25 UTC) — prime sur les sections suivantes

`main` = `60182bd3fa990063cb9b69b47f632fdba9c729aa` : n°67 (complément D12) fusionnée à 22:23 UTC, n°68 (continuité)
à 22:41 UTC, contenus identiques aux PR ; CI 5/5 ; tête Alembic `0012`, chaîne unique ; aucune dépendance nouvelle.
Confirmation du propriétaire de 22:56 UTC (`docs/reports/2026-12-15-decisions-du-proprietaire.md`) : E1, E2, E3 (voie
A), E4 (P1 et P2 hors ligne), E5a à E5d et la conservation de `9af7a71` accordées ; **D11 accordée, exécution
suspendue** jusqu'à la qualification des protections ; D2 et D3 ouvertes.

| Priorité | Action | Qui | État |
| --- | --- | --- | --- |
| P0 | Protection contre les ordres Python (`tradeapi_disabled`) | coordination, puis le propriétaire | Build 6410 ; la case est grisée et décochée quand le trading algorithmique est coupé (`[Experts] Api=0`) ; le lanceur refuserait ; voies V1 à V3 présentées, aucune exécutée ; diagnostic `terminal_info()` borné : demande distincte, accord du propriétaire requis |
| P0 | Publications, une à la fois | chantiers, coordination | Ordre : `lot1/pr-preparation-envoi` ; H-MODELS (prioritaire) ; garde du Lab (`0013`) ; `lot1/pr-contextes`, puis `lot1/pr-service-parcours` ; journal 1.7.3 et D6 (`0014`) ; audit, indépendance, reprise n°4 et n°10 (D4) ; confidentialité (`0015`) ; import `snapshot_xm_demo` ; registre des dépenses (rang 5). La première PR verte et à jour passe |
| P0 | Créneaux PostgreSQL D14 | coordination | Garde du Lab (fait, 259 tests), confidentialité, registre des dépenses, journal (avec sauvegarde et restauration, E2) |
| P1 | D9 en code | chantier 1 | Hors ligne, tests d'abord |
| P1 | Authentification de test temporaire au lieu de `trust` | chantier 1 | Fichier de mot de passe par créneau, chemin passé par variable d'environnement ; `trust` jusqu'à la fusion |
| P1 | Droits XM restants (E6) | chantier 2 | Sept points ; réponse du support consignée hors dépôt ; aucun message à XM à la place du propriétaire |
| P2 | Sauvegarde | coordination | Plan v3.3 : chiffrement en flux éprouvé sur un dépôt synthétique, gel des écritures, worktrees et travaux non commités restaurés ; attend D2 |
| P2 | Horloge | coordination | Attend D3 |

### Feuille de route vers le premier ordre technique en démo (V21-r1, P1-6)

Un premier ordre technique ne qualifie aucune stratégie. Il prouve seulement que la chaîne d'exécution fonctionne de
bout en bout, sous contrôle, sur le compte R. Avancement en Conçu / Développé / Intégré / Qualifié / Opérationnel.

| Étape | Contenu | Où | Avancement |
| --- | --- | --- | --- |
| 1. D9 (n°6 v5.1, addendum 1, erratum 1) | Reprise signée et suspension des entrées ; cas d'acceptation « même exposition comptée deux fois » ; seuil d'alerte de deux lectures en échec | chantier 1, hors ligne | Conçu (texte accordé, E1) ; développement en cours |
| 2. Journal durable (1.7.3, D6) | Lectures durables, garde de provenance de `durable_readings` | `f50fe01`, rang 3 (`0014` réservé) | Développé ; tests PostgreSQL structurels verts ; preuves E2 (vrais rôles, sauvegarde et restauration) à ajouter |
| 3. Témoin relié et éprouvé (D7) | Témoin hors PostgreSQL relié au journal | `lot1/temoin-v3` `e633a2d`, local | Développé hors ligne ; non relié |
| 4. Gardien MQL5 | Corrections P1 et P2 (E4), partition 9 + 9, exclusivité par identité de compte | chantier 1, hors ligne ; protocole `14eead0` en revue | Conçu ; corrections en développement ; aucun chargement |
| 5. Horloge (D3) | Mesure de la dérive de Windows | plan v2 hors dépôt | Conçu ; attend D3 |
| 6. Mécanismes de reprise | Reprise n°4 et n°10 (D4), blocage durable | `lot1/reprise-n4-n10` `b8d4d33` | Développé ; publication à son rang |
| 7. Qualification du terminal | D11 (observation de A), protection Python (H-MT5-TRADEAPI-GREYED), identité, isolation | coordination et propriétaire | Conçu ; contrôles locaux faits ; **bloqué** par l'option Python grisée |
| 8. Compte R | Compte de recette dédié, distinct de A | propriétaire | Conçu |
| 9. Recette signée (protocole 1.11 v3, D8) | Un ordre technique minimal, sous mandat signé, rejoué depuis le journal | coordination et chantier 1 | Conçu ; aucun ordre autorisé |

Trace d'horodatage : les mentions « vers 21:25 UTC » de la mise à jour V20-r1 (ici et dans `docs/PROGRESS.md`) se
lisent « vers 21:21 UTC », heure du commit `7e0ca43`.

## Mise à jour V20-r1 (2026-12-15, vers 21:25 UTC)

`main` = `449887ab5ff1b6c7ee4b26c56cb8110f38ed0628`, tête Alembic `0012`, aucune PR ouverte au relevé de 21:14 UTC.

Objectifs du cycle, dans l'ordre du propriétaire : première observation effective du compte A ; intégrations déjà
autorisées ; premiers résultats PostgreSQL structurels ; confidentialité et premier solde sécurisé ; préparation de la
surveillance du marché ; journal durable et témoin ; chemin le plus court vers le premier ordre technique en démo. Le
trader A se met en service progressivement, sans attendre B et C.

| Priorité | Action | Qui | État |
| --- | --- | --- | --- |
| P0 | Première observation du compte A (D11, option A) | le propriétaire, accompagné par la coordination | Accordée ; terminal portable et `config/demo/accounts.yaml` à préparer par le propriétaire ; une exécution, 5 minutes au plus ; puis `xm-facts.md` par une PR de documentation |
| P0 | Complément de preuve D12 | chantier 4 | PR ciblée (tests seuls) ; dix cas nouveaux exécutés sur `tia-pg-structure` puis en CI |
| P0 | Tests PostgreSQL structurels (D14) | coordination (créneaux) | Registre des dépenses, garde du Lab, journal des lectures |
| P1 | File de publication | chantiers 1, 2, 4 | `lot1/pr-preparation-envoi`, garde du Lab (`0013`), `lot1/pr-contextes`, `lot1/pr-service-parcours`, audit, indépendance, `lot1/reprise-n4-n10` (D4), confidentialité |
| P1 | Erratum ciblé du n°6 (D9) | chantier 1 | Cinq points ; à présenter ; aucun code normatif avant l'accord |
| P1 | Premier solde sécurisé | chantiers 1 (lecture) et 4 (conservation, affichage) | Code hors ligne ; toute lecture réelle demande une autorisation de catégorie 3 |
| P1 | Données XM pour le laboratoire | chantiers 1 (lecture, collecte) et 2 (import `snapshot_xm_demo`, note des droits) | Code hors ligne, EURUSD d'abord ; chaque collecte effective : demande de catégorie 3 |
| P2 | Sauvegarde (V13-f) | coordination | Plan v3.2 : restauration depuis le seul support externe ; attend D2 |
| P2 | Mesure de l'horloge de Windows | coordination | Attend D3 |

Interdits rappelés : aucun push d'un SHA non accordé ; aucune suppression (moratoire, `gc.auto 0`) ; aucune référence
de conservation poussée ; aucune connexion à un compte, aucun `order_check`, aucun ordre ; Docker : seulement
`tia-pg-structure` ; budget d'API 0 USD ; réel verrouillé.

## Point d'arrêt : décisions du propriétaire

Rien n'avance sur `main` sans lui. La coordination ne fusionne rien. `main` de référence :
`b5e3ca27d5c67cfdb151c994fe062bcf88722c9a` (tête Alembic `0011`). V17-a, b, c, d, f, g, i, j, k et l sont accordées (« Oui » du
2026-12-15 15:12 UTC, lecture confirmée à 15:46 UTC). Confirmation V19 (17:32 UTC) : D1, D4, D5, D6, D7 et D8 accordées ;
D9 attend un addendum ciblé ; D10 fermée ; D2 (support de sauvegarde) et D3 (créneau de l'horloge) à préciser par le
propriétaire ; D11, D12 et D13 présentées.

### Ordre recommandé des fusions (V19-r1, état réel de GitHub)

1. **n°59** (rang 1, `0012`) dès que sa CI sur `67dfbe2` est verte et, si le propriétaire l'accorde, le complément de
   preuve D12 ; sinon **n°58** si elle est prête avant. Une PR rouge ne bloque pas les autres.
2. L'autre des deux, actualisée (quatre éléments).
3. **n°64** (continuité) en dernier.
4. Ensuite la file V17-f (chantier 1, une PR à la fois, en commençant par `lot1/pr-registre`), puis la configuration
   des débits `b8d4d33` (D4) après l'indépendance `a0aee77`.

Après chaque fusion, la suivante s'actualise : même patch-id, diff final relu, dépendances, contrôles verts.

### Décisions ouvertes (V19-r1)

| Ligne | Objet | Catégorie |
| --- | --- | --- |
| D2 | Support, jour et heure de la sauvegarde (V13-f accordée) | 2 |
| D3 | Créneau de la mesure de l'horloge de Windows | 2 |
| D9 | n°6 v5.1, sur la base de son addendum ciblé | texte |
| D11 | Première observation du compte A | 3 |
| D12 | Push du complément de preuve de la n°59 | 2 |
| D13 | Trois références de conservation de plus (commits cités par un seul reflog) | 2 |

Le tableau ci-dessous garde l'état V18-r2 des lignes V17 ; les lignes V17-a (n°63) et le n°11 (n°65) sont fusionnées.

| Catégorie | Objet | Branche, SHA | État |
| --- | --- | --- | --- |
| P0, 2 | Sauvegarde chiffrée (V13-f, accordée) | plan v2 prêt | **Le propriétaire désigne et branche le support (V17-e)** et saisit lui-même la phrase de passe ; essai de restauration ensuite |
| P0, 2 | Références de conservation des 110 sommets et `gc.auto 0` (V17-d) | annexe de l'incident | **Fait** le 2026-12-15 à 16:08 UTC : `gc.auto 0`, 110 références vérifiées, locales. Ouvert : `maintenance.auto false` (non décidé) |
| P0, 2 | Identité du processus du terminal (V17-a) | `lot1/observation-identite-terminal` `a934d8d6e589531caa8e98fdbbc7d84fbe1d682f` | Accordée ; publication en brouillon par le chantier 1 |
| 3 | Première lecture du compte A | après la fusion de V17-a et 5/5 sur `main` | Demande de feu vert à compléter : SHA de `main`, commande, critères d'arrêt, limites de la protection par PID et heure de démarrage |
| 2 | PR n°59 : push jusqu'à `f1dd79b` (V17-b, accordée) | `f1dd79bff3c4876d72feaf3382bfbd20a88f1342` | Rang 1 (`0012`) ; les 22 tests PostgreSQL touchés doivent passer en CI |
| 2 | PR n°58 : push jusqu'à `2d817e5` et clé gardée en mémoire (V17-c, accordée) | `2d817e5279ac6e22988cd4ca8e573bf00dcb6623` | Onze propriétés ; colonne CI à remplir après le push |
| 2 | File de publication (V17-f, accordée), une à la fois | n°11 `8fa8568852255e5898927da400c7d873c81f3d51` ; `5a9029b153b41e180364e8ccb6f76e5270ed84fc`, `48c5f21db920d27842590ba3dc911f0b9393893c`, `affb7867895a28678e18fce577187fa971850cc2`, `098d690d4cc3e476aeea58ee0a79a4c950b9340b` ; audit `caa0d931c2de44928a5472820daccd3f6aa5641b` ; indépendance `a0aee7765846a06760d88c0642f27a2946ac1764` | Chacune après fusion de `main`, gitleaks et les quatre éléments |
| 2 | Confidentialité des cinq tables (V17-g, accordée) | textes v2 du chantier 4 | Code hors ligne, rang 3, sans changer de contrat signé |
| 2 | Mesure de l'horloge de Windows (V17-h, accordée en principe) | plan v2 prêt | 70 min avec une sortie de veille ; NTP en lecture ; rien ne se lance avant l'heure donnée par le propriétaire |
| — | Pertes brutes réalisées en phase de démo (V17-i, accordée) | n°6 v5 § 3.7 | Aucun montant fixé |
| — | Quatrième compte de démo pour la recette (V17-j, principe accordé) | protocole de recette v3 | Le propriétaire le crée lui-même le moment venu |
| 2 | Rôle d'écriture du registre des dépenses d'IA (V17-k, accordée) | pile n°7 du chantier 3 | Option B avec l'interface C ; code hors ligne seulement |
| 1 | Continuité de Principal (V17-l, accordée) | `coord/continuite-v16` | Documentation seule |
| Textes | n°6 v5, blocage durable v2, politique de débits v2 (configuration `b8d4d3356d610e9bcba646f7298bdb42fae76b5e`), note du témoin v3, complément du n°11 v2, protocole de recette v3 | chantier 1 | Fiches de décision d'une page déposées pour les trois premiers ; aucune décision obligatoire aujourd'hui |

## Développements parallèles (hors ligne, sans attendre)

| Chantier | Travail | Notes |
| --- | --- | --- |
| 1 | Branches locales des n°4 et n°10, n°5, n°3 partie (a) (en attente de `lot1/pr-service-parcours`) et journal durable 1.7.3 ; aucune nouvelle branche hors des tâches V17 | Rien de branché sur un terminal |
| 2 | Corrections du laboratoire ; familles, qualité des données, version du moteur 1.3.0 avant toute expérience persistante | Numéro de migration à l'atterrissage |
| 3 | Pile n°7 complète en local ; tests de non-connexion ; lecture paresseuse du coffre (proposée, catégorie 2) | Clés éphémères dans les tests seulement ; aucun appel, aucune clé réelle |
| 4 | PR n°59 ; conception texte de la confidentialité des cinq tables | Code après V17-g |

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
