# Avancement du projet

À lire en premier à chaque session (voir `CLAUDE.md`, « Continuité entre sessions »). **Mis à jour le 2026-12-25**
(`main` = `eafa1b3` ; la section « Mise à jour du 2026-12-25 » prime sur les suivantes). Les sections
« Jalons » et suivantes gardent l'historique ; l'état courant est ici. L'état de chaque chantier est dans
`docs/chantiers/etat-chantier-N.md`.

## Mise à jour du 2026-12-25 (`main` = `eafa1b3`) — prime sur les sections suivantes

| Élément | État |
| --- | --- |
| Plateforme supervisée | **Déclarée fonctionnelle et acceptée par le propriétaire le 24/12**, avec douze réserves. Elle observe le compte de démo A en lecture seule et fait tourner la chaîne complète en simulation, sous surveillance. **Elle ne passe aucun ordre sur XM** |
| `main` | `eafa1b3`. PR fusionnées depuis `7614e82` : n°204, 208, 205, 212, 223, 218, 217, 215, 213, 214, 224, 227 (avec 222, 225 et 226), 228, 229, 216, 211, 210, 219, 221, 220, 206, 233 et 230. Tête Alembic : **0020** |
| Observation de A | Une séance de quatre passages sur quatre, faite à la version `7614e82`. La fraîcheur des rapports à l'écran n'est pas prouvée |
| Sessions simulées (`SIMULATED`) | `sim-s01` et `sim-s02` finies normalement, à la version `437a9e8b`. L'écran et la base concordent. Aucun résultat n'est une performance |
| DEV-SIM | Révision **0020**, montée le 24/12. Sa copie a été restaurée avec succès à l'essai le 25/12. La base du propriétaire reste en 0016, jamais migrée |
| HISTO-XM | Lecture faite le 23/12. Import non fait : il attend un contrôle à blanc conforme et la confirmation du propriétaire |
| Service XM et sa boucle | Développés sur des branches, essayés sur faux courtier seulement. **Aucun n'a tourné sur XM** |
| Sauvegarde D2 | Quotidienne. Celle du 24/12 couvre toutes les branches locales. Le moratoire sur les worktrees est maintenu |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucun `order_check` |

### Décisions du propriétaire des 24 et 25/12

- **Essais déjà enregistrés** : tout changement demande son accord avant le commit, sur toutes les branches, locales
  comprises.
- **Journal des modifications** : une PR n'écrit plus dans `CHANGELOG.md`. Elle ajoute une fiche dans
  `docs/changelog.d/`, reportée ensuite dans le journal par une PR de continuité.
- **Alertes** : les entrées se ferment après 10 minutes sans aucun canal d'alerte. Les fermetures et les stops ne
  l'attendent jamais.
- **Sorties** : le programme ne retarde aucune sortie protectrice tant que la base répond. Base coupée, le stop du
  courtier protège.
- **Jours scellés** : aucune ouverture d'une période réservée sans une présentation de ce que cela change pour chaque
  stratégie.
- **Fusions** : elles restent manuelles, faites par le propriétaire.

### Anomalies ouvertes (25/12)

- **Une fermeture par stop ne laisse aucune ligne au journal du service**, et l'écran n'en donne pas la cause. À
  corriger avant le premier ordre XM.
- **La boucle d'observation de A dépend encore de sa fenêtre** : un clic peut la retenir.
- **La CI ne peut parfois pas télécharger l'image PostgreSQL**, avant tout essai (`Data limit exceeded`). Le correctif
  est en brouillon (n°239).
- Une fermeture refusée parce que la position vient de l'être retient les entrées du compte. Règle décidée (ADR 0048,
  amendement 2), code à écrire.

## Mise à jour du 2026-12-23 au soir (`main` = `7614e82`)

| Élément | État |
| --- | --- |
| Cible | **24 décembre** : déclarer la première plateforme en service dès que cinq constats sont faits. M1 : une séance de quatre passages sur A, lue à l'écran. M2 : une session simulée finie normalement. M3 : l'écran et la base concordent. M4 : démarrage et arrêt. M5 : environnements séparés. M2, M3 et M4 sont atteints avec `sim-s01` et refaits avec `sim-s02` ; M1 et M5 restent à constater |
| `main` | `7614e82`. PR fusionnées depuis `212203e` : n°195, 199, 200, 201, 202 et 203. Tête Alembic : **0019**. Aucune PR ouverte au moment de cette mise à jour |
| Version de l'essai | `437a9e8b`, dossier séparé et figé. Depuis, `main` n'a changé ni son chemin, ni les migrations |
| Session `sim-s01` (23/12, `SIMULATED`) | **Réussie**, de 12:49 à 17:21 UTC, fin ordinaire. Achat de 16:00 non exécuté : le service était arrêté par une sélection dans sa fenêtre (voir plus bas). Achats de 16:45 et 17:00 exécutés, celui de 17:15 refusé par la limite de positions. À la fin : aucune position, aucun ordre, aucune issue inconnue. L'écran et la base concordent sur quinze contrôles. Prix inventés : aucun gain ni perte n'y mesure la stratégie |
| DEV-SIM | Révision **0019**, montée le 22/12. La base du propriétaire reste en 0016, jamais migrée |
| HISTO-XM | **Lecture faite le 23/12**, une seule fois (`XM_DEMO`) : 99 999 barres M15 et 99 999 barres M1 d'`EURUSD#`. Aucune barre lue, affichée ni copiée par une session. Import non fait : il attend un contrôle à blanc conforme et la confirmation du propriétaire |
| Observation de A | Lanceur corrigé (n°203). **Constat H-OBS-1 fait le 23/12** dans un dossier neuf, à `7614e82`, sans MT5 : tout conforme. Aucune séance encore lancée |
| Lancement sans blocage d'écran | Le service écrit dans un fichier, lu par une autre fenêtre. Essayé à la main le 23/12 : attente la plus longue de 27,8 s avec l'ancienne forme, de 1,0 s avec la nouvelle. Le vrai service n'a jamais tourné plusieurs heures ainsi. Le correctif du code est en cours |
| Comptes B et C | Aucune lecture. Première lecture de B acceptée dans son principe |
| Sauvegarde D2 | **Première sauvegarde faite et relue le 22/12**, puis tâche quotidienne. Le dépôt y a été restauré à l'essai ; aucune copie de base ne l'a encore été. Le moratoire sur les worktrees est maintenu |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucun `order_check` |

**Correction.** La mise à jour du 22/12 disait le constat H-OBS-1 « fait ». Il ne l'était pas : le contrôle refusait
alors une ligne de l'interpréteur (corrigé par la n°203). Il est fait depuis le 23/12.

### Décisions du propriétaire du 23/12

- **Rythme** : les dates sont des échéances maximales. Une tâche dont les prérequis sont réunis commence sans attendre.
  Les confirmations du jour, les mandats datés et les réservations du poste restent obligatoires.
- **Fusions** : aucune des branches en attente n'est requise pour la simulation supervisée. Chacune devient obligatoire
  à un niveau précis : exploitation continue, premier ordre sur R, trading autonome sur A, B et C.
- **Coupure totale de la base, en simulation** : le service s'arrête et rien n'est écrit. Le démarrage suivant attend
  le constat de fin, puis un mandat signé. L'écran montre ces positions comme perdues, jamais comme fermées.
- **Admission des stratégies** : ni résultat simulé, ni coût insuffisamment justifié ; porte 2 effective ; pas de
  passage direct de `DRAFT` à `DEMO_ADMITTED` ; une preuve invalidée bloque les entrées, jamais les sorties. Texte en
  relecture.
- **Migrations** : permises sur les bases jetables de la CI. Toute base persistante, DEV-SIM comprise, demande un
  accord distinct.
- **Coûts XM** : voie exploratoire à coûts « déclarés, non mesurés », avec plusieurs hypothèses. Elle n'admet aucune
  stratégie.
- **Fournisseur d'IA** : préparation sans clé, sans appel et sans dépense. Aucune donnée de marché XM n'est envoyée à
  un modèle.
- **Essais de démo** : chacun demande un accord distinct.

### Anomalies ouvertes (23/12 au soir)

- **Le service attend sa console.** Une sélection dans sa fenêtre l'a arrêté 59 secondes le 23/12, et une demande
  d'achat n'a pas été exécutée. Parade : la nouvelle forme de lancement. Correctif du code obligatoire avant tout
  service de trading XM.
- **Le motif exact d'un refus avant l'envoi n'est écrit nulle part.** Même correctif.
- **Deux fermetures de `sim-s01`, bien exécutées, restent notées comme dues** dans le carnet des sorties. Sans effet
  sur `sim-s02`, d'après la lecture du code.
- **Trois libellés du résumé d'un ordre sont trompeurs** à l'écran « Simulation ». La carte détaillée dit juste.
  Correctif prêt.
- Ordre d'ouverture en attente non annulé à l'arrêt du service simulé : toujours ouvert.

### À régler avant le premier ordre en démo XM

Rien de cette liste ne concerne la simulation.

1. Chaque position a un stop confirmé par le courtier, jamais seulement demandé.
2. Une alerte de coupure parvient réellement au propriétaire.
3. Une coupure longue a sa propre règle, par exemple la fermeture par le gardien, après sa qualification.
4. Après une coupure, le service relit les positions chez XM et traite les fermetures dues avant toute entrée, sans
   doublon.
5. Une première liste de positions vide après la connexion n'est pas prise pour une absence de position.
6. Les semaines qui finissent un jeudi, dont celles des 24 et 31 décembre, les jours fériés et l'heure de la clôture du
   vendredi.
7. L'heure du serveur : une heure refusée ne bloque aucune fermeture ; l'écart se mesure pendant que le service tourne
   ; un compte XM déclaré en UTC est refusé au démarrage, avec la vraie raison.
8. Le changement de nom d'un serveur XM ne perd ni le rattachement du compte, ni ses anciennes transactions.
9. Les transactions d'un compte XM sont enregistrées. Le commentaire et le numéro de programme sont gardés par XM.
10. Une fermeture exécutée ne reste pas « due » pour toujours.
11. Le service n'attend jamais sa console, et le motif exact d'un refus est gardé.
12. La règle du pire prix refuse toute entrée « au marché » : décision à prendre après la lecture du compte R.
13. Les dix preuves exigées avant le premier ordre sur R sont closes, et le gardien est qualifié.

## Mise à jour du 2026-12-22 à 21:17 UTC (`main` = `212203e`)

| Élément | État |
| --- | --- |
| Cible | **24 décembre** au lieu du 26 : plateforme d'observation et de simulation, avec son interface. Trois preuves : observation de A lue à l'écran ; session simulée du 24/12 visible à l'écran ; démarrage, arrêt et reprise prouvés par une répétition le 23/12, au même SHA. Aucune qualification du trading XM n'en est un préalable |
| `main` | `212203e`, six contrôles verts sur le même contenu avant la fusion. Quinze PR fusionnées par le propriétaire depuis `336afa2` (liste ci-dessous). Tête Alembic : **0019** |
| Service de contrôle simulé | **Sur `main`** (n°192, ADR 0054) : `traderia-runtime start`, `stop` et `constate`, contrôles, passerelle et FakeBroker sur DEV-SIM. Éprouvé en mémoire et sur le PostgreSQL de la CI. Jamais lancé sur DEV-SIM |
| Producteur de stratégie | Démarre désormais : la série journalière est livrée (n°184), le compte vient du fichier de session (n°189) |
| Interface en simulation | API de lecture sur 8766 (n°186) et écran des sessions (n°190). Décisions, positions, exécutions et refus : écrans et sept vues sur `main` (n°197, migration 0019) ; visibles une fois DEV-SIM montée en 0019 |
| DEV-SIM | Révision 0018, à monter en 0019 le 23/12 après le gel, avec l'accord du jour : sinon le service et l'API de simulation refusent de démarrer. Pré-vol fait le 22/12, API et interface démarrées sans session. Aucun service n'y a tourné. La base du propriétaire reste en 0016, jamais migrée |
| Sessions simulées | `sim-s01` : répétition du 23/12. `sim-s02` : essai du 24/12. `sim-s03` : repli du 25/12. `sim-s04` : réserve. Leurs quatre fichiers sont sur `main` (les deux derniers par la n°194). Mandats `sim-s01` et `sim-s02` signés, non enregistrés |
| HISTO-XM | Lanceur sur `main` (n°185), contrôles d'import C1 à C7 et adaptateur 1.3.0 (n°191). Lecture visée le 23/12 à 08:50 UTC, sur confirmation du jour. Aucun historique XM lu ni importé. Le fichier de licence est écrit par le propriétaire ; l'import attend une lecture conforme, un contrôle à blanc conforme et sa confirmation |
| Observation de A | Code complet, jamais lancée en boucle. Première séance courte visée le 23/12 de 09:45 à 11:30 UTC. Constat H-OBS-1 fait. Restent : réouverture de A et confirmation du jour |
| Comptes B et C | Lanceur par compte sur `main` (n°196). Aucune installation ni lecture |
| Coûts XM | Fiche des coûts mesurés et spread de référence (n°193). Rien n'est mesuré sur XM : aucun backtest sur barres XM n'est possible avant des coûts signés |
| Gardien MQL5 | Compilation d'essai faite le 22/12 : 0 erreur, 0 avertissement. **Ce n'est pas une qualification** : il n'est ni chargé, ni exécuté |
| Sauvegarde D2 | Procédure et inventaire prêts, non faite. Prévue après l'essai ; clé et support à donner par le propriétaire. Moratoire sur les worktrees maintenu |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucun `order_check` |

La règle permanente sur le compte réel du propriétaire, énoncée plus bas, ne change pas.

### PR fusionnées depuis `336afa2` (22/12)

n°185 (lanceur HISTO-XM), n°184 (journée D1), n°188 (boucle du service simulé), n°186 (API de simulation), n°183
(continuité), n°187 (expositions par sous-jacent), n°189 (compte de session), n°190 (écran des sessions), n°191
(contrôles d'import), n°192 (service simulé), n°193 (coûts mesurés), n°194 (sessions `sim-s03` et `sim-s04`, correctif du
contrôle d'intégrité), n°198 (décisions refusées), n°197 (vues et écrans de la simulation), n°196 (lanceur de B et C).

### Décisions du propriétaire du 22/12, après 00:30

- **Service simulé** : les conditions de son ADR sont acceptées. Le gardien n'y est pas demandé, avec le FakeBroker sur
  DEV-SIM seulement. L'arrêt normal ferme les positions et attend 300 secondes au plus ; la fin et le rapport listent
  toutes les limites touchées, même levées depuis. Rien ne change pour les comptes XM.
- **À 15:54, accord de principe** : expositions comparées par instrument canonique ; simple avertissement entre comptes
  de démo indépendants, sans affaiblir les protections de chaque compte ; risque consolidé affiché en démo, plafonds
  maintenus ; migration de la preuve d'audit et migration des vues, en CI et sur DEV-SIM seulement ; montants simulés
  affichés ; répétition le 23/12, essai le 24/12, lecture HISTO-XM le 23/12 ; sauvegarde D2 prioritaire.
- **À 16:46 et 17:04** : tout changement d'un test existant est soumis au propriétaire, sur son diff exact.
- **À 16:52** : aucune session n'affiche, ne lit ni ne copie les barres XM brutes ; contrôles, empreintes et agrégats
  seulement.
- **À 17:10** : l'import peut suivre la lecture le même jour, sous les conditions ci-dessus.
- La garde commune entre processus reste un préalable à l'ouverture simultanée de plusieurs comptes XM de démo.
- Un accord de principe ne remplace ni une confirmation du jour, ni une signature.

### Anomalies ouvertes (22/12, 21:17)

- Corrigés ce jour : décisions refusées non enregistrées (n°198) ; contrôle d'intégrité qui refusait toute intention
  simulée sur DEV-SIM (n°194).
- **Un calcul interrompu par Ctrl+C reste ouvert au registre** du laboratoire. Correctif prêt en local, à fusionner avant
  tout backtest sur barres XM.
- **Ordre d'ouverture en attente non annulé à l'arrêt** du service simulé. Il refuse donc toute intention qui n'est pas
  au marché. Annulation prévue après l'essai.
- Celles de la section suivante restent ouvertes, sauf la série D1 (livrée, n°184) et la reconnaissance d'un même
  instrument sous plusieurs noms (n°187).

## Mise à jour du 2026-12-22 à 02:34 UTC (`main` = `336afa2`)

| Élément | État |
| --- | --- |
| Cible | **26 décembre** : première plateforme en observation et en simulation, avec une interface exploitable. Le marché est fermé ce samedi : démarrage technique, consultation des observations et démonstration par rejeu dans les bancs existants. **28 décembre** : première séance continue pendant une journée ouvrée. Point de contrôle le 23 décembre vers 18:00 UTC |
| `main` | `336afa2`. Dix-sept PR fusionnées par le propriétaire depuis `b1b27ac` (liste ci-dessous). Les trois dernières, n°180, n°181 et n°182, avaient six contrôles verts sur leur tête. Aucune PR ouverte. Tête Alembic : **0018** (journal des commandes, n°175), appliquée en CI et sur DEV-SIM seulement |
| Terminal A | **D12 exécutée une seule fois le 21/12 à 20:01 UTC** par le propriétaire, sans relance (`XM_DEMO`). Serveur à UTC+2 ce jour-là, mesure datée et non constante. `EURUSD` y est désactivé à la négociation ; `EURUSD#` est affiché en « Accès complet » (constat visuel du propriétaire, à confirmer par la première lecture). Détail : `docs/runbook/xm-facts.md` |
| Observation périodique de A | Code complet sur `main`, verrou exclusif des lectures MT5 compris (n°172). Jamais lancée. Restent : réouverture de A avec ses protections, constat H-OBS-1, arbre de lancement, confirmation du propriétaire |
| HISTO-XM | Conception arrêtée, code en cours. Lecture visée le 23/12, sur confirmation du propriétaire. Aucun historique XM lu ni importé |
| Base de simulation (DEV-SIM) | Révision 0018. Vide : aucun service n'y a tourné. La base du propriétaire (révision 0016) n'est ni migrée ni utilisée |
| Service de contrôle | Sur `main` : lectures de positions vers le carnet des sorties (n°169), signataire des sorties (n°171), journal durable des commandes (n°175), passerelle d'un compte fermée quand son journal n'est pas sûr (n°181). Aucun point d'entrée `traderia-runtime` : la composition du service en simulation est en développement |
| Producteur de stratégie | `traderia-strategy-sim` sur `main` (n°176, n°180), en simulation seulement. **Il refuse de démarrer** : il lui manque la série journalière (D1) |
| Exécution de bout en bout | Première trace conservée, dans les bancs FakeBroker (n°178) : `tests/fixtures/end_to_end/resume.md`. `SIMULATED`, sur des prix inventés : elle montre que le circuit fonctionne, pas qu'il rapporte |
| Laboratoire | Évaluation des critères de la porte 2 (n°168), fichiers compagnons dans l'empreinte d'un jeu (n°177, ADR 0053). Aucun résultat sur données représentatives |
| Interface | Écrans Simulation, Résultats exploratoires et Incidents (n°174), sans source branchée : ils affichent « non déployée ». API de simulation sur le port 8766 en développement |
| Comptes B et C | Fiches d'installation, procédure de première lecture et lanceur par compte écrits, non publiés. Aucune lecture |
| Gardien MQL5 | Chargé sur aucun terminal, jamais compilé. Compilation d'essai isolée autorisée, pas encore faite |
| Sauvegarde D2 | Non faite. Prioritaire ; le propriétaire donnera le support et le créneau. Moratoire sur les worktrees maintenu |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucun `order_check` |

**Règle permanente : le compte réel du propriétaire n'est rattaché à rien dans ce projet.** Aucun fichier ne le décrit,
aucun programme ne s'y connecte. Avant chaque séance sur un terminal du projet, le propriétaire constate que ce terminal
affiche le compte de démo attendu et que le compte réel ne figure pas dans sa liste de comptes ; sinon, rien n'est
lancé.

### PR fusionnées depuis `b1b27ac`

- **21/12** : n°166 (ADR 0039, 0049 à 0053 et amendement 1 de l'ADR 0044), n°169 (lectures de positions), n°172
  (verrou des lectures MT5), n°170 (fraîcheur de la tendance journalière, test), n°167 (continuité), n°171 (signataire
  des sorties), n°175 (journal des commandes, migration 0018), n°176 (producteur en simulation), n°174 (écrans, phase
  1), n°168 (porte 2), n°178 (trace de bout en bout), n°177 (fichiers compagnons), n°173 (exemple de l'entrée
  `xm-demo-r`), n°179 (constats de D12).
- **22/12** : n°180 (marché simulé rejoué à l'heure réelle, refus d'un démarrage incomplet), n°181 (passerelle d'un
  compte), n°182 (banc PowerShell : un PID fictif ne se confond plus avec un PID réel ; tests seulement).

### Décision du propriétaire du 21/12 à 20:08

Pour `xm-demo-a`, les heures MT5 sont en heure du serveur XM. L'écart de +2 h est une mesure, jamais une constante du
code. La valeur brute est gardée ; un changement d'écart n'est accepté qu'après deux mesures concordantes. L'historique
n'est pas converti avec cette seule mesure. B, C et R restent à mesurer séparément.

### Décisions du propriétaire du 22/12 à 00:30

1. **HISTO-XM** lit aussi 25 caractéristiques d'`EURUSD#` et l'heure de sa cotation, sans nouvelle lecture D12. La
   lecture elle-même reste soumise à sa confirmation.
2. **Comptes simulés `sim-*`** : réservés à DEV-SIM, avec une base `SIMULATION` et le FakeBroker. Le mandat signé couvre
   l'identité de la session et sa nature simulée. Les pertes et résultats des anciennes sessions sont conservés.
3. **Un mandat signé par session simulée**, plusieurs pouvant l'être à l'avance. Nouvelle décision après une limite
   atteinte, un arrêt d'urgence ou une fin non constatée.
4. **Statut réservé à la simulation** : aucune admission d'une stratégie sur XM, exigences statistiques inchangées.
5. **Clé éphémère** aléatoire, en mémoire, jamais journalisée. Les preuves de vérification et les empreintes des
   commandes sont conservées. Aucune ancienne commande n'est renvoyée après un redémarrage.
6. **Journée D1** explicitement déclarée, avec vérification de l'agrégation M15, des changements d'heure et de l'absence
   de données futures.
7. **Migration 0019** (vue du registre) en CI et sur DEV-SIM exclusivement. Les autres migrations sont présentées à
   part.
8. **Compilation d'essai** du gardien, isolée, tous les terminaux MT5 fermés. Aucun chargement, aucun terminal lancé,
   aucun ordre.
9. **Sauvegarde D2** prioritaire ; support et créneau à venir.

Le même texte demande de comparer, avant tout trading simultané sur plusieurs comptes de démo, les expositions par
instrument canonique (`fx:EUR/USD`) et non par nom MT5. Il admet une voie exploratoire à coûts provisoires, séparée de
la qualification : un coût déclaré n'est jamais présenté comme mesuré, et un swap inconnu n'est jamais nul. Aucune de
ces décisions n'autorise un ordre, une dépense, une connexion nouvelle ni une migration de la base du propriétaire.

### Anomalies ouvertes (22/12, 02:34)

- **Heure du serveur** : le code n'applique pas encore la convention décidée pour `xm-demo-a`. À corriger avant tout
  ordre : fermeture du vendredi et âge des prix en dépendent.
- **Série D1 absente** : le producteur en simulation ne démarre pas.
- **Coûts XM non mesurés** : marge, commission, plancher de spread, minute des swaps. Aucun backtest `XM_DEMO` sans eux.
- **Barres XM** : aucun walk-forward ni exploration avant la reconnaissance d'un même instrument sous plusieurs noms.
- **Arrêt d'urgence en base** : `tia.kill_switch_states` et `tia.kill_switch_commands` n'ont toujours aucun écrivain
  dans `src`.
- **Verrou des lectures MT5** : il vaut pour une seule session Windows.
- **Droits de `tia_ui`** au niveau du schéma `public` et de la base : toujours à vérifier sur la base du propriétaire.
- **Docstrings de la n°161** : elles portent des noms de plans internes ; correction de documentation à faire.
- **Avertissement « outdated server build »** sur A et **-10005** hors ligne : constatés, sans conclusion.
- Les hypothèses non vérifiées restent dans `docs/runbook/xm-facts.md`.

## Mise à jour du 2026-12-21 à 12:35 UTC (`main` = `b1b27ac`)

| Élément | État |
| --- | --- |
| Cible | Première plateforme en observation et en simulation, avec une interface exploitable, le 26 décembre au plus tard dans la mesure du réalisable. Point de contrôle le 23 décembre vers 18:00 UTC. Repli si le service complet manque : une première exécution de bout en bout dans les bancs de simulation existants, sans chemin concurrent de production |
| `main` | `b1b27ac`, CI verte. Fusionnées par le propriétaire depuis `f111a19` : n°147 et n°149 à n°165 (liste ci-dessous). Tête Alembic : **0017** (journal des sorties, n°158), testée en CI seulement |
| Terminal A | D11 reste la seule lecture XM réussie. **D12** (lecture unique des caractéristiques d'EURUSD et des heures du serveur) : code sur `main` (n°157), fiche v1.5 et SHA `730dad9` approuvés ; créneau à confirmer par le propriétaire. Aucune exécution à ce jour |
| Observation périodique de A | Boucle, lanceur et écran sur `main` (n°153, n°155, n°156, n°159). Principe du lancement approuvé. Il attend D12, le constat H-OBS-1, la fusion du verrou exclusif des lectures MT5 et la confirmation du propriétaire. Jamais lancée |
| Base de simulation (DEV-SIM) | **Créée le 21/12** : PostgreSQL 16 dans un conteneur distinct, `127.0.0.1:5436`, base `traderia_sim`, type `SIMULATION`, révision 0017, aucun mot de passe ni accès au coffre, connexions ouvertes à `tia_control`, `tia_exec`, `tia_strategy` et `tia_ui` seulement. Elle est vide : aucun service n'y a tourné. La base du propriétaire (révision 0016) n'est ni migrée ni utilisée |
| Service de contrôle | Racine `traderia.runtime` : lecteurs des faits de contrôle et du registre sur `main` (n°161) ; contrôle d'entrée du gardien éprouvé sur les bancs FakeBroker (n°164). En local : lectures de positions vers le carnet des sorties, signataire des sorties, audit des émissions. En développement : journal durable des commandes (migration 0018) |
| Laboratoire | Importateur commun et voie HISTO-XM avec garde H1 (n°162), générateur simulé 1.1.0 (n°163) sur `main`. Aucun historique XM importé. Aucun résultat sur données représentatives |
| Interface | Écran « Comptes et verrous » (n°160) et arrêt d'urgence affiché « Non déployée » sans état (n°165) sur `main`. Écrans Simulation, Résultats exploratoires et Incidents : en local |
| Gardien MQL5 | Chargé sur aucun terminal, jamais compilé. Protocole 2 approuvé ; version 0.3.0 en développement |
| Sauvegarde D2 | Non faite. Principe approuvé ; le propriétaire précisera le support et le créneau. Moratoire sur les worktrees maintenu |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucun `order_check` |

### PR fusionnées depuis `f111a19`

- **20/12** : n°147 (continuité), n°150 (démarrer l'interface sur une base antérieure à la 0012), n°149 (le registre
  compte encore sous un mandat expiré, les entrées restent refusées), n°151 (lanceur D11 tel qu'exécuté), n°152 (un
  objectif n'est exécuté qu'un pas au-delà), n°153 (observation périodique dans `/system`), n°154 (ADR 0046,
  amendement 1), n°155 (boucle d'observation du compte A, code seul), n°156 (corrections de la série d'observation),
  n°157 (D12, code seul).
- **21/12** : n°158 (journal durable des sorties, migration 0017), n°159 (corrections avant tout lancement de la
  boucle), n°162, n°160, n°161, n°164, n°163 et n°165 (voir le tableau).

### Décisions du propriétaire du 21/12 (11:35)

- **D12** : OUI à la fiche v1.5 et au SHA `730dad9b9c3fa92bfe2f64513f46f2ab783ce66e` ; créneau le 21/12 au soir ou le
  22/12. **Boucle A** : OUI au principe.
- **Journal des commandes et migration 0018** : OUI. Trois tentatives d'écriture idempotentes, 60 secondes entre deux
  alertes d'horloge, entrées bloquées tant qu'une commande échue n'est pas soldée. Le seuil de 2 secondes se confirme
  après D3. Une nouvelle tentative d'écriture ne renvoie jamais un ordre au courtier.
- **ADR approuvées** : plan de phase (0049), pire prix (0050), protocole 2 du gardien (0051), fermetures Python sous
  l'arrêt d'urgence (0052), fichiers compagnons avec l'option B (0053), amendement 1 de l'ADR 0044. Leur dépôt est la
  PR n°166 ; le code vient ensuite. 20 points et 0,1 % sont provisoires, à mesurer en démo.
- **CI** : pour une PR ordinaire, la suite complète locale n'est plus obligatoire avant un brouillon. Les tests ciblés,
  les tests de panne concernés et les autres contrôles le restent. Une migration ou un changement sous `mt5/` garde la
  suite complète locale. Les PR indépendantes se publient en parallèle, deux au plus par chantier.
- **Audit** : l'ouverture dont l'audit échoue reste bloquée, y compris après un redémarrage. **Sorties** : aucun renvoi
  aveugle d'une fermeture, aucune position inverse.
- **B et C** : fiches d'installation et procédures de première lecture à préparer ; aucune connexion nouvelle sans
  confirmation.
- Aucune de ces décisions n'autorise un ordre, une dépense, une migration de la base du propriétaire ni une connexion
  extérieure nouvelle.

### Anomalies ouvertes (21/12, 12:35)

- **Arrêt d'urgence en base** : `tia.kill_switch_states` et `tia.kill_switch_commands` n'ont aucun écrivain dans
  `src`. L'interface l'affiche « Non déployée ». Le chien de garde ne notifie pas encore un état illisible.
- **Lectures MT5 simultanées** : deux démarrages à la même seconde ne sont pas exclus sur `main`. Le verrou exclusif est
  en local ; sa portée sera une seule session Windows.
- **Règle horaire du serveur XM** : non établie. D12 donnera un écart mesuré, pas la règle entre fuseaux.
- **Droits de `tia_ui`** au niveau du schéma `public` et de la base : toujours à vérifier sur la base du propriétaire.
- **Docstrings de la n°161** : elles portent des noms de plans internes ; correction de documentation à faire.
- **Avertissement « outdated server build »** sur A et **-10005** hors ligne : constatés, sans conclusion.
- Les hypothèses non vérifiées restent dans `docs/runbook/xm-facts.md`.

## Mise à jour du 2026-12-20 à 09:41 UTC (`main` = `f111a19`)

| Élément | État |
| --- | --- |
| `main` | `f111a19`. Le 20/12, le propriétaire a fusionné la n°144 (producteur du calendrier officiel intérimaire EURUSD, ADR 0046 piste 2, 06:12), la n°145 (rapport D11 raccordé à l'écran Système, 06:48), la n°146 (refus d'une séance hors couverture, alerte au propriétaire) et la n°148 (laboratoire : jours du serveur et minutes des swaps lus sur des instants UTC, 09:39). Aucune de ces PR n'ajoute de migration : tête Alembic inchangée à 0016. Avant, à `bc43a23` : il avait fusionné la n°137 (ADR 0048 v1.3, 19/12 à 22:07), la n°138 (laboratoire : jour du serveur non mesuré sur tout historique XM, minute des swaps datée, 23:32), la n°140 (base de marché : chaque session DuckDB en UTC, 20/12 à 00:21), la n°141 (mandat expiré, 02:33), la n°139 (jalon 1.7.3, sorties, 03:16), la n°142 (alerte d'un compte hors couverture et son relais, 03:45) et la n°143 (laboratoire : défauts de données, 04:19). Chaque PR a été mise à jour depuis `main` avant sa fusion. PR ouvertes : n°149 (mandat expiré, application) et n°150 (runbook du démarrage sur une base antérieure à la 0012), en brouillon, et celle-ci. Tête Alembic : 0016. **CI de `main`** : à `bc43a23`, la tâche `integration-pg` a échoué au tirage de l'image PostgreSQL (refus du registre d'images, limite de données) ; aucun test PostgreSQL n'y a tourné ; les autres tâches sont vertes. L'arbre de `bc43a23` est identique à celui de la tête de la n°143, `63ab4e0`, dont la CI était entièrement verte. La relance est un geste du propriétaire ; le workflow n'est pas modifié |
| Décisions du 19/12 | **18:22 (reposté à 20:08)** : **FUSEAU-UTC** OUI à l'option II (instants normalisés en UTC dans les connexions DuckDB, dans le calcul des swaps et dans `_floor()` de `ServerDay` ; journées agrégées et changements d'heure vérifiés ; le fuseau de stockage n'est pas le jour du serveur XM). Suffixe `cost_assumptions` conservé provisoirement, avec lecture stricte. Règle « indicateur absent = non qualifié » conservée ; la distinction entre une mesure réalisée et une mesure non nécessaire à une expérience est à documenter. Correctif F1 validé (représentation des instants distincte des valeurs économiques). Contrôle strict des droits de l'API maintenu ; les privilèges de création dans le schéma `public` et les autres privilèges de la base vont aux vérifications ultérieures (`NEXT_STEPS.md`). ADR 0048 v1.3 préparée et publiée par la coordination, fusionnée par le propriétaire. D11 en priorité absolue, avec accompagnement direct après confirmation personnelle ; un refus de préparation, démontré antérieur à tout appel MT5, ne consomme pas l'unique tentative ; aucune relance automatique après un appel effectif ou un doute sur son exécution. Démarrage réel de l'interface dans une copie distincte de `main`, sans modifier l'arbre de D11 ; seules les autorisations ciblées nécessaires. Après la réussite de D11, raccordement minimal du compte A à l'interface : provenance, fraîcheur des données, validation du solde distincte de l'affichage de sa valeur. Chantiers 1, 5 et 6 réactivés ; sauvegarde D2 en parallèle ; priorité aux résultats exécutables et aux preuves opérationnelles. **Vers 20:05** : confirmation écrite de la fiche D11 v3.2-r1 et du SHA `d3e053c` du lanceur ; le propriétaire a mené lui-même la séance A : étape 0, constat, D11 |
| Décisions du 20/12 | **04:44.** **RACCORD-A** OUI : démarrage effectif de l'interface en priorité, dans une copie distincte de `main` ; puis le rapport D11 existant raccordé à l'interface, sans migration ni nouvel appel MT5, associé à sa preuve d'exécution, avec sa provenance, son horodatage réel et sa fraîcheur ; la validation de la lecture du solde reste distincte de la disponibilité de son montant ; une observation historique n'est jamais présentée comme une connexion active. Le passage à une observation périodique fera l'objet d'une autorisation ciblée. **D12-PREP** OUI à la préparation seule : caractéristiques des instruments et jour du serveur XM, en distinguant l'UTC, l'heure du serveur et les limites d'une observation marché fermé. **FUSEAU-UTC** à terminer selon la décision du 19/12. **C5-REPRISE** et **C6-REPRISE** OUI (le chantier 6 selon la capacité disponible, restrictions du gardien préservées). **D2** organisée en parallèle, support et créneau fixés par le propriétaire. **CANAL-ALERTE** : l'essai externe est différé jusqu'à la qualification transactionnelle. D11 ne doit pas être rejouée ; la vérification restante des protections se fait après la fermeture du terminal, sans nouvel appel MT5. Priorités, dans l'ordre : démarrage réel de l'interface ; affichage du premier rapport XM du compte A ; préparation de D12 ; poursuite en parallèle des développements du trading démo. Les deux premières ne sont subordonnées ni au bail, ni à S4/S5, ni au laboratoire. **BAIL-PUB** OUI à une publication en brouillon, après une correction ciblée du plan : les 80 s ne prouvent pas l'exclusion effective de l'ancien processus ; les 140 s sont un seuil d'alerte, pas une durée maximale garantie ; le blocage est préservé en présence d'une commande non réconciliée ; le branchement opérationnel demeure interdit. **S4S5** OUI au développement et à la migration, testée exclusivement sur les bases jetables de la CI : continuité des numéros du journal, intégralité, écritures concurrentes, identité du compte, idempotence des écritures à issue incertaine ; les délais SQL ne garantissent pas la durée totale de détention d'un verrou. Protections maintenues : budget API de 0 USD, réel verrouillé, aucune transaction XM ni `order_check`, aucune migration persistante, aucun nouvel accès au coffre, aucun programme MQL5. **Plus tard le 20/12.** **MIGR-LOCALE** OUI : sauvegarde complète de la base locale, puis migrations 0010 à 0016. **OBS-CODE** OUI au codage seul de l'observation périodique du compte de démo A, sans aucune exécution, avec quatre réserves : levée de la règle D11 seulement par un réglage explicite, refusée si absent ou vide ; appels de D11 seulement, aucun `order_check` ni fonction de trading ; arrêt définitif sans relance après un passage non prouvé ou un doute ; connexion fermée à chaque passage et aucun montant dans les rapports. Chaque réserve est prouvée par un test. **K1** : voie 1, une option du lanceur absente par défaut qui tolère la seule ligne de commande exacte de `traderia api serve`, à cinq conditions : sans l'option, la détection reste celle de D11 ; tout processus illisible ou différent est refusé ; un test prouve que l'API n'importe ni n'appelle MetaTrader5 ; la nouvelle empreinte du lanceur est publiée et relue ; l'hypothèse sur la ligne de commande réelle sous `uv` est vérifiée hors MT5 avant tout lancement, faute de quoi la boucle refuse de démarrer. Le lancement et la dérogation pour les passages prouvés restent soumis à une décision ultérieure du propriétaire |
| Terminal A et D11 | **Première lecture XM réussie.** D11 : exécution unique le 19/12, de 21:00:26 à 21:00:41 UTC, rapport « observé », `XM_DEMO`, quatre niveaux atteints (rattachement, compte contrôlé, lecture du solde validée sans que le montant soit écrit ni conservé, lecture complète). H-XM-PYTHON-API-KEY vérifiée sur A connecté. Détails et avertissement « outdated server build » (sans conclusion) : `docs/runbook/xm-facts.md`, « Constats du 2026-12-19 ». Reste la relecture de `[Experts]` de A après sa fermeture par le propriétaire : lecture de fichier seule, sans appel à MT5. Le 20/12 à 04:53 UTC, A était encore ouvert |
| Interface | **Démarrage réel réussi le 2026-12-20 vers 06:02 UTC**, depuis une copie de `main` `bc43a23` distincte de l'arbre de D11, chaque commande lancée par le propriétaire. Premier essai : l'API a refusé au contrôle des droits de `tia_ui` (659 écarts), la base locale étant en révision 0009. Sur autorisation écrite du propriétaire (MIGR-LOCALE) : sauvegarde complète de la base, puis `traderia db migrate` jusqu'à 0016 en une transaction, sans refus. **La base locale est désormais en 0016.** L'API a démarré (base OPERATIONAL, rôle `tia_ui`, provenance XM_DEMO) et l'interface lit ses données en lecture seule, sous le bandeau « Horloge non qualifiée » ; services et comptes : « Non déployée ». **Rapport D11 affiché le 2026-12-20 vers 08:32 UTC** (n°145), depuis une copie de `main` `31b185f`, avec un réglage local écrit par le propriétaire : l'API lit le rapport et son issue, preuve d'exécution établie, empreintes concordantes, aucun refus ; libellé « observation historique, pas une connexion active », fin le 19/12 à 21:00:41 UTC, lecture du solde validée, montant « non disponible ». La correction du runbook pour une base antérieure à la 0012 est la n°150. Observation périodique : codage seul autorisé par le propriétaire le 20/12 (boucle lancée par lui, au premier plan, arrêt définitif après tout passage non prouvé, aucun montant), avec une option du lanceur qui tolère la seule API, absente par défaut ; aucun lancement sans sa décision ultérieure |
| Protections transactionnelles | Sur `main` : ADR 0048 v1.3 **acceptée** (n°137 ; son code suit, tests d'abord) ; jalon 1.7.3 S1 à S3 (n°139 : carnet des sorties, journal numéroté, deux lectures complètes et distinctes à au moins 10 s avant de tenir une position pour disparue ; rien n'est branché avant S4 et S5) ; lecture du dernier mandat signé (n°141) ; alerte hors couverture et son relais (n°142). **La décision MANDAT-EXPIRÉ n'est pas encore appliquée à son point d'usage** : `refresh` et `judge` (`control_service`) s'arrêtent sur `MANDATE_MISSING` sans mandat en vigueur, et `last_signed` n'a aucun appelant ; sans effet aujourd'hui, rien n'étant branché. Restent avant la qualification transactionnelle : cette application, S4 et S5, l'échéance du bail (en brouillon, branchement interdit), le calendrier, un gardien qualifié et une alerte qui parvient effectivement au propriétaire |
| Laboratoire | n°138 : le jour du serveur est « non mesuré » sur tout historique XM ; la clé `server_day_measured` est toujours écrite. n°140 : chaque session DuckDB tourne en UTC. n°143 : une conclusion de marché est refusée tant qu'un défaut de données reste inexpliqué ; la clé `data_quality_resolved` est toujours écrite sur un résultat complet, et une clé absente vaut « non résolu ». Un résultat ancien sans ces clés ne conclut rien avant d'être recalculé |
| Sauvegarde D2 | Non faite. La coordination la prépare ; le propriétaire précisera le support et le créneau. Moratoire sur les worktrees maintenu jusqu'à son accord écrit |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucun `order_check` |

### Anomalies ouvertes (20/12, 05:05)

- **CI de `main`** : `integration-pg` en échec d'infrastructure à `bc43a23` ; relance par le propriétaire.
- **MANDAT-EXPIRÉ** : décision pas encore appliquée à son point d'usage (ligne ci-dessus) ; correction tests d'abord.
- **Droits de `tia_ui`** : le contrôle au démarrage de l'API exclut le schéma `public` et ne lit pas les privilèges
  au niveau de la base ; à vérifier sur la base du propriétaire (`docs/NEXT_STEPS.md`, « Vérifications ultérieures »).
- **`[Experts]` de A fermé** : relecture à faire.
- **Avertissement « outdated server build »** sur A : constaté, sans conclusion.
- **-10005** des essais hors ligne : cause non établie ; le rattachement a réussi sur A connecté.
- **Résultats anciens du laboratoire** sans `server_day_measured` ou `data_quality_resolved` : ils ne concluent rien
  avant d'être recalculés.
- **H-XM-POSITIONS-SYNC** et les autres hypothèses de `docs/runbook/xm-facts.md` : non vérifiées.

## Mise à jour du 2026-12-19 à 08:20 UTC (`main` = `89a0d04`)

| Élément | État |
| --- | --- |
| `main` | `89a0d04`. Le propriétaire a fusionné la n°131 (contrôle des droits de `tia_ui` au démarrage de l'API, 06:15), la n°130 (continuité à `2a4bd0e`, 06:50), la n°132 (laboratoire : ordres limite et familles d'essais, 07:22) et la n°133 (laboratoire : preuve de qualité des jeux de données, 07:59). Chaque PR a été mise à jour depuis `main` avant sa fusion. Depuis `2a4bd0e`, rien n'a changé dans `schemas/`, `core/`, `control/`, `mt5/`, `vault/`, `storage/`, `mql5/`, `config/` ni `docs/adr/`. Tête Alembic : 0016 |
| Décisions | Aucune décision nouvelle : celles du 19/12 à 04:07 restent en vigueur (section suivante) |
| Terminal A et D11 | Inchangé : **aucune lecture XM réussie à ce jour**. La séance A n'a pas commencé. Le propriétaire confirmera par écrit la fiche v3.2-r1 et le SHA `d3e053c` du lanceur avant l'exécution unique |
| Interface | Sur `main` (n°131) : au démarrage, `traderia api serve` compare les droits effectifs de `tia_ui` à la liste exacte des objets que l'API lit, et refuse au moindre écart en le nommant, sans aucune valeur. **Ce contrôle n'a jamais été exécuté sur la base du propriétaire** : seule la CI le prouve, sur des bases jetables. L'interface n'a pas encore été démarrée sur le poste. **Correction du runbook en attente** : `docs/runbook/demarrage-interface.md` dit de lancer les commandes depuis la copie qui porte `config/demo/accounts.yaml`, ce qui peut conduire dans l'arbre de D11. D'ici sa correction, les commandes se lancent depuis une copie de `main` à jour, distincte de l'arbre de D11. `accounts.yaml` y est facultatif : sans lui, l'écran des comptes affiche « non déployé ». Avant l'exécution de D11, l'API est arrêtée |
| Laboratoire | **n°132** : en backtest, un ordre limite n'est exécuté que si le cours dépasse la limite d'un pas de cotation (H-XM-LIMIT-TICK, dans `docs/runbook/xm-facts.md`). Une stratégie reste dans une seule famille d'essais par signal. Une composition est refusée, sans qu'aucune famille soit choisie, quand un signal appartient déjà à plusieurs familles. C'est une garde applicative : la base ne la connaît pas. **n°133** : `open_run` refuse un jeu sans preuve de qualité valide (rapport absent, `FAIL`, écrit par une autre version du contrôle ou établi avec d'autres seuils), séance scellée comprise. Un jeu contrôlé avec une version antérieure du contrôle reste refusé tant qu'il n'a pas été contrôlé de nouveau par `recheck_dataset`, une fonction qui n'a pas de commande. Aucun résultat déjà consigné n'est réécrit |
| Sessions | Le chantier 1 est injoignable depuis le 19/12 à 04:27 UTC. L'attendent : l'ADR 0048 v1.3, le journal 1.7.3 S1–S3, MANDAT-EXPIRÉ, le plan v2 de l'échéance du bail et l'alerte hors couverture. Les chantiers 5 et 6 sont injoignables. Les chantiers 2 et 4 sont actifs, le chantier 3 au repos |
| Sauvegarde D2 | Non faite. Moratoire sur les worktrees maintenu jusqu'à l'accord écrit du propriétaire |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucun `order_check` |

### Anomalies ouvertes (19/12, 08:20)

- **Runbook de démarrage de l'interface** : la phrase sur la copie à utiliser est à corriger (documentation seule, en
  attente) ; d'ici là, voir la ligne « Interface » ci-dessus.
- **Contrôle des droits de `tia_ui`** : jamais exécuté sur la base du propriétaire. Un refus « droits de tia_ui
  différents de la liste exacte » se rapporte tel quel ; ce n'est pas un cas d'autorisation ciblée.
- **Jeux de données contrôlés par une version antérieure du contrôle de qualité** : à contrôler de nouveau avant tout
  essai ; `recheck_dataset` n'a pas de commande.
- **Jour du serveur** (prochaine branche du laboratoire, pas sur `main`) : une clé `server_day_measured` absente y
  comptait comme « mesurée ». Avant la publication de la branche, le moteur écrira toujours la clé, et une clé absente
  ou mal formée vaudra « non mesurée ». `main` ne reçoit jamais la version précédente.
- **Chantiers 1, 5 et 6 injoignables.**
- Les anomalies de la section du 04:30 restent ouvertes.

## Mise à jour du 2026-12-19 à 04:30 UTC (`main` = `2a4bd0e`)

| Élément | État |
| --- | --- |
| `main` | `2a4bd0e`. Le propriétaire a fusionné la n°124 (continuité, 18/12 à 21:35), la n°125 (commande d'inscription au registre des dépenses d'IA, livrée fermée, 22:45), la n°126 (173-Q3, 23:11), la n°129 (fermeture répétée, 23:40), la n°128 (levée du verrou R7, 19/12 à 00:13) et la n°127 (démarrage et démonstration de l'interface, 00:49). Chaque PR a été mise à jour depuis `main` avant sa fusion. CI de `main` verte. Aucune PR ouverte. Tête Alembic : 0016 |
| Décisions du 19/12 à 04:07 | **AppData-PORTABLE** OUI : le résultat de N2-e est accepté ; le dossier AppData créé par l'instance N2-e est propre à cette instance et ne s'applique pas au terminal A. **D11-FICHE** : accord de principe ; le propriétaire confirmera lui-même, après lecture, la fiche v3.2-r1 et le SHA `d3e053c` du lanceur. **MODE-HORS-COUVERTURE** OUI provisoirement à l'option (a) : hors couverture, la session entière est refusée, rien n'est envoyé ; le mode de B et de C se vérifie à leur première lecture ; une notification effective au propriétaire est prévue avant toute qualification transactionnelle. N2-e est terminée : aucune nouvelle séance N2 sans anomalie nouvelle démontrée. Décisions antérieures maintenues. Protections inchangées |
| Terminal A et D11 | **Aucune lecture XM réussie à ce jour.** Fiche v3.2-r1 et commande de l'étape 0 remises au propriétaire le 19/12. Ordre : relecture de `[Experts]` de A fermé (une seule ligne `Api=0` au relevé du 18/12 à 21:00 : étape 0 nécessaire), étape 0, constat du propriétaire A connecté, confirmation écrite de la fiche et du SHA, puis D11 une seule fois. Pendant l'exécution, aucun autre programme Python du projet ne tourne. Lecture en niveaux distincts : JSON valide, rattachement, compte vérifié, solde validé (montant jamais lu ni persisté), lecture complète |
| Protections transactionnelles | Sur `main` : C9, C11, AC1-18, **173-Q3** (aucune nouvelle entrée sur un compte tant qu'une sortie reste due ; une lecture absente refuse), **fermeture répétée** (démonstration FakeBroker ; hors couverture, la session entière est refusée et rien n'est envoyé). Restent avant la qualification transactionnelle : ADR 0048 v1.3 puis son code, journal 1.7.3 S1 à S3 (S2 : deux lectures complètes et distinctes à au moins 10 s avant de tenir une position pour partie), S4 et S5 après D11 (une lecture manquante ou partielle du journal n'autorise jamais une entrée), MANDAT-EXPIRÉ, échéance du bail (reprise contrôlée), calendrier, gardien qualifié, alerte hors couverture qui parvient au propriétaire |
| Laboratoire | Levée du verrou R7 sur `main` (n°128) : une finaliste n'entre dans la séance scellée que si R7 a été jugé sur la forme structurée du témoin. Aucune décision scellée n'est `SUPPORTED` tant que les preuves de marché du segment scellé ne sont pas définies (demande distincte, plus tard). La garde du lot reste une garde applicative |
| Interface | Sur `main` (n°127) : « aucune donnée XM » sur les vues sans source, heure simulée et « fraîcheur du rapport inconnue » sur /lab, `docs/runbook/demarrage-interface.md` et `docs/runbook/demonstration-lecture-seule.md`. Démarrage effectif par le propriétaire (base, API, interface), sans attendre D11 et jamais pendant l'exécution de D11 ; l'API vérifie au démarrage le rôle `tia_ui` et la base ; aucune migration. Objectif indicatif : samedi 19 décembre |
| Registre des dépenses d'IA | Commande d'inscription sur `main` (n°125), fermée : elle refuse sans rien écrire tant que le vérificateur de production et l'écrivain dédié n'existent pas |
| Gardien MQL5, calendrier | Inchangés. Le gardien n'est chargé sur aucun terminal : aujourd'hui, seul le stop serveur protège une position, et il réduit la perte sans la garantir |
| Sauvegarde D2 | Prioritaire, en parallèle de D11 et de l'interface : chaque chantier commite avant le geste du propriétaire ; moratoire sur les worktrees jusqu'à son accord écrit |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucun `order_check` |

### Anomalies ouvertes (19/12, 04:30)

- **Protection Python de A** : `Api=0` ; étape 0 de la fiche v3.2-r1.
- **H-XM-PYTHON-API-KEY** : que `Api=1` tienne sur A connecté : constat du propriétaire, puis relecture après D11.
- **-10005** au rattachement : ouvert ; D11 sera le premier essai avec un terminal connecté.
- Protections transactionnelles ci-dessus pas encore toutes sur `main` : tout ordre XM reste bloqué.
- **Hors couverture** : l'alerte n'est qu'un journal d'erreur ; une notification effective est à prévoir avant la
  qualification transactionnelle. `H-XM-CLOSE-BY-TICKET` n'est pas vérifiée en démo.
- **Audit des émissions réussies** et **chaîne de signature de production** dans la recette : à faire.
- **Calendrier** : aucune liste réelle. **Terminal R** non installé ; `config/demo/accounts.yaml` à créer par le
  propriétaire avant D11.

## Mise à jour du 2026-12-18 à 21:10 UTC (`main` = `1ad1c4b`)

| Élément | État |
| --- | --- |
| `main` | `1ad1c4b96bd66ddae8df44306f9bb9de39e50e32`. Le propriétaire a fusionné le 18/12 la n°119 (continuité), la n°120 (C11), la n°122 (AC1-18), la n°121 (code de l'ADR 0047) et la n°123 (séances simulées dans /lab, 16:24 UTC). CI de `main` verte. Aucune PR ouverte au relevé de 20:55 UTC. Tête Alembic : 0016 |
| Décisions du 18/12 à 16:52 | **0048-FIN** OUI : les entrées restent bloquées tant que l'issue reste inconnue ; la mise en quarantaine d'un compte définitivement ambigu viendra par un texte distinct. **0048-T** OUI : tolérance d'avance du poste de 5 minutes pour un constat signé. **Q3-LECTURE** : pris acte ; avant le journal complet 1.7.3, l'absence de `exits_due` donne `READ_FAILED`. **MANDAT-EXPIRÉ** OUI : les positions existantes sont comptées sur le dernier mandat signé, même expiré, sans nouvelle entrée. **UI-SECRET** : décidé au besoin, selon la procédure de démarrage de l'interface ; rien n'est recréé sans nécessité. Le terminal A et les comptes existants sont employés tels quels. Toutes les protections restent : budget API 0 USD, réel verrouillé, aucune transaction XM, aucune migration persistante, aucun nouvel accès au coffre, aucune compilation ni aucun chargement MQL5 |
| N2, instance vierge | Séances a à d perdues, aucune authentifiée. **Séance e (18/12, 20:26 à 20:42 UTC) : conforme.** La case « Disable automatic trading via external Python API » est la clé `Api` de la section `[Experts]` de `Config\common.ini` (0 décochée, 1 cochée). L'état `Api=1` avec `Enabled=0` s'obtient en changeant une seule ligne et tient à la relance (case cochée et grisée). Instance isolée du réseau, exécutable inchangé. Faits consignés dans `docs/runbook/xm-facts.md` |
| Terminal A | Relu le 18/12 à 21:00 UTC, fermé, en lecture seule : aucune écriture depuis le 17/12 à 11:32 UTC ; `[Experts]` porte une seule ligne `Api=0` (protection Python inactive). Étape 0 nécessaire : modification hors ligne de cette seule ligne, A fermé, par le propriétaire, avec sauvegarde hors dépôt et essai de restauration. La commande a été essayée sur fichiers fictifs (20 cas) et sur une copie du fichier de l'instance vierge, qui porte déjà `Api=1` : elle s'arrête sans rien écrire |
| D11, observation du compte A | **Aucune lecture XM réussie à ce jour.** Fiche v3.2-r1 au SHA `d3e053c` du lanceur rédigée ; elle attend une décision du propriétaire sur le dossier AppData qu'une instance portable crée. Ordre : étape 0, constat du propriétaire A connecté (case Python cochée même grisée, Algo Trading désactivé, barre d'état connectée, compte de démo), puis D11, une seule fois, par le propriétaire. Lecture en quatre niveaux distincts : JSON valide, `attached`, `account_checked`, `balance_read` (montant jamais lu ni persisté). Seul « observé » avec les trois booléens vrais est une lecture complète ; sinon « lecture partielle, niveau atteint : … » |
| Protections transactionnelles | Sur `main` : C9, **C11**, **AC1-18**. En local, à publier dans l'ordre : règle 173-Q3 ; fermeture répétée et sa démonstration (FakeBroker : comptes en couverture, en compensation, en mode inattendu, fermeture précédente d'issue inconnue) ; levée du verrou R7 ; journal durable 1.7.3 S1–S3, S2 corrigée (deux lectures distinctes à au moins 10 s d'intervalle avant de conclure qu'une position a disparu) ; échéance du bail, plan v2 (reprise contrôlée : aucune reprise à chaud automatique, aucun envoi avant l'exclusion prouvée de l'ancien processus et une réconciliation complète ; un échec efface la preuve du bail) ; ADR 0048 v1.2, texte puis code ; MANDAT-EXPIRÉ. Tous sur `main` avant la qualification transactionnelle, avec S4 et S5 après D11 |
| Laboratoire | Code de l'ADR 0047 sur `main` (n°121). Levée du verrou R7 : PR distincte, tests d'abord (ADR 0047 § 5). La garde du lot reste une garde applicative, jamais une contrainte d'intégrité de la base |
| Interface | Séances simulées dans /lab sur `main` (n°123). Seconde PR : « aucune donnée XM », fraîcheur par séance (l'heure de clôture d'un trade simulé s'affiche comme « heure simulée » ; l'écran dit « fraîcheur du rapport inconnue »), procédure de démarrage (base, API, interface ; l'API lit le coffre : geste du propriétaire), scénario de démonstration écran par écran. Objectif indicatif : samedi 19 décembre |
| Gardien MQL5, calendrier | Inchangés : revue de la variante S et page de compilation écrite seulement ; producteur du calendrier et amendement de l'ADR 0046 à publier. Aucune compilation, aucun auto-test, aucun chargement |
| Sauvegarde D2 | Inchangée : chaque chantier commite avant le geste du propriétaire ; moratoire sur les worktrees jusqu'à son accord écrit |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucun `order_check` |

### Anomalies ouvertes (18/12, 21:10)

- **Protection Python de A** : `Api=0` ; étape 0 de la fiche v3.2-r1.
- **H-XM-PYTHON-API-KEY** : que `Api=1` tienne sur A connecté et que le terminal le rende à Python : constat du
  propriétaire, puis D11.
- **-10005** au rattachement : ouvert ; D11 sera le premier essai avec un terminal connecté.
- **Dossier AppData créé en mode portable** : décision du propriétaire attendue.
- Protections transactionnelles ci-dessus pas encore toutes sur `main` : tout ordre XM reste bloqué.
- **Audit des émissions réussies** et **chaîne de signature de production** dans la recette : à faire.
- **Calendrier** : aucune liste réelle. **Terminal R** non installé ; `config/demo/accounts.yaml` à créer par le
  propriétaire avant D11.

## Mise à jour du 2026-12-18 à 12:30 UTC (`main` = `5e61c54`)

| Élément | État |
| --- | --- |
| `main` | `5e61c542bcf8bd3b7b66e88b62d99b3a705affb6`. Le propriétaire a fusionné le 18/12 la n°115 (ADR 0045, 10:05 UTC), la n°117 (C9, 10:30), la n°118 (consultation des mandats et des risques, 10:54), la n°114 (ADR 0047, 11:16) et la n°116 (garde du lot d'exposition, 11:39). CI de `main` verte. Aucune PR ouverte au relevé de 12:07 UTC. Tête Alembic : 0016 |
| Décisions du 18/12 | 07:10 : N2-Q2 sur l'instance vierge seulement, ADR 0047, migrations reportées après D11, C11, garde du lot avant toute levée du verrou R7. 11:40 : **173-Q3** OUI (aucune nouvelle entrée sur un compte lorsqu'une sortie reste due ; les sorties protectrices restent prioritaires) ; **173-Q2/Q4** OUI (constat par document signé, qui ne remplace jamais une preuve du courtier et ne rouvre pas les entrées) ; **173-COUPURE** reportée après la qualification du gardien, option A applicable |
| D11, observation du compte A | **Aucune lecture XM réussie à ce jour.** Les essais -1 à -4 (16-17/12) étaient des diagnostics hors ligne : réseau coupé, aucun compte connecté. Tous ont fini en `ATTACH_FAILED` au rattachement (-10005 au 4e), avant toute question de compte. Chemin : N2 sur une instance vierge (contrôle C0 complété par « Ouvrir le dossier des données »), puis la fiche v3.2-r1 au SHA `d3e053c` du lanceur (local, preuve sous jeton), V2 sur A fermé, constat du propriétaire A connecté, D11 une seule fois. Lecture en quatre niveaux distincts : JSON valide, rattachement, compte vérifié, solde validé (montant jamais lu ni persisté) |
| Terminaux | A : portable, build 6410, signature valide, un compte enregistré dans le terminal. B et C : aucun terminal portable dédié ; une installation standard au build 6410 existe. B et C ne sont pas lancés |
| Protections transactionnelles | **C9** sur `main` (n°117). **C11** : vert sous jeton, publication en cours. **AC1-18** : fusion de `main` faite en local, suite sous jeton à venir. Règle 173-Q3 : dans `control/`, tests d'abord. Document signé 173-Q2/Q4 : ADR groupée avec l'ADR 0043, texte avant le code, avant le premier ordre de démo. Deux risques examinés avant la qualification transactionnelle : ancien détenteur du bail réveillé avant `order_send`, fermeture répétée sur une fermeture d'issue inconnue |
| Journal durable 1.7.3 | Proposition v3 alignée sur C11 : un constat signé consigne l'issue déclarée par le propriétaire, ne rouvre pas les entrées ; seule une preuve du courtier lève `ENTRY_UNSETTLED`. Étape 1 dès que C11 est sur `main` |
| Laboratoire | ADR 0047 adoptée (n°114). Garde applicative contre la réutilisation d'un lot (n°116) : elle vit dans le code des registres et n'est pas une contrainte d'intégrité de la base ; son renforcement en base demande une migration, après D11, sur demande distincte. Code de l'ADR 0047 et inventaire des écrivains de `lab.data_exposures` : publication en cours. Le verrou R7 reste en place jusqu'à une étape distincte. Simulations en `SIMULATED` |
| Interface | Sur `main` : /, /system, /mandates et /risk lisent l'API. PR B (séances simulées dans /lab, compte A sans relevé) : fusion de `main` faite en local. Ensuite : mention « aucune donnée XM », fraîcheur par séance, procédure de démarrage et scénario de démonstration. Objectif indicatif : samedi 19 décembre |
| Gardien MQL5 | Variante S complète en local, en attente de revue. Aucune compilation, aucun auto-test, aucun chargement |
| Calendrier économique | Producteur local, en attente ; amendement de l'ADR 0046 à venir |
| Sauvegarde D2 | Travail non commité conservé sur une branche locale. Commandes contrôlées préparées et essayées à blanc : 460 références, liste identique avant le paquet, dans le paquet et dans le clone ; fsck sans erreur. Le geste sur support chiffré reste au propriétaire. Moratoire sur les worktrees en vigueur |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucun `order_check` |

### Anomalies ouvertes (18/12, 12:30)

- **Protection Python de A** : `Api=0`, à traiter par N2 puis V2.
- **-10005** au rattachement : ouvert ; D11 sera le premier essai avec un terminal connecté.
- **C11** et **AC1-18** pas encore sur `main` : tout ordre XM reste bloqué.
- **Audit des émissions réussies** et **chaîne de signature de production** dans la recette : à faire.
- **Calendrier** : aucune liste réelle.
- **Journal durable 1.7.3** : étape 1 à venir.
- **Terminal R** non installé ; `config/demo/accounts.yaml` à créer par le propriétaire.

## Mise à jour du 2026-12-18 (`main` = `e83a6ae`) — prime sur les sections suivantes

| Élément | État |
| --- | --- |
| `main` | `e83a6aee835f1ae8cd50654a867845f40acc56b1`. Le propriétaire a fusionné les n°104 à n°111 entre le 17/12 à 23:34 et le 18/12 à 05:31 UTC. Aucune PR n'est ouverte au relevé du 18/12 à 05:32 UTC. Tête Alembic `0016`, inchangée, une seule tête |
| Décisions du 17/12 à 23:51 | **BALANCE-READ** : OUI. **AC1-18** : OUI, avec ses précisions. **SIM-BASE** : reportée. Les décisions antérieures restent applicables. Priorité : le résultat N2, puis le premier JSON valide D11. Réel verrouillé, budget API 0 USD, aucune transaction XM, aucun nouvel accès au coffre, aucune migration persistante, aucun chargement MQL5 |
| Fusionné le 17-18/12 | Recette verticale FakeBroker (n°104) ; continuité à `ec447b1` (n°105) ; suites de la n°75, passerelle de modèles (n°106) ; **ADR 0046** calendrier officiel EURUSD, adoptée par la fusion (n°107) ; stop de mean-reversion compté depuis la cotation exécutable (n°108) ; **gardien 0.2.0**, corrections P1 et P2 et quota de 9 par minute (n°109) ; écran /system sur `/services` et `/integrity`, bandeau « horloge non qualifiée » (n°110) ; validation v2, critères de rejet R1 à R7 dans la décision d'exploration (n°111) |
| D11, observation du compte A | **Aucune lecture XM réussie à ce jour.** `common.ini` de A porte toujours `[Experts] Api=0`, sans écriture depuis le 17/12 à 11:32 UTC. Avant D11 : N2 (V3 sur une instance vierge, copie du seul `terminal64.exe` au build 6410, réseau coupé, jamais authentifiée ; puis V2 sur A fermé, seulement si V3 identifie une clé, avec sauvegarde et restauration essayée). N2 ne résout pas -10005 et ne prouve pas que D11 réussira. Ensuite : `balance_read` dans le lanceur (vrai seulement si le solde déjà lu au palier compte passe sa validation ; aucun nouvel appel MT5 ; jamais le montant), fiche v3.2 au nouveau SHA, une seule exécution par le propriétaire |
| Protections transactionnelles | **C9** (ADR 0045 et code, chantier 1) : vert en local, à publier. **C11** : une décision du propriétaire sur une issue ambiguë n'est jamais un fait du courtier ; le journal garde l'issue inconnue ; une preuve ultérieure du courtier l'emporte. Avant tout branchement transactionnel, des tests doivent démontrer : le journal durable 1.7.3, la reconstruction après redémarrage, la cohérence du registre et du journal, l'audit des émissions réussies (aujourd'hui seuls les refus sont audités). La recette devra passer par la chaîne de signature de production (`HmacKeyRing.from_store`, port `SecretStore` de test), sans accès au vrai coffre |
| AC1-18 | Une modification par position toutes les 10 s : aucun code ne l'applique aujourd'hui. Décision OUI : dans la passerelle, valeur signée de `config/compliance.yaml`, par compte et par position, accès concurrents sérialisés ; source durable, et une lecture incohérente ou indisponible refuse la modification ; fermetures, réductions et annulations protectrices jamais retardées. Après C9, tests d'abord |
| Calendrier économique | ADR 0046 adoptée. Le producteur (chantier 5, local, suite verte) se publie après la fusion de `main`. Amendement court à venir : `RESIDUAL_RISK` réservé aux catégories prévues par l'ADR (toute autre doit être `COVERED`), et entrée refusée si la liste ne couvre pas l'horizon de détention exigé par les règles. Aucune liste réelle n'est saisie : sans elle, toute entrée reste refusée |
| Laboratoire | Validation v2 : R1 à R7 dans la décision d'exploration (MARKET seulement). R7 reste une ligne déclarée dans `failure_criteria` pendant le développement ; une représentation structurée est exigée avant que l'incrément B (R8, séance scellée) l'utilise dans une décision |
| Gardien MQL5 | 0.2.0 sur `main`. Variante S en cours (chantier 1, relue par le chantier 6). Une page de compilation et de tests est préparée ; la compilation est un geste du propriétaire. **Aucun chargement** dans un terminal sans accord distinct, jamais sur A |
| Interface | /system et le bandeau d'horloge sont sur `main`. Suite : routes de consultation en lecture seule et raccordement des écrans existants (mandats, risques, résultats simulés), sur note courte d'abord. Aucune base SIMULATION. L'objectif du 19/12 est indicatif |
| Preuve par SHA | La CI fait foi, sauf pour une migration, un contrat figé ou les schémas, une protection financière (control/risk, control/compliance, mt5/dispatch, reconcile, settlement, entry_gate, service, mql5/, models_gateway) ou le coffre : suite complète locale sur jeton |
| PostgreSQL, sauvegarde | Horloge WSL2 non qualifiée (D3) : la preuve PostgreSQL est la CI. D2 (sauvegarde) n'est pas faite. Moratoire sur les worktrees en vigueur |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucun `order_check` |

### Anomalies ouvertes (18/12)

- **Protection Python de A** : `Api=0`, à traiter par N2.
- **-10005** au rattachement : ouvert, indépendant de N2.
- **C9** (local, à publier) et **C11** (à coder) : tout ordre XM reste bloqué.
- **AC1-18** : la limite de 10 s n'est appliquée par aucun code.
- **Audit des émissions réussies** et **chaîne de signature de production** dans la recette : à faire.
- **Calendrier** : aucune liste réelle ; couverture des catégories et horizon de détention à amender.
- **Âge de l'heure du serveur** : non borné ; une hypothèse nommée est à poser.
- **Codes d'erreur MT5** -10003 et -10004 : écart signalé, non corrigé.
- **Journal durable 1.7.3** : à recréer depuis `main`.
- **Terminal R** non installé ; `config/demo/accounts.yaml` à créer par le propriétaire.

## Mise à jour du 2026-12-17 (`main` = `ec447b1`)

| Élément | État |
| --- | --- |
| `main` | `ec447b15b1e0b67c07746b98387b56e2c5a262c6`. Depuis le 15/12, le propriétaire a fusionné 35 PR (n°69 à n°103). Aucune PR n'est ouverte au relevé du 17/12 à 21:53 UTC. CI verte. Tête Alembic `0016` (registre des dépenses d'IA, n°96), une seule tête |
| Décisions du 17/12 | Textes du propriétaire de 09:55, 15:42 et 21:42 UTC, consignés par la coordination. À 21:42 : **D11-GO** OUI sous conditions, **D2-CODE** OUI, **PUB2-ÉTENDU** OUI, **C9** OUI, **CAL-ADR** OUI. Pas de nouvelle contre-expertise générale, pas de refonte de l'interface. Réel verrouillé, budget API 0 USD, aucune transaction XM, aucune migration persistante, aucun nouvel accès au coffre |
| Observation du compte A (D11) | **Aucune lecture XM réussie à ce jour.** Le N1-ter (-4, 17/12 vers 11:31 UTC) a fini en `ATTACH_FAILED`, code -10005 (RES_E_INTERNAL_FAIL_TIMEOUT), sans nouvelle tentative. Le lanceur à paliers `07b7573` (local, `lot1/lanceur-paliers`) lit `terminal_info` avant `account_info`, lit `last_error` une fois juste après un échec de `initialize`, et garde l'attente de 60 s. D11-GO impose un constat préalable de la case Python : `common.ini` de A, relu le 17/12 à 21:54 UTC, porte toujours `[Experts] Api=0`, comme le 15/12 (H-MT5-TRADEAPI-GREYED). Si la case est décochée, N2 passe avant la fiche v3.2 ; l'exécution unique est faite par le propriétaire |
| Versions relevées | Terminal A : build 6410 (fichier 5.0.0.6410). Paquet MetaTrader5 : 5.0.6231. Python 3.13.18, 64 bits. L'écart de versions est une piste, pas une cause établie. Aucun changement de version sans accord |
| Publications | **PUB2-ÉTENDU** : une branche verte se publie sur signal de la coordination. Au plus deux PR ouvertes par chantier, aucun fichier commun avec une PR ouverte. Le corps de PR porte les quatre éléments et la liste V22. Restent soumis à un accord distinct : migration, contrat figé hors des ADR 0045 et 0046, coffre |
| Preuve par SHA | Pour une branche publiée, la CI GitHub fait foi pour la suite complète (quality Ubuntu et Windows, integration-pg, ui, secrets-scan). La suite complète locale sur jeton n'est gardée que pour une migration (avec un créneau PostgreSQL D14), un contrat figé ou les schémas, une protection financière (control/risk, control/compliance, mt5/dispatch, reconcile, settlement, entry_gate, service, mql5/) ou le coffre |
| Sûreté : C9 | Défaut constaté sur `main` par la recette verticale FakeBroker. Le registre des issues inconnues se referme sur un partiel non final alors que le journal reste `UNKNOWN` : le reliquat ouvert n'est plus suivi. Principe de correction approuvé (ADR **0045**, chantier 1) : un reliquat ouvert laisse la commande `UNKNOWN` et bloque les entrées, et rien n'est jamais renvoyé. **C9 bloque tout ordre XM**, mais ni l'observation, ni l'interface, ni la simulation |
| Calendrier économique | Le Risk Engine refuse toute entrée sans calendrier frais (24 h). Aucun producteur n'existe sur `main`. Une solution intérimaire officielle pour EURUSD est approuvée dans son principe (ADR **0046**, chantier 5) : provenance `EXTERNAL_HISTORICAL` marquée `OFFICIAL_SCHEDULE`, vérification quotidienne signée, liste trimestrielle, nouveau contrat. AC1-23 restera « intérimaire, piste 2 », jamais « qualifié » |
| ADR | **0040** (couverture dans un même compte, option A) : **approuvée** le 2026-12-14 (texte n°4, SHA-256 `8b61f0b7…`). Texte sur `main` depuis `0b17765`, mis en œuvre par la n°93 (tâche 4.1). **0044** acceptée le 17/12 (n°92). Numéros attribués : **0045** (C9) et **0046** (calendrier). 0042 et 0043 restent réservés par des branches locales du chantier 1 |
| Gardien MQL5 | Corrections P1 et P2 et quota de 9 par minute prêts sur `lot1/gardien-p1-p2-v25` (`6f805af`, local, suite complète verte), en attente de publication. Variante S : conception close et relue (note v2 et addendum 1). R1 durcit T4 v2 : la décision de quota se prend à chaque prise de bail. Le code S s'écrit dans un arbre neuf (D2-CODE). **Aucun chargement d'un programme MQL5** sans accord distinct, et jamais sur A |
| Recette verticale FakeBroker | `lot1/recette-verticale-fakebroker` (`d1ab059`, local) : un seul test d'intégration, vert en suite complète et sur PostgreSQL (créneau D14, 898 réussis). Elle documente les constats C1 à C10, dont C9. Elle ne prouve rien sur XM |
| Interface | Pas de refonte. Raccordement progressif aux API réelles (chantier 4) : d'abord l'écran /system sur `/services` et `/integrity`, puis un bandeau « horloge non qualifiée » sur tout affichage en lecture seule. Le compte A viendra après D11 et l'autorisation de persistance. Une base SIMULATION isolée et jetable est seulement étudiée : une note est présentée avant toute création |
| PostgreSQL du poste | L'horloge de WSL2 n'est pas qualifiée (D3 ouverte) : aucune suite PostgreSQL locale, la preuve PostgreSQL est la CI. Les créneaux D14 du 17/12 sur le conteneur jetable sont verts : 4.17b 909, mandat en vigueur 845, recette 898 |
| Sauvegarde | Le moratoire sur les worktrees reste en vigueur. D2 (sauvegarde) n'est pas faite. Elle reste exigée pour les branches locales et avant le H24. D2-CODE ne l'exige plus pour le code neuf, publié par PR, du calendrier et du gardien S |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucun `order_check` |

### Anomalies ouvertes (17/12)

- **C9** : reliquat de partiel non suivi (voir plus haut). Bloque tout ordre XM.
- **Calendrier** : aucun producteur sur `main`, donc toute entrée est refusée. L'ADR 0046 et le producteur sont à faire.
- **Âge de l'heure du serveur** : il n'est borné nulle part. Une proposition viendra en hypothèse nommée, sans code.
- **Codes d'erreur MT5** : `mt5/errors.py` nomme -10003 `RES_E_INTERNAL_FAIL_INIT` et -10004 `RES_E_INTERNAL_FAIL_CONNECT`. La grille v3 de la coordination ne trouve pas de source pour -10004 et donne deux sens à -10003. L'écart est signalé, pas encore corrigé.
- **Journal durable 1.7.3** : sur `main`, seule l'interface `CommandJournal` existe, et `dispatch.py` interdit tout branchement réel avant ce jalon. La branche locale `lot1/journal-durable-1.7.3` (`3f8fb8c`, base du 15/12) n'est pas publiable en l'état ; elle sera recréée depuis `main`.
- **Terminal R** : non installé. `config/demo/accounts.yaml` : absent ; le propriétaire le crée lui-même pour D11.

## Mise à jour V21-r1 (2026-12-15, vers 23:25 UTC)

| Élément | État |
| --- | --- |
| `main` | `60182bd3fa990063cb9b69b47f632fdba9c729aa`. Fusionnées par le propriétaire : n°67 (complément D12, 22:23 UTC, `e59b63a`), n°68 (continuité V20, 22:41 UTC). CI 5/5 après chaque fusion ; `integration-pg` sur `main` : 666 réussis, 0 échec. Tête Alembic `0012`, une seule tête. Aucune dépendance nouvelle |
| Décisions | Confirmation du propriétaire de 22:56 UTC : **E1** (D9 : ADR 0043 v5.1, addendum 1, erratum 1 `30dc779a…` ; implémentation hors ligne), **E2** (journal 1.7.3 et D6 `f50fe01`, à son rang, garde de provenance de `durable_readings`), **E3 voie A** (amendement n°2, bougies et ticks, EURUSD seul, hors ligne), **E4** (corrections P1 et P2 du gardien hors ligne ; protocole `14eead0` déposé pour revue), **E5a** (confidentialité `57754cb`), **E5b** (H-MODELS `fac4389`, `0ab2ee0`, prioritaire), **E5c** (import `633adfd`), **E5d** (registre des dépenses), conservation locale de `9af7a71` (faite, 115 références). **D11 : accordée (option A), exécution suspendue.** D2 et D3 ouvertes. Réponse du support XM consignée comme preuve écrite du propriétaire (hors dépôt) : autorisation de principe des EA, sans dérogation aux conditions générales, ni approbation des quotas, ni droit sur les données |
| Observation du compte A | **Suspendue.** Terminal portable préparé par le propriétaire ; build 6410 ; un seul processus `/portable` ; ports 22345 et 22346 fermés ; aucun EA attaché. Blocage : la case « Désactiver le trading algorithmique via l'API Python externe » est grisée et décochée quand le trading algorithmique est coupé ; hypothèse H-MT5-TRADEAPI-GREYED (non versée à `xm-facts.md` avant le diagnostic). Le lanceur `ec998c4` lit compte, positions, ordres et historique avant de vérifier ses motifs d'arrêt : une version qui s'arrête avant demanderait une nouvelle décision sur D11 |
| PostgreSQL structurel (D14) | Créneau 8 : garde du Lab au SHA actualisé, 259 réussis. Authentification de test temporaire en préparation |
| Prochaines PR | Voir `docs/NEXT_STEPS.md`, mise à jour V21-r1 |

## Mise à jour V20-r1 (2026-12-15, vers 21:25 UTC ; lire 21:21)

| Élément | État |
| --- | --- |
| `main` | `449887ab5ff1b6c7ee4b26c56cb8110f38ed0628`. Fusionnées par le propriétaire : n°58 (passerelle Anthropic, 18:59), n°59 (droits de `tia_ui`, `0012`, 19:16), n°66 (registre du chantier 1, 20:06), n°64 (continuité, 20:25), après n°63 et n°65. CI du push 5/5 après chaque fusion. Contenu fusionné identique au contenu vérifié (patch-id). Tête Alembic `0012`, une seule tête. Aucune PR ouverte au relevé de 21:14 UTC |
| Décisions | Confirmation du propriétaire du 2026-12-15 à 20:40 UTC (`docs/reports/2026-12-15-decisions-du-proprietaire.md`) : **D11 accordée, option A** (première observation du compte A, une exécution supervisée lancée par le propriétaire, mot de passe principal, droits rapportés, aucune autorisation de trading) ; **D12** (complément de preuve des droits de `tia_ui`, PR ciblée), **D13 et D13-b** (quatre références de conservation locales, 114 au total, posées à 21:15 UTC), **D14** (conteneur PostgreSQL jetable `tia-pg-structure`, port 5445) accordées ; **D9** : avis favorable à la v5.1 et à son addendum 1, erratum ciblé à présenter, aucun code normatif avant. Ouvertes : D2 (support de sauvegarde), D3 (créneau de l'horloge), erratum D9 |
| Observation du compte A | Accordée (D11, option A) ; **non exécutée**. Procédure de préparation de MT5 remise au propriétaire (hors dépôt). Portée corrigée : le lanceur appelle `open()` puis `close()`, jamais `batch()` : aucune comparaison de l'historique avant et après ; réglages lus une fois, au rattachement ; les journaux propres de MetaTrader ne sont pas des écritures de Trader IA ; le mot de passe principal n'est pas une restriction côté courtier. Lecture intégrale de l'historique tolérée cette fois seulement ; fenêtres bornées ensuite |
| PostgreSQL structurel | Conteneur jetable `tia-pg-structure` (postgres 16.15 épinglé, PGDATA en tmpfs, 1 Go, 2 processeurs, `trust`) créé à 21:16 UTC ; créneaux : D12, registre des dépenses, garde du Lab, journal des lectures (D6). Ne qualifie ni l'horloge ni le poste |
| Ordre des prochaines PR | Complément D12 ; `lot1/pr-preparation-envoi` ; garde du Lab (`0013`) ; `lot1/pr-contextes`, puis `lot1/pr-service-parcours` ; audit, indépendance, puis `lot1/reprise-n4-n10` (D4) ; confidentialité (V17-g) dès qu'elle est prête. Documentation seule à tout moment. Une PR à la fois |
| Rangs Alembic | 1 `tia_ui` (`0012`, fait) ; 2 garde du Lab (`0013`) ; 3 journal des lectures (D6) ; 4 confidentialité ; 5 registre des dépenses d'IA ; 6 gestion 0039 ; 7 familles du Lab (`docs/chantiers/COORDINATION.md` § 4) |

## Où en est-on (2026-12-15, V19-r1)

| Élément | État |
| --- | --- |
| `main` | `b5e3ca27d5c67cfdb151c994fe062bcf88722c9a` ; PR n°63 (identité du processus du terminal, 17:31:04 UTC) puis n°65 (codes de retour du n°11, 18:01:30 UTC, actualisée par « Update branch », même patch-id) fusionnées par le propriétaire, après n°62, n°60 et n°61. CI du push sur `ec998c4` : 5/5 ; sur `b5e3ca2` : en cours au relevé de 18:09 UTC. Tête Alembic `0011`, une seule tête |
| PR ouvertes (brouillons, base `main`) | **n°58** passerelle Anthropic, `2d817e5279ac6e22988cd4ca8e573bf00dcb6623` (V17-c), 6/6 à l'ancienne base, en retard sur `main`. **n°59** droits de `tia_ui`, `67dfbe2c570d9822452b9dc586c702c5159c94c0` (correctif du SQLSTATE 55000, D1, poussé à 18:03 UTC), CI en cours (`integration-pg` verte). **n°64** continuité (cette branche). Toutes en retard sur `main` : chacune s'actualise quand elle devient la prochaine à fusionner (quatre éléments) |
| Décisions | Confirmations V11, V13, V17 (15:12 et 15:46 UTC) et **V19 (17:32 UTC)** consignées mot pour mot (`docs/reports/2026-12-15-decisions-du-proprietaire.md`). V19 : **D1, D4, D5, D6, D7 et D8 accordées** (push de `67dfbe2` ; débits `b8d4d33` ; complément n°11 v2, blocage durable v2.1 sans levée d'EVIDENCE_MISSING, témoin v3 : code hors ligne ; protocole 1.11 v3, aucun ordre) ; D9 (n°6 v5.1) attend un addendum ciblé ; D10 fermée ; D11 (feu vert de l'observation A) présentée ; D2 (support) et D3 (créneau de l'horloge) à préciser par le propriétaire ; D12 et D13 nouvelles. Les lignes V14, V15 et V16 n'ont aucune valeur |
| Changement de SHA (V13-b, précisé en V16) | Une actualisation technique se prouve par quatre éléments ensemble : même patch-id, relecture du diff final contre `main`, dépendances vérifiées, cinq contrôles verts sur le nouveau SHA. Revue par Principal avant la sortie du brouillon |
| Moratoire sur les worktrees | Depuis le 2026-12-15 vers 13:15 UTC, après l'incident de 11:38 UTC (suppression de trois worktrees par un nettoyage trop large ; aucun commit perdu ; rapport dans l'espace de supervision). Aucune suppression, déplacement ni nettoyage de worktree ; ni `gc`, ni `prune`, ni suppression de branche ou de référence. Levée après l'essai de restauration réussi et sur accord écrit. **Protection faite (V17-d)** : `gc.auto 0` posé dans le dépôt local du poste le 2026-12-15 à 16:07 UTC (lu `0` depuis les 32 worktrees) ; 110 références locales `refs/conservation/2026-12-15/<sha>` créées à 16:08 UTC, une par sommet de l'annexe de l'incident, jamais poussées. Restent non joignables 3 commits plus récents, encore cités par un reflog. `maintenance.auto false` non décidé, non posé. Relevé : `git.autofetch` actif dans VS Code et Cursor (signalé, non modifié) |
| Univers | EURUSD d'abord ; US500 sous conditions ; or exclu pour A, B et C. A déterministe ; B et C en développement et simulation seulement |
| PostgreSQL du poste | `traderia_dev` en `0009` (déclaré) ; `0010` et `0011` non appliquées. Horloge de WSL2 non qualifiée : aucune suite PostgreSQL locale ; la CI est la preuve PostgreSQL. Mesure de l'horloge de Windows préparée (V17-h accordée en principe ; heure à donner par le propriétaire), veille exclue du calcul de dérive |
| Sauvegarde du code | **P0.** Relevé du 2026-12-15 13:18 UTC : 139 branches locales, 78 sans équivalent distant, 78 porteuses de commits absents de `origin` ; 110 sommets de commits non référencés. Gitleaks sur toutes les branches locales : 2 signalements dans des tests, faux positifs probables, absents de `origin`. Relevé de 14:46 UTC : 145 branches locales, 84 sans équivalent distant, 84 porteuses de commits absents de `origin` (ensembles différents). Plan prêt ; restauration à vérifier sur toutes les références, `refs/conservation/*` et `refs/remotes/*` comprises ; **support, jour et heure à préciser par le propriétaire** (V17-e) ; aucune archive à ce jour |
| Observation du compte A | Code sur `main` (n°57 et n°63) ; **non exécutée**. Demande de feu vert D11 (catégorie 3) déposée par la coordination : SHA `ec998c4ef9e6361658de233df245fa9fccdd8a54`, arbre détaché dédié, commande, critères d'arrêt, limites du contrôle par PID. Préalables du propriétaire non remplis : terminal portable non installé, `config/demo/accounts.yaml` absent |
| Budget d'exécution API | 0 USD. Réel verrouillé (ADR 0006). Aucun ordre, aucune connexion XM |

## Avancement par fonctionnalité

Échelle : **Conçue** (texte), **Développée** (code et tests hors ligne, sur une branche), **Intégrée** (sur `main`, 5/5),
**Qualifiée** (preuve XM démo), **Opérationnelle**. Aucune fonctionnalité n'est qualifiée ni opérationnelle.

| Fonctionnalité | Niveau | Où |
| --- | --- | --- |
| Contrats, configuration, coffre, journaux, audit, CLI (1.0 à 1.2) | Intégrée | `main` |
| Collecte et séparation des données (1.5) | Intégrée | `main` |
| Risk Engine, Compliance Engine, commandes signées (1.6 parties 1 et 2) | Intégrée | `main` |
| Arrêt d'urgence | Intégrée | `main` (PR n°54) |
| Gardien MQL5, passerelle à envoi unique, sorties dues (1.7.1, 1.7.2, 1.8) | Intégrée | `main` (PR n°56) ; gardien non chargeable avant le n°10 et AC1-25 ; passerelle non branchable avant 1.7.3 |
| Mode observation du compte A | Intégrée | `main` (PR n°57, identité du processus PR n°63) ; première lecture sur feu vert distinct (D11, catégorie 3), non exécutée |
| Journal durable des commandes (1.7.3) | Développée (parties 1 et 3, premier changement) | `lot1/journal-durable-1.7.3` `3f8fb8c`, locale ; partie 2 (SQL) au rang 7 ; prérequis de tout branchement |
| Limites d'entrée signées (n°1), gestion 0039 (n°3), politique de débits v2 (n°4 et n°10) | Développée | `lot1/prix-limite`, `lot1/gestion-0039`, `lot1/politique-debits-v2`, locales |
| Registre, préparation d'envoi, contextes, service de contrôle | Développée | quatre branches empilées du chantier 1, locales |
| Codes de retour qui ne prouvent pas l'absence d'exécution (n°11) | Intégrée | `main` (PR n°65) ; complément v2 en code hors ligne (D5) ; qualification de tous les codes restants avant le premier ordre XM |
| Laboratoire : registre, preuves, backtest (2.1 à 2.5) | Intégrée | `main` ; corrections 2.5 sur `main` (PR n°60) ; garde du budget de variantes (`fa11ae6`) : migration au rang 2, numéro tête + 1 à l'atterrissage |
| Laboratoire : familles, qualité des données, version du moteur, expositions | Développée | branches `lot2/*`, locales |
| Passerelle de modèles, budgets d'IA (`0008`) | Intégrée | `main` |
| Passerelle Anthropic | Intégrée | `main` (PR n°58) ; sans connexion fournisseur, sans clé réelle, sans dépense ; hypothèse « 429, 503 et 529 non facturés » à corriger ou qualifier avant toute activation réelle |
| Autorisation de dépense d'IA, premier mode (n°7) | Développée | pile locale du chantier 3 (`3af69bd`, `81db590`) ; migration et version de `SignedEnvelope` non réservées ; dépend de la n°58 |
| Sources en quarantaine (`0011`) | Intégrée | `main` ; non appliquée |
| Interface : lecture locale (4.1, 4.2) | Intégrée | `main` |
| Droits minimaux de `tia_ui` | Intégrée | `main` (PR n°59, migration `0012`, non appliquée à `traderia_dev`) ; complément de preuve D12 en PR distincte |
| Confidentialité des cinq tables de comptes | Conçue | textes v2 du chantier 4 ; code hors ligne accordé (V17-g, rang 3), local, à partir de la tête de la n°59 |
| Blocage durable des pertes (n°6) | Conçue | v3 refusée ; v5 déposée (SHA-256 `7648d023…`), fiche de décision déposée ; non approuvée |
| Sauvegarde chiffrée hors du poste | Conçue | inventaire fait ; archives et restauration à faire (V13-f) |
| Trader A, B, C | Conçue | aucune stratégie qualifiée |

## Jalons (historique, état au 2026-12-08 sauf mention)

| Jalon | État |
| --- | --- |
| Cadrage, kit 0.1.0 et 0.2.0 | Terminé (commit `2d99d4a`) |
| Audit Claude Code Online | Terminé ; `docs/reports/2026-12-06-audit-claude-code-online.md` |
| 1.0 Socle du dépôt et gel des contrats | Fusionné (PR n°4, version 0.3.0) |
| 1.1 Configuration, coffre-fort, horloge, journaux, audit, CLI | Fusionné (PR n°6) ; S2 partiellement validée |
| 1.2 Stockage | **Fusionné (PR n°7) — jalon clos** |
| 1.3 Port courtier, double de test, provenance | **Fusionné (PR n°11, `81ec0c9`)** ; contrôles intégrés vérifiés sur `main` |
| 1.4 Connecteur MT5 | **Fusionné** : partie A (PR n°14), partie B (PR n°18, `f0f460a`) ; première connexion en lecture seule au compte A autorisée par le propriétaire le 2026-12-07, après vérification des prérequis |
| 1.5 à 1.12 | Chantier 1 (worktree `tia-lot1`) ; **1.5 fusionné (PR n°28)** ; **1.6 autorisé hors ligne** le 2026-12-08 (FakeBroker, aucun passage opérationnel) |
| Lot 2 (2.1 à 2.8) | Chantier 2 (worktree `tia-lab`) ; 2.1, 2.2 et **2.3 fusionnés** (PR n°13, n°16, n°23 ; `0002` et `0006` appliquées) ; **2.4 en cours** (`lot2/jalon-2.4`) |
| Lot 3 (3.1 à 3.8) | Chantier 3 (worktree `tia-intelligence`) ; **3.1 fusionné (PR n°19)** ; cadrage du 3.2 (sources financières) et ADR 0038 validés par le propriétaire ; `0005` (budgets d'IA) revue |
| Lot 4 (4.1 à 4.7) | Chantier 4 (worktree `tia-interface`) ; **4.1 fusionné (PR n°24)**, captures hors du dépôt ; plan 4.2 validé sur le principe (API locale en lecture seule, rôle dédié, aucune route d'écriture, aucun identifiant du courtier exposé) |
| Lots 5 à 8 | Après les portes ; attribution : `docs/chantiers/COORDINATION.md` §1 |

## Décisions du propriétaire consignées

- 2026-12-06 : corrections C1 à C8 et ADR 0022 à 0025 validées sur le principe. Numérotation 0026 et suivantes
  reconstituée : 0026 double verrou du réel, 0027 gardien et mandat, 0028 objectifs et limites de perte, 0029
  environnement local. Acceptation formelle des ADR au gel.
- PostgreSQL 16 dans Docker ; PostgreSQL 18 existant conservé intact ; aucune installation sans accord ; pas de VPS
  pour l'instant.
- 2026-12-06 (revue avant gel) : installation de GitHub CLI et de Gitleaks autorisée et faite ; PostgreSQL 16 validé
  dans Docker (démarrage au jalon 1.2) ; ouverture de la PR autorisée ; `.wslconfig` : proposition à présenter avant
  toute modification ; S1 à S3 à préparer, MT5 installé plus tard ; orientation validée provisoirement.
- 2026-12-06 (finalisation du jalon 1.0) : les 8 corrections complémentaires sont validées. Décisions :
  - aucune fusion automatique : le propriétaire valide chaque PR après la CI et le rapport ;
  - PostgreSQL : port 5434 validé, volume dédié, image épinglée, 1 Go et 2 processeurs ; démarrage au jalon 1.2 ;
  - WSL2 : principe validé (6 Go, 4 processeurs, 2 Go d'échange, récupération de mémoire), sauvegarde préalable,
    aucun redémarrage de WSL2 ou de Docker sans autorisation explicite ;
  - S1 à S3 définies par le propriétaire (session 0 et RDP ; `keyring` et DPAPI ; plusieurs processus sur un
    terminal). Le repli de S1 est soumis à une analyse de sécurité. Le poste passe d'abord, puis le VPS ; aucune
    réussite sans preuve ;
  - trois expériences de démo indépendantes (A déterministe, B hybride, C agent), chacune avec 100 USD virtuels,
    son mandat et son budget, plus une vue consolidée sans double comptage ;
  - en réel, un compte par mandat et un budget global de perte couvrant tous les mandats réels (ADR 0030).
- 2026-12-06 (validation définitive) :
  - gel des contrats v1, ADR 0022 à 0030 et version 0.3.0 validés, sous réserve de la CI de la PR n°3 (condition
    remplie) ;
  - protection de `main` autorisée et appliquée, sans approbation exigée ;
  - A, B et C : 100 USD de capital virtuel et 100 USD de budget de perte chacune, conditions comparables, coûts
    communs comptés une fois ; aucun budget réel autorisé ;
  - WSL2 : paramètres validés, application reportée avant le jalon 1.2 ;
  - PostgreSQL 16 dans Docker, port 5434 : confirmé définitivement ;
  - plan du jalon 1.1 en huit étapes validé, avec tests de redémarrage, persistance, rotation, expiration, rejeu et
    concurrence.
- 2026-12-06 (clôture du jalon 1.0 et lancement du 1.1) :
  - visibilité : cible GitHub Pro, puis dépôt privé. Le propriétaire vérifie lui-même son abonnement ; la visibilité
    ne change pas sans sa confirmation ; les protections actuelles sont conservées ;
  - mandats A, B et C harmonisés : mêmes conditions initiales, seule l'intelligence de décision diffère, et C garde
    sa liberté de décision. Deux modes, la comparaison contrôlée et la recherche libre isolée, dont les résultats ne
    sont jamais mélangés (ADR 0031, proposée). Aucun mandat ni budget de perte réel n'est autorisé ;
  - migration Gitleaks v3 validée (PR n°5) ;
  - jalon 1.1 en huit étapes, tests d'abord. S2 est autorisée sur le poste Windows quand les prérequis et
    autorisations sont réunis, sans autre modification du système ; WSL2 reste inchangé jusqu'au jalon 1.2 ;
  - priorité aux composants opérationnels plutôt qu'à la prolongation du cadrage et des revues générales.

- 2026-12-06 (validation du jalon 1.1 et préparation du 1.2) :
  - fusion des PR n°5 puis n°6, dans cet ordre, par le propriétaire seulement, après Linux, Windows et Gitleaks
    verts sur le dernier commit ;
  - ADR 0031 acceptée. L'agent IA n'est jamais limité aux décisions des algorithmes déterministes ;
  - activation des mandats (ADR 0032) :
    - démo : le premier mandat et chaque nouveau mandat expérimental prennent effet à réception, après signature,
      conformité et validité ; l'anti-rejeu et les autres contrôles restent obligatoires ;
    - réel : délai de 24 heures pour le premier mandat et toute hausse de risque ; une baisse ou un arrêt d'urgence
      prennent effet immédiatement ;
    - aucun changement de mode, de mandat ou de compte ne contourne les protections du réel, qui reste verrouillé ;
  - S2 complète : principe d'un compte local dédié et d'une tâche planifiée temporaire validé, identifiants fictifs,
    commandes présentées avant exécution, pas de redémarrage sans autorisation, nettoyage après validation ;
  - clé du propriétaire : espace sécurisé hors de tout dépôt, phrase de passe saisie par le propriétaire, clé privée
    jamais dans git, chez Claude, dans un journal, sur le VPS ni accessible aux services ;
  - échec intermittent gardé comme anomalie ouverte. Un nouvel échec touchant l'intégrité des données, le budget de
    perte ou les signatures est bloquant jusqu'à résolution ;
  - audit : garanties et limites documentées ; une chaîne de hachage n'est pas une garantie absolue (ADR 0033) ;
  - actions Node 20 du job `quality` : migration autorisée, sans réduire aucune exigence ;
  - branche locale de sauvegarde supprimable après vérification (faite, branche supprimée) ;
  - WSL2 : inventaire et conséquences d'abord, arrêt seulement sur autorisation explicite ;
  - jalon 1.2 autorisé après la fusion du 1.1 : PostgreSQL 16 dans Docker (port 5434, volume dédié, image épinglée,
    1 Go, 2 processeurs) ; une seule source de vérité par catégorie de données.

- 2026-12-06 (validation définitive du 1.1 et lancement du 1.2) :
  - travaux du 1.1, corrections de CI et 447 tests validés ; passage au 1.2 sans nouvelle revue générale ;
  - ADR 0033 acceptée : vérification par point de contrôle externe conservée ; point de contrôle authentifiable,
    protégé contre la modification et indépendant du stockage contrôlé ; le journal chaîné n'est jamais présenté
    comme une protection absolue ;
  - dépôt git du profil : confirmer l'absence d'éléments utiles, identifier le vrai dépôt d'Epicure, proposer un
    déplacement réversible du seul dossier `.git` hors de tout dépôt ; **rien n'est déplacé sans confirmation** ;
  - S2 : accompagnement étape par étape, console élevée, secrets fictifs, compte temporaire au strict nécessaire ;
    redémarrage fait par le propriétaire ; S2 partiellement validée tant que toutes les preuves ne sont pas réunies ;
    répétée sur le VPS ;
  - clé `owner-2026` dans `C:\TraderIA-Secure` validée ; phrase de passe saisie par le propriétaire ; clé privée jamais
    lue, affichée, enregistrée ni transmise ; seule la clé publique entre dans le dépôt ;
  - WSL2 (6 Go, 4 processeurs, 2 Go d'échange, récupération de mémoire si compatible) : inventaire et plan d'abord,
    sauvegarde conservée, **aucun redémarrage de WSL2 ou de Docker sans confirmation** ;
  - PostgreSQL 16 : Docker, port 5434, localhost seulement, volume dédié, image épinglée par empreinte, 1 Go,
    2 processeurs ; port vérifié avant démarrage ; PostgreSQL 18, ses bases et les conteneurs des autres projets
    inchangés ; aucun mot de passe dans git ; procédures de démarrage, arrêt, sauvegarde et restauration ;
  - jalon 1.2 : schéma, migrations, rôles, intégrité, transactions, idempotence, concurrence, registres, files
    (garanties des files distinctes du « au plus une fois » chez XM), données de marché sans biais d'anticipation
    (données fictives toujours identifiées), sauvegarde et restauration testées ;
  - échec intermittent : point de vigilance, non bloquant sauf élément nouveau touchant l'intégrité ou la sécurité ;
  - à la clôture du 1.2 : interfaces, dépendances, prompts de quatre chantiers (connecteur XM/MT5, Research Lab,
    Market Intelligence Engine et AI Trader, interface), stratégie de branches et de worktrees, estimation des
    ressources ; jamais plusieurs services lourds en même temps sans tenir compte des ressources du poste ;
  - aucune fusion automatique ; mode réel intégralement verrouillé ; objectif : accélérer en gardant les garanties.

- 2026-12-06 (reprise après interruption, session de coordination) :
  - améliorations des points de contrôle signés et des preuves de migration validées ; sur le poste, support
    externe indépendant (clé USB) validé ; seuil de fraîcheur de 26 heures accepté pour cette phase, **à réévaluer
    avant tout mode réel** ; pour le VPS, étude d'un stockage indépendant, automatisé, chiffré, versionné et
    immuable, **sans souscription sans accord** (`docs/reports/2026-12-06-etude-checkpoints-vps.md`) ;
  - le chantier 1 couvre tout le reste du lot 1 (1.3 à 1.12, dont 1.6) ; les interfaces critiques entre le contrôle
    et l'AI Trader sont coordonnées par la session principale ; aucun composant d'IA ne contourne le contrôle ;
  - `traderia.collect` intégré aux règles d'import ;
  - démarrage : coordination, chantier 1, chantier 2 ; chantiers 3 et 4 progressivement ; Opus pour
    l'architecture, la sécurité et les mécanismes intelligents, Sonnet quand la tâche le permet ;
  - S2, clé `owner-2026`, WSL2 : accompagnement repris, rien sans accord ; aucune nouvelle clé si l'actuelle est
    valide ; jamais la clé privée ni la phrase de passe ;
  - priorité : connecteur XM, AI Research Lab, puis Market Intelligence Engine et AI Trader ; aucune fusion
    automatique ; mode réel verrouillé.
- 2026-12-06 (validation de la coordination) :
  - dossier de lancement, quatre prompts, répartition et worktrees validés ; PR n°8 fusionnée par le propriétaire ;
  - démarrage des chantiers 1 (jalon 1.3) et 2 (jalon 2.1) dans leurs worktrees, par de nouvelles sessions ouvertes
    par le propriétaire ; chantiers 3 et 4 progressivement ;
  - la session principale coordonne seulement (avancement, architecture, interfaces, migrations, dépendances, PR,
    conflits, intégration, critères d'acceptation, documentation globale) et n'implémente pas les jalons attribués ;
  - WSL2 : application autorisée et faite ;
  - S2 et clé `owner-2026` : obligatoires avant la validation des environnements qui en dépendent, sans bloquer les
    développements indépendants ;
  - MT5 et compte de démo A : accompagnement ; aucune opération réelle ;
  - stockage distant immuable retenu pour le VPS ; fournisseur choisi plus tard après comparaison ; aucun abonnement.
- 2026-12-06 (validation des premiers travaux des chantiers 1 et 2) :
  - provenance : séparation stricte `SIMULATED` / `EXTERNAL_HISTORICAL` / `XM_DEMO` / `XM_REAL` ; les objets
    synthétiques restent dans les tests et n'atteignent ni les données opérationnelles, ni les statistiques, ni les
    certificats (ADR 0034 proposée : contrats v2, type d'environnement de la base, migration `0003`) ;
  - gel des contrats `lab` soumis à ajustements (ADR 0035 proposée : portée, validité et rejeu de `RegimeState`, pas
    de connaissance rétroactive, provenance la plus faible) ;
  - données FTMO : recherche préliminaire seulement, sous réserve des droits ; documentation complète (dépôt, version,
    licence, droits, provenance, couverture, qualité, écarts avec XM) avant tout téléchargement ou import définitif ;
    jamais présentées comme des données XM ;
  - chantier 4 : outils de conception `impeccable`, `emil-design-eng`, `taste-skill` (pages vitrines seulement) en
    complément des exigences du projet, disponibilité vérifiée avant usage, aucune donnée sensible transmise ;
  - ressources : chantiers 1 et 2 prioritaires ; une seule suite complète PostgreSQL à la fois ; aucun processus
    utilisateur fermé sans accord ;
  - intégration : PR 1.3, puis PR 2.1 rebasée, puis contrats v2 et migration `0003` ; aucune fusion automatique.
- 2026-12-06 (validation des ADR 0034 et 0035) :
  - ADR 0034 acceptée. Exigences ajoutées :
    - versions explicites et compatibilité documentée ;
    - aucune modification silencieuse des documents signés ;
    - préservation des données et des preuves de provenance ;
    - tests contre la contamination des statistiques et de la qualification prospective.
  - ADR 0035 acceptée : huit contrats, gel à la fusion de la PR 2.1. Exigences ajoutées :
    - suivi global des échantillons scellés, identifiés par leur contenu ;
    - les données simulées soutiennent des conclusions techniques ou des hypothèses synthétiques, jamais une
      affirmation de rentabilité sur les marchés réels.
  - Ordre d'intégration validé : PR n°10, n°11, puis PR 2.1 (n°10 et n°11 fusionnées).
  - Migration `0002` confirmée pour le jalon 2.2. Une migration appliquée dans un environnement persistant ne se
    modifie plus sans procédure explicite.
  - FTMO : pas de téléchargement. La vérification des droits est terminée (rapport du 2026-12-06), et elle ne bloque
    pas le laboratoire. Les données XM sont prioritaires dès qu'elles sont accessibles.
  - Chantier 3 : démarrage effectif préparé sans attendre la fin du connecteur.
  - Chantier 4 : `emilkowalski/skill`, `impeccable` et `taste-skill` maintenus dans ses instructions.

- 2026-12-07 (intégration des PR n°12 à 14 et lancement du chantier 3) :
  - ordre de fusion n°12, n°13, n°14 validé et exécuté par le propriétaire ; aucune nouvelle revue générale ;
  - contrats v2 à poursuivre immédiatement, garanties de l'ADR 0034 maintenues ;
  - signature propriétaire des décisions de statut des stratégies : décision, stratégie et version exacte,
    empreinte, période de validité, anti-rejeu ; une autorisation de démo n'est jamais une autorisation de réel
    (ADR 0036) ;
  - migration `0002` validée selon les conditions convenues avec le chantier 2 ; principe de la `0003` validé ; le
    développement n'attend pas l'application, aucune migration n'est appliquée avant ses prérequis, aucune migration
    appliquée dans un environnement persistant n'est modifiée ;
  - protection entre flux de prix validée et étendue (courtier, symbole, source, unité de temps, transformation) pour
    les affirmations de marché et de rentabilité ; comparaisons techniques entre courtiers permises ; équivalences
    déclarées, justifiées, versionnées, vérifiables, jamais déduites des noms (ADR 0035 § 2.7) ;
  - source FTMO **abandonnée** : aucun téléchargement, nouvel import ni usage opérationnel ; résultats dépendants de
    `research/sim_v2` (et `sim_v3`) tracés mais jamais utilisés comme preuve de qualification ou de rentabilité ;
    reconstruction future sur des données aux droits établis, XM d'abord ;
  - chantier 3 démarré au jalon 3.1 sans attendre 1.4 ni 2.2, contrats et interfaces indépendants de MT5 d'abord ;
  - trois chantiers actifs en développement, tests lourds coordonnés ; chantier 4 engagé progressivement, ses trois
    outils de conception maintenus ;
  - accompagnement poursuivi (MT5 et MetaEditor, compte de démo A, première connexion en lecture seule, S2,
    sauvegarde et restauration de `owner-2026`) ; rien n'est considéré comme fait sans preuve.

- 2026-12-07 (intégration des PR n°15 et 16, validation du chantier 3) :
  - fusion de la PR n°15 validée et faite par le propriétaire ; PR n°16 fusionnée par lui quand tous les contrôles
    sont verts ; aucune fusion automatique ;
  - ordre des migrations confirmé : `0002` registre du laboratoire, `0003` séparation des environnements, `0004`
    journal des budgets de requêtes XM ; chaîne Alembic vérifiée avant chaque application ; `0002` appliquée par la
    coordination après fusion de la PR n°16, avec sauvegarde vérifiée et contrôles, puis déclaration des périodes
    FTMO ; aucun service opérationnel de collecte ou de qualification avant les protections de provenance ;
  - ADR 0036 validée : vérification cryptographique effective par les consommateurs ; signature liée à la version
    et à l'empreinte exactes, anti-rejeu ; validité du document distincte de la durée de l'autorisation ; une
    décision de statut n'est ni une qualification statistique ni une autorisation de réel ;
  - chantier 3 : cadrage du 3.1 validé et implémentation autorisée ; ADR 0037, D1, interfaces communes du noyau, gel
    de `models` et `CostEntry`, contrats `intelligence` et `decisions` en brouillon, règles d'import, budgets ; revue
    indépendante des changements transversaux ; vigilance sur la concurrence, la réservation des budgets, la
    confidentialité et le biais temporel des modèles ; les règles d'import ne remplacent pas l'isolation au
    déploiement ;
  - trois chantiers actifs, tests lourds coordonnés ; chantier 4 préparé sur les composants indépendants des API ;
    instructions des trois outils de conception conservées ; accompagnement MT5, S2 et clé poursuivi.
- 2026-12-07 (validation des décisions et poursuite des chantiers) :
  - fusion des PR n°16 et n°17 validée après les quatre contrôles ; `0002` appliquée à `traderia_dev` selon la
    procédure (chaîne Alembic, sauvegarde et restauration, application, contrôles, déclarations FTMO) ; ordre
    suivant `0003`, `0004`, `0005` ;
  - passerelle de modèles : **REST + `httpx` validé définitivement** plutôt que les SDK ; six corrections du 3.1,
    gel de `models` et `CostEntry` et ouverture de la PR validés ; **appels payants toujours interdits** ;
    exigences maintenues (budgets, concurrence, nouvelles tentatives, coûts incertains, confidentialité, isolation
    future du service) ;
  - mode dégradé XM : **décision au jalon 1.6** ; aucune réserve locale de requêtes d'ici là ; étude aux jalons 1.6
    et 1.7 d'un mode strictement limité aux opérations dont la réduction du risque est démontrable ; toute
    augmentation du risque interdite en mode dégradé ; conception tenant compte de l'état réel des positions, des
    signatures, des limites de requêtes, de l'audit, des ordres d'issue inconnue et du gardien MQL5 ;
  - ADR 0034 précisée : les données de marché simulées ne soutiennent aucune conclusion sur les marchés réels ;
    l'exécution simulée d'un backtest reste autorisée ; le résultat distingue les deux ; un backtest historique
    n'est pas une qualification prospective ; plan du jalon 2.3 validé ;
  - visibilité temporelle : option C confirmée ; documenter la différence entre l'instant d'insertion et la
    visibilité après validation de la transaction ; test de transaction concurrente à l'intégration des interfaces
    de lecture et de la mémoire de décision ;
  - décisions signées : mécanisme validé ; en cas de chaîne invalide, dernier statut vérifié affiché à titre
    informatif seulement, état d'intégrité dégradée, alerte et blocage des nouvelles entrées de la stratégie
    jusqu'à résolution (ADR 0036 point 9), intégré au contrôle prévu avant le 1.6 ;
  - suite sans nouvelle revue générale : connecteur et collecte (chantier 1), backtest 2.3 (chantier 2), passerelle
    puis sources au 3.2 (chantier 3), interface au gré des ressources (chantier 4).

- 2026-12-07 (après-midi), décisions du propriétaire :
  - PR n°19, n°20 et n°21 intégrées après vérification de leurs quatre contrôles ;
  - `traderia_dev` en `OPERATIONAL`, destinée aux véritables observations XM en démonstration, **sans aucune
    autorisation de trading réel** ; tests et simulations sur des bases séparées ; aucun effacement ni changement
    artificiel de provenance ;
  - migrations développées indépendamment quand c'est possible, chaîne Alembic cohérente (une seule tête) avant
    intégration et application ; numéros fixés par l'ordre réel d'arrivée sur `main` ;
  - laboratoire : règle des coûts XM et exceptions prudentes (glissement, liquidité) validées ; option C et
    visibilité après validation de transaction validées, avec **preuve de visibilité effective ou borne prudente
    après validation** pour `0006`, et tests de transactions concurrentes, lentes, annulées et de lecture sur
    instantané antérieur ;
  - plans 1.5, 2.3, 3.2 (et ADR 0038) et orientation UX/UI du 4.1 validés ; contrôle CI dédié à l'interface à
    préparer sans diminuer les contrôles existants ; binaire supplémentaire d'impeccable non autorisé (guides
    utilisables) ;
  - trois comptes de démo XM : A (MT5 Ultra Low Standard), B et C (MT5 Standard), 100 USD virtuels chacun, 300 USD au
    total ; numéros de compte dans la configuration locale seulement ; mots de passe saisis par le propriétaire ;
    aucun compte créé, supprimé ni modifié sans son accord ; Netting jamais accepté par changement de contrat ;
  - première connexion Python **en lecture seule** au compte A autorisée après vérification des prérequis, mot de
    passe investisseur de préférence, aucun ordre même en démonstration, aucune collecte volumineuse avant validation
    du stockage et des migrations ;
  - installation MT5 actuelle conservée jusqu'à la validation de l'instance portable dédiée
    (`C:\TraderIA\terminals\xm-demo-a`, puis `-b` et `-c`) ; installation officielle XM en mode portable autorisée si
    nécessaire ; serveurs MCP internes à désactiver par une méthode officielle ;
  - D: réservé aux données financières et aux sauvegardes, protections contre la saturation ; aucun fichier personnel
    supprimé, déplacé ni compressé ; `traderia_restore_20261207` conservée.

- 2026-12-07 (soir), décisions du propriétaire :
  - PR n°22, n°23 et n°24 fusionnées par le propriétaire après les quatre contrôles verts (et sa revue UX/UI pour la
    n°24) ;
  - contrôle `ui` obligatoire **sur le principe**, après son premier passage réussi et la vérification de son
    fonctionnement ;
  - jalon 2.4 : bibliothèque standard Python avec tests d'exactitude contre des références publiées (PR dédiée si
    SciPy devient nécessaire) ; reproduction limitée aux simulations indépendantes des données FTMO ; plan 2.4 et
    exigences complémentaires validés ;
  - migrations intégrées selon leur ordre réel de fusion, sans imposer les numéros provisoires ; `0006` appliquée
    après sauvegarde, restauration vérifiée et contrôle des hypothèses de visibilité ;
  - ADR 0038 validée définitivement ; chantier 3 autorisé à pousser et ouvrir sa PR ;
  - plan 4.2 validé sur le principe ; intégration conditionnée à la validation du 4.1.

- 2026-12-08, décisions du propriétaire :
  - `ui` ajouté aux contrôles obligatoires de `main-protegee` (appliqué, quatre contrôles existants conservés) ;
  - `0007` appliquée à `traderia_dev` après fusion de la PR n°27 (fait) ; trous 0004 et 0005 conservés ;
    chantier 3 autorisé à rebaser, renuméroter en `0008` (confirmé par la coordination) et publier sa PR ;
  - budget d'IA payant toujours à 0 ; avant toute activation, lien vérifiable entre autorisation de dépense
    approuvée, configuration déployée et identité du service (une modification YAML seule ne suffit pas) ;
    limites de confiance documentées par le chantier 3, sans chantier transversal ;
  - lecture XM : feu vert seulement après absence des écoutes 22345 et 22346, Algo Trading et « Trading » de
    l'assistant IA désactivés, `accounts.yaml` conforme et ignoré, coffre présent sans lecture du secret,
    `traderia config check` ; levier vérifié sans correction automatique ; aucun ordre, aucun `order_check`,
    aucune collecte intensive ; second feu vert coordonné séparément ;
  - 4.2 validé (tranche verticale API et écran de santé réels, sans faux direct ; droits `tia_ui` minimaux) ;
  - 1.6 hors ligne autorisé avec FakeBroker après stabilisation des PR ; passage opérationnel interdit ;
  - créneaux PostgreSQL : un chantier à la fois ; la coordination accorde désormais chaque créneau avec une
    heure d'expiration ; les tests unitaires hors PostgreSQL ne sont jamais bloqués.

- 2026-12-08 (après-midi), décisions du propriétaire :
  - ADR 0039 validée en principe (`ManagementCommand` v2 et décision de gestion dédiée) avec lien signé au compte,
    au mandat, à la position et à une photographie ; risque après ≤ risque avant ; réévaluation à l'exécution ; durée
    de vie bornée, 60 s par défaut ; usage unique atomique ; documents v1 historiques lisibles ; sorties d'urgence
    indépendantes jamais bloquées par cette chaîne ;
  - refus par défaut des nouvelles positions opposées dans un même compte et symbole, à formaliser dans une ADR et
    une configuration versionnée, sans empêcher la fermeture ni la réduction d'une position existante ;
  - règles A/B/C et refus d'entrée sans calendrier fiable conservés ; proposition d'une politique de calendrier MT5
    (droits, interface, fraîcheur, couverture, fenêtres, seuils, fuseaux, critères de fiabilité) à soumettre avant
    toute fixation ; aucune connexion ni achat ;
  - publication des branches 3.2-b et 4.2 autorisée après rebase, revue et suite applicable ; aucune fusion par
    Claude ;
  - ajout de `tests/unit/test_lab_validation_decision.py` seul à la liste fermée `XM_DEMO`, avec la permission
    locale accordée par le propriétaire dans la session du chantier 2 ;
  - priorité absolue : première lecture bornée du compte A, puis parcours vertical lecture réelle et FakeBroker de
    bout en bout avant toute demande d'autorisation d'ordre ;
  - créneaux PostgreSQL stricts : une commande précise par créneau, libération à la fin de la commande, aucune
    exécution concurrente, aucun accès des chantiers aux bases persistantes.

## Résultats de vérification réellement exécutés (poste Windows, 2026-12-06)

Coordination, PR n°8 : quatre contrôles verts sur `14237ed` ; localement 584 réussis et 1 ignoré, ruff, mypy, 9
contrats d'import. Après application de WSL2 : empreintes des 45 tables identiques, 100 tests d'intégration réussis.

CI de `main` après la fusion de la PR n°7 (`cf98422`, exécution 47688020026) : quatre contrôles verts ; journaux lus :
Windows 584 réussis et 1 ignoré, Linux 580 réussis et 5 ignorés (DPAPI), `integration-pg` 100 réussis, aucun ignoré.

Jalon 1.2 (branche `lot1/jalon-1.2`, avant envoi) :
- `pytest -m "not demo"` : 564 réussis, 1 ignoré (ordre aléatoire, plusieurs passages) ; dont 90 tests
  d'intégration sur le conteneur `traderia-pg16` (bases jetables) ;
- couverture 93 % ; porte : `src/traderia/control/` à 100 % de 58 branches ;
- ruff et format propres ; mypy strict (118 fichiers) ; lint-imports : 7 contrats respectés ; 72 schémas inchangés ;
- Gitleaks : historique `origin/main..HEAD` et dossiers du projet sans fuite ;
- rôles de service : connexion avec le mot de passe du coffre vérifiée (`tia_ui`, `tia_exec`), écriture interdite
  refusée par la base.


Finalisation du jalon 1.1 (branche `lot1/jalon-1.1`, avant envoi, commit `9cf49be` plus documentation) :
- `uv lock --check` ;
- `pytest -m "not demo" --cov` : 447 réussis, 1 ignoré, couverture 96 % ;
- porte de couverture : `src/traderia/control/` à 100 % de 58 branches ;
- ruff et format propres ; mypy strict (93 fichiers) sans erreur ; lint-imports : 7 contrats respectés ;
- 72 schémas inchangés ;
- Gitleaks : historique `origin/main..HEAD` et dossiers du projet sans fuite ;
- sonde S2 complète : phases `write`, `read`, `rotate`, `failures`, `cross-read` et `cleanup` sous le compte du
  propriétaire, dans un dossier temporaire. Aucune valeur factice dans les fichiers. Ce n'est **pas** S2 complète,
  qui exige le compte dédié.

Échec de la CI de la PR n°6 sur `9a8160e`, corrigé dans `d8a6cbb` sans baisser aucun seuil :
- Linux : couverture des branches de `control/` à 92,6 % (seuil 95 %), porte non lancée localement. Ajout de tests
  et retrait d'une vérification morte : 100 % ;
- Windows : `icacls` rendait 0 sans retirer l'héritage sur le runner. Remplacé par l'API Windows native, avec
  relecture et échec fermé.

Première version du jalon 1.1, avant ces corrections :
- `uv lock --check` ;
- `pytest -m "not demo" --cov` : 428 réussis, 1 ignoré (refus DPAPI hors Windows), couverture 96 % ;
- ruff et format propres ; mypy strict (88 fichiers) sans erreur ; lint-imports : 7 contrats respectés ;
- 72 schémas inchangés ;
- Gitleaks sur l'historique de la branche : aucune fuite ;
- sonde S2 : code de sortie 0 sous le compte interactif.

Un échec intermittent unique, non reproduit en 21 passages, est signalé dans le rapport (§4, risque 5).

Fin du jalon 1.0 : CI de la PR n°4 verte sur `ac06403`, et CI de `main` (`0dd72c1`) verte. Sur `main` : version
0.3.0, ADR 0022 à 0030 acceptées, 55 contrats figés et 15 brouillons.

Après le gel 0.3.0 (branche `lot1/jalon-1.0-gel`) : 320 tests réussis, couverture 98 % ; ruff, format, mypy strict,
lint-imports (7) propres ; 70 schémas inchangés ; Gitleaks sans fuite.

## Anomalies ouvertes

Voir `docs/NEXT_STEPS.md` pour l'ordre de traitement.

Nouvelles au 2026-12-15 :

- **Codes de retour qui peuvent masquer une exécution** (constat du chantier 1, `lot1/constat-codes-retour` `0923f25`) :
  `REFUSED_RETCODES` (`core/ports.py`) contient CANCEL et ORDER_CHANGED ; POSITION_CLOSED, CLOSE_ORDER_EXIST et LOCKED sont
  aussi à reclasser. Une entrée au marché qui reçoit CANCEL ou LOCKED devient REJECTED sans réconciliation, et la suivante
  peut partir : double ordre possible. **Bloquant avant tout premier ordre**, même en démo. Texte à soumettre ; aucune
  liste changée.
- Réponse illisible **après** `order_send` : l'issue devient bien `UNKNOWN`, mais l'exception n'est pas typée et la
  session n'est pas marquée perdue (P2).
- Fusion empilée : la PR n°55 a été fusionnée dans `lot1/pr-arret-urgence` au lieu de `main`. Réparation : PR n°56.
  Règle : une PR dont la base n'est pas `main` reste en brouillon.
- Branches locales non sauvegardées hors du poste.
- Horloge de WSL2 (reculs toutes les 30 à 40 s) et de Windows (avance de 1,08 s le 14/12, sauts à la sortie de veille) :
  non qualifiées.
- Coûts non réestimés par la gestion 0039 : limite connue, épinglée par un test (`b17f42d`) ; à corriger avant le premier
  ordre.

- **Comptes Windows** (relevé en lecture seule du 2026-12-08) : `Administrateur` (Administrateurs, docker-users),
  `traderia-s2` (activé, groupe Utilisateurs seulement, description « S2 TraderIA - supprimer apres validation »,
  créé le 2026-12-06 à 17:10 par `ops/s2/s2.ps1 -Step Setup`, documenté dans `docs/runbook/experiences-s1-s3.md`,
  aucun profil créé, dernière connexion 2026-12-06 17:11 lors de l'enregistrement de la tâche), comptes système
  désactivés (`DefaultAccount`, `Invité`, `WDAGUtilityAccount`). Aucun autre compte non expliqué. Droits de
  `traderia-s2` : lecture et exécution sur `C:\TraderIA-S2` seulement ; aucun droit sur `C:\TraderIA-Secure` ni
  sur le dépôt ; dossiers `evidence`, `exchange`, `work`, `control` vides. Tâche planifiée invisible sans élévation.
- **S2 interrompue** : `Setup` a préparé `C:\TraderIA-S2` jusqu'au bout (Python, environnement avec keyring,
  cryptography, pydantic, pyyaml, structlog importables, code et lien `.pth`) ; compte `traderia-s2` dans le seul groupe
  Utilisateurs, dernière connexion 17:11:00 (validation du mot de passe à l'enregistrement de la tâche), aucun profil
  créé (la tâche n'a jamais tourné) ; aucun fichier dans `evidence`, `exchange`, `work`, `control` ; aucune entrée
  keyring `traderia-s2` côté propriétaire. Compilation de `app	raderiaault` à 17:23 sans résultat (tentative
  probable d'`OwnerPhase`). La tâche n'est pas visible sans élévation : diagnostic élevé en lecture seule à faire par
  le propriétaire (`docs/NEXT_STEPS.md`). H-VAULT-01 et AC1-05 non prouvés.
- Clé `owner-2026` : `C:\TraderIA-Secure\owner-2026.key.pem` présente (non lue), dossier réservé au compte, hors git ;
  clé publique `config/keys/owner-2026.pub` (commit `a9c7246`), empreinte SHA-256
  `a824a95e0d96b1c816363e7cbce857f2759b8ee1dd14cce9dbc5f4f320064c13`. `keys check`, sauvegarde chiffrée sur deux
  supports et essai de restauration à faire par le propriétaire.
- Points de contrôle automatiques et stockage externe du VPS : jalon 1.10 et choix du propriétaire.
- Échec intermittent unique du 1.1 : non reproduit ; tout nouvel échec touchant l'intégrité, le budget de perte ou
  les signatures est bloquant.
- Mémoire du poste après WSL2 : Windows reste chargé (Chrome 6,5 Go, Claude 2,4 Go, VS Code 2 Go, WSL2 3,9 Go juste
  après les tests, réduit progressivement). Avec deux sessions de chantier, fermer les onglets et fenêtres inutiles.
- **MT5 installé hors procédure** (constat du 2026-12-07) : installateur générique MetaQuotes dans
  `C:\Program Files\MetaTrader 5`, build 6380, signature valide, **pas en mode portable** (données dans
  `%APPDATA%`). Conservé par décision du propriétaire jusqu'à la validation de l'instance portable
  `C:\TraderIA\terminals\xm-demo-a` ; le premier test de lecture vise cette installation (`portable: false`).
- **Serveurs MCP internes de MT5 et MetaEditor actifs** (`127.0.0.1:22346` et `22345` ; toujours activés dans
  `assistant.ini` le 2026-12-08) : chemin d'ordres local hors de
  la chaîne de contrôle. Désactivation par le propriétaire (« Outils > Options > MCP », « Enable internal server »,
  et « AI Assistant » : « Trading » désactivé) ; tout test de démo échoue tant qu'un de ces ports répond (garde du
  chantier 1, H-MT5-07).
- S1, S3, V1 à V3 non exécutées ; hypothèses XM non vérifiées par connexion Python (`xm-facts.md`).
- Espace disque (2026-12-07, fin de journée) : D: 245 Go libres, C: 223 Go. D: est réservé aux données financières
  et aux sauvegardes (décision du propriétaire). `D:\Téléchargements\Telegram Desktop` (93 Go) grossit encore ;
  aucune suppression, ni déplacement, ni compression de fichier personnel. Garde d'espace (`DiskGuard`, plancher
  20 Go) avant chaque lot d'écriture, compactage et sauvegarde : livrée avec le jalon 1.5.
- Racines Parquet : aucune liaison au type d'environnement aujourd'hui ; marqueur `ENVIRONMENT.json` et refus par
  provenance livrés avec le jalon 1.5 (`COORDINATION.md` § 4). Aucune racine opérationnelle n'existe encore.
- Magasin Parquet (`storage/market.py`) : une barre relue avec d'autres valeurs est ignorée sans signalement ;
  correctif accordé au chantier 1 dans sa PR du 1.5 (conflit typé, jamais d'écrasement).
