# État du chantier 4 — Interface de supervision (lot 4, jalons 4.1 à 4.7)

Fichier de continuité **propre à ce chantier**, tenu par sa session à chaque fin de jalon, décision du propriétaire
ou pause. Il prime sur la mémoire de la conversation. La coordination le reporte dans `docs/PROGRESS.md`,
`docs/NEXT_STEPS.md` et `CHANGELOG.md`.

| Élément | État |
| --- | --- |
| Prompt | `prompts/CHANTIER-4-*.md` |
| Worktree | `C:\Users\Administrateur\Downloads\tia-interface` |
| Branche en cours | `lot4/droits-tia-ui` (`826a2de`, gardée intacte) et `lot4/droits-tia-ui-essai`, rebasage d'essai sur `main` `1117159` avec la vue expurgée du registre. **Locales, non publiées** |
| PR en cours | Aucune. Accord **conditionnel** du propriétaire (2026-12-13) pour publier la seule branche des droits, sans fusion, après : 0011 fusionnée, rebasage sur la vraie tête, revue de la descente, suite PostgreSQL complète sous créneau, revue de la coordination, CI verte |
| Jalon en cours | 4.2 : droits de `tia_ui` réduits à dix objets (`docs/ui/proposition-droits-tia-ui.md`). Migration `0015` (provisoire, `down_revision` `0010` dans l'essai). 305 tests ciblés passés sur PostgreSQL à `962b65e` ; **la vue du registre, ajoutée ensuite, n'a pas encore tourné sur PostgreSQL** |
| Prochain point d'arrêt | Fusion de la 0011 et de `coord/db-login-cible`, puis rebasage définitif et créneau PostgreSQL. Accords séparés à obtenir du propriétaire : application à `traderia_dev`, secret et ouverture de `tia_ui`, retrait de `CONNECT`, vue des alertes, recette locale réelle, plan du 4.3 |

## Fait

- 2026-12-08, ajustements UX/UI après la revue visuelle (PR n°32) :
  - fixtures cohérentes : dernier cours, bougies, marqueur, P&L, risque, horodatages ;
  - dépêche en quarantaine exclue des preuves, avec son motif ;
  - comparaison A/B/C déclarée non comparable (écart de type de compte) ;
  - conclusion positive du Lab distincte d'une qualification ;
  - priorités en tête sur téléphone ;
  - tableaux en fiches étiquetées sous 720 px ;
  - onglets sur plusieurs lignes ;
  - contrôle navigateur durci : attente de 30 s, sortie d'erreur de Chrome conservée.
- 2026-12-08, jalon 4.2, première tranche réelle :
  - **API** (`src/traderia/api/`) : quatre routes `GET /api/v1/{environment,services,integrity,accounts}`.
    - Lecture en transaction `READ ONLY` avec `statement_timeout`.
    - États explicites : `AVAILABLE`, `STALE`, `UNKNOWN`, `UNAVAILABLE`, `NOT_DEPLOYED`.
    - Hôte de boucle locale seulement ; origines locales ; aucun CORS.
    - En-têtes `no-store` et CSP ; erreurs à code fixe ; journaux sans détail ; ni documentation ni OpenAPI servies.
  - **`traderia api serve`** : sous `tia_ui`, sur `127.0.0.1:8765` ; `check_startup` et `current_user` vérifiés.
    Boucle locale **sans exception** : `127.0.0.0/8` ou `::1` seulement ; tout nom d'hôte, `localhost` compris, est
    refusé. L'option `--allow-non-loopback` a été retirée à la demande de Principal (revue du 2026-12-08) ; elle
    reviendra avec l'authentification du 4.7, sous revue.
  - **Export des schémas** gardé : il n'écrit et ne retire que dans `schemas/` et `schemas/api/`, jamais dans un
    sous-dossier ni au travers d'un lien (`tests/unit/test_export_schemas.py`).
  - **Migration 0009** (provisoire) : vue `tia.queue_summary`, approuvée par Principal le 2026-12-08.
  - **Schémas** : `schemas/api/` générés par `scripts/export_schemas.py`, et types TypeScript générés
    (`npm run api:gen` et `api:check`).
  - **Interface** :
    - mode opérationnel fixé au build, sans fixture ;
    - vue d'ensemble alimentée par l'API, avec provenance, source et instant par bloc ;
    - vert réservé aux états démontrés ;
    - « Non disponible » sur les vues sans source ;
    - environnement « Inconnu » tant qu'il n'est pas lu ;
    - aucun cache persistant.
  - **Contrôle navigateur du mode opérationnel** (`npm run check:browser:operational`), ajouté au job CI `ui`.
  - **Documentation** : `docs/ui/api-locale.md`.
  - Rebasage sur `main` après la fusion des n°32 et n°33 : `down_revision` de la 0009 posé à `"0008"` ; constantes
    0009 ajoutées après le bloc 0008 de `roles.py` ; tête épinglée à `0009` dans `test_pg_schema` et `test_pg_backup`.
    La vue lit `ALL_SERVICE_ROLES`, `tia_models` compris.
  - CI d'abord rouge sur la n°38 : trois tests de `test_model_budgets.py` (chantier 3) supposaient que 0008 était la
    tête. Correction autorisée par Principal pour ce seul fichier (`ce0a5e6`) : une cible `"0008"` explicite, sans
    toucher aux assertions. Leçon : avant d'annoncer une PR qui change la tête, lancer toute la suite d'intégration
    (sous créneau, ou par la CI), pas seulement les fichiers touchés.
- 2026-12-08, suites du 4.2 (branche `lot4/sante-mobile`, locale) :
  - **téléphone** : les blocs Services, Intégrité, Files et Comptes se replient sur une ligne d'état, par exemple
    « 3 en marche sur 7 · 2 non déployés ». Ils s'ouvrent seuls quand leurs données demandent l'attention.
    Protections, Environnement et lectures en échec ne se replient jamais ;
  - **API injoignable** : un bandeau unique remplace les quatre lignes « Lecture impossible », et chaque bloc garde son
    état ;
  - **services non déployés** nommés sur une seule ligne de priorité, `tia_models` (« Passerelle de modèles »)
    compris ;
  - **secret `tia_ui`** : la revue de Principal (point 1) a d'abord donné un refus sous 6 caractères. Le propriétaire a
    ensuite décidé, le 2026-12-08, de ne pas s'en tenir à ce seuil. Le secret est désormais **généré**
    (`traderia db secrets-init`, 32 octets aléatoires), jamais saisi à la main. Au démarrage, l'API refuse, avant toute
    connexion, un secret de moins de 32 caractères ou de moins de 16 caractères distincts. La non-divulgation ne
    dépend ni de cette longueur ni du filtre des journaux : des tests le prouvent avec une erreur de pilote qui cite
    l'URL complète, secret compris, le filtre ignorant la valeur ;
  - **chaîne `TOO_LONG`** : un test confirme l'affichage « non démontrée », jamais vert (point 2 de la revue) ;
  - **recette locale réelle** : `docs/ui/recette-locale-reelle.md`. Elle couvre les prérequis, le secret, le
    démarrage, les quatre lectures, la non-divulgation, la fraîcheur, les refus, l'interface sur la vraie base, la
    panne de l'API et les captures expurgées.

- 2026-12-07, jalon 4.1 : application `ui/` (React 19, TypeScript strict, Vite 8, PWA), port de lecture
  `DataSource` sans écriture et source fictive `SIMULATED` à horloge figée, types générés depuis `schemas/`,
  décimaux exacts en chaînes, système de conception (jetons, deux thèmes, palette P&L accessible, environnements),
  composants partagés, coquille (barre latérale repliable, Ctrl+K, densité, barre d'onglets mobile), sept écrans haute
  fidélité et huit vues secondaires réelles, tests (79), budgets du build, CSP, service worker sans cache de données,
  captures hors dépôt (32 PNG à 1440 px, sombre et clair ; 18 JPG à 375 px), documentation `docs/ui/README.md`.

## Historique de lancement

- 2026-12-07 : lecture de `CLAUDE.md`, `PROGRESS`, `NEXT_STEPS`, `COORDINATION`, du prompt, de la roadmap, de
  `REFERENCE` §7, §8, §17, §18, §20, des ADR 0015, 0016, 0030, 0031 et des contrats (`enums`, `portfolio`, `lab`,
  `models`, `sources`, `journal`, `control`). Orientation présentée ; **attente de la validation du propriétaire**.
- Outils de conception vérifiés dans la liste des skills de la session : `impeccable:impeccable`,
  `emil-design-eng:emil-design-eng` et `taste-skill:design-taste-frontend` sont disponibles.
- Ressources relevées le 2026-12-07 : 7,8 Go de mémoire libre sur 16 Go, 135 Go libres sur C:, 8 processeurs
  logiques, Node 24.15.0 et npm 12.0.1. Rien n'est installé et aucun serveur n'est lancé.

## Décisions du propriétaire propres au chantier

- 2026-12-06 : interface moderne, professionnelle, intuitive, responsive et fluide, proche d'un terminal financier
  professionnel avec une identité propre ; outils `impeccable`, `emilkowalski/skill` et `taste-skill` à utiliser
  quand ils améliorent la qualité, après vérification de leur disponibilité, sans leur transmettre de donnée
  sensible (prompt du chantier, §1 bis).
- 2026-12-07 : préparer le lancement sur les composants UX/UI **indépendants des futures API** (jalon 4.1 seulement :
  squelette, système de composants, navigation, thèmes, accessibilité, maquettes sur données fictives marquées),
  en tenant compte des ressources ; instructions relatives aux trois outils de conception conservées.

- 2026-12-07 : orientation UX/UI validée (sept groupes, technologies). IBM Plex Sans et Mono ; thèmes graphite sombre
  et clair ; vert et rouge par défaut, palette accessible bleu et orange ; signes toujours visibles ; français avec
  architecture i18n ; icônes cohérentes sans emoji ; sept écrans haute fidélité (vue d'ensemble, A/B/C, positions
  ordres et performances, décisions, conversation comme espace de travail, laboratoire, intelligence financière) ;
  barre latérale rétractable, Ctrl+K, densité, navigation mobile ; précision décimale ; PWA sans cache de données ;
  licences, tailles et sécurité vérifiées ; contrôle CI dédié coordonné ; tests a11y, clavier, tailles, performances ;
  captures des écrans réellement implémentés ; aucune fusion automatique.
- 2026-12-07 : résultats techniques du 4.1 validés (budgets du build et contrôles). `impeccable` : **guides
  seulement**, son binaire n'est ni téléchargé ni exécuté. Captures **hors du dépôt** (dépôt public) ; galerie locale
  claire et sombre à fournir. Vérification des contrastes, du clavier et du responsive dans un vrai navigateur ;
  contrôle reproductible à proposer à la coordination sans installation non autorisée. Push de `14ffda0` et PR du 4.1
  autorisés après synchronisation avec `main` et contrôles verts ; job CI de l'interface à coordonner avec Principal ;
  ajustements UX/UI possibles après la revue des captures, **avant la fusion** ; préparer ensuite le 4.2 ; aucune
  fusion automatique.
- 2026-12-07 : configuration XM annoncée par le propriétaire (non observée par l'interface) : trois comptes de
  démonstration de 100 USD virtuels chacun, 300 USD au total — A trader déterministe, compte Ultra Low Standard ;
  B trader hybride, Standard ; C AI Trader autonome, Standard. Le compte A est connecté dans MetaTrader 5 en mode
  Hedging. L'application n'est pas reliée aux données XM : les fixtures restent marquées fictives, aucune connexion ni
  performance simulée n'est présentée comme observée. Les vues futures distinguent l'état **de chaque terminal MT5,
  de chaque compte et des services associés**.
- 2026-12-07 : plan du 4.2 (`docs/ui/plan-jalon-4.2.md`) **validé** avec les arbitrages de Principal. API locale par
  défaut, en lecture seule, rôle PostgreSQL dédié ; aucune route d'écriture, aucun accès au mode réel, aucune
  exposition des numéros de compte, noms de serveur ou secrets, **y compris dans les erreurs et les journaux**.
  Génération automatique des schémas d'API validée ; migration de synthèse des files validée dans son principe, sous
  revue de Principal. Contrôle `ui` obligatoire validé dans son principe après son premier passage réussi (premier
  passage réussi le 2026-12-07 ; l'ajout à l'ensemble requis relève de la coordination ou du propriétaire). Archive
  ZIP de la galerie demandée, hors dépôt, limitée aux captures fictives et à leur page. Le 4.2 commence après la
  validation visuelle, une CI verte et la fusion manuelle de la n°24. Aucun binaire d'`impeccable`, aucune fusion
  automatique.
- 2026-12-08 : 4.2 validé (revue favorable des huit captures, puis des neuf captures du repli mobile et du bandeau).
  - **Fusion et migration** : la n°38 est fusionnée à la main après revue et CI sur le SHA final. La 0009 n'est
    appliquée à `traderia_dev` que par Principal.
  - **Publication** : celle de `lot4/sante-mobile` est autorisée après rebase, tests et revue. Toute branche future
    demande un accord spécifique du propriétaire.
  - **Secret `tia_ui`** : ne pas s'en tenir au seuil de 6 caractères. Il est généré fort et aléatoire, et la
    non-divulgation est garantie indépendamment de sa longueur.
  - **Recette locale réelle, prioritaire** après l'application de la 0009 et la fourniture de `db.tia-ui` selon la
    procédure du propriétaire. Elle porte sur :
    - les quatre GET ;
    - la provenance, la fraîcheur et les droits ;
    - les refus, la panne de l'API et l'absence de données sensibles ;
    - des captures expurgées.
  - **Aucun accès à la vraie base** hors procédure.
  - **Ensuite** : les risques et incidents, puis les autres écrans selon la feuille de route.
  - **Sécurité réseau et commandes** : l'API reste exclusivement en boucle locale avant l'authentification ; aucune
    commande d'exécution, aucune exposition réseau.

- 2026-12-12 : droits de `tia_ui` et recette.
  - **Droits** : réduits aux dix objets réellement lus ; photographies par une vue expurgée ; audit recalculé par
    l'API ; ni commandes, ni files brutes, ni baux, ni certificats ; aucun accès futur implicite. DDL soumise avant le
    code ; numéro selon la tête réelle.
  - **`traderia db secrets-init` interdit** : il risque d'activer tous les rôles, `tia_models` compris. Une procédure
    ciblée validée est attendue (proposition : `docs/ui/procedure-secret-tia-ui.md`).
  - **Recette locale réelle** : seulement après la correction et l'accord du propriétaire, sous `tia_ui`, en boucle
    locale, sans fixture ni secret, avec arrêt de l'API, quatre GET et refus d'accès.
  - **Risques et incidents** : liste minimale des droits à revoir, puis travail hors ligne.
  - **Accès distant** : préparé par tunnel privé ou accès authentifié du 4.7 (`docs/ui/acces-distant.md`), jamais
    d'écoute publique.
  - **Aucune nouvelle publication** sans autorisation.

- 2026-12-13 : droits, recette et suite.
  - **Publication** de la seule branche des droits : accord conditionnel, sans fusion (conditions dans le tableau du haut).
  - **Registre des documents** : empêcher l'exposition d'identifiants même après une insertion SQL imprévue, sans perdre
    l'audit indépendant. Réponse : vue `document_registry_redacted`.
  - **`CONNECT` sur les bases restaurées** : étude seulement (`docs/ui/etude-connect-bases-restaurees.md`), accord séparé.
  - **Vue des alertes** : proposition seulement (`docs/ui/proposition-vue-alertes.md`) ; incidents « Non déployés ».
  - **Ordre** : recette locale réelle en priorité, après application autorisée et secret ciblé. Tunnel privé après
    validation ; téléphone après le 4.7.
  - **En attendant** : travaux hors ligne, préparation du 4.3 (`docs/ui/plan-jalon-4.3.md`) et du 4.7
    (`docs/ui/plan-jalon-4.7.md`).

## Conditions de lancement (coordination, 2026-12-07)

- Session ouverte par le propriétaire ; première action : présenter la compréhension et le plan du 4.1, attendre la
  validation (prompt §0).
- Périmètre du premier jalon : `ui/` et `docs/ui/` seulement ; aucune API (`src/traderia/api/` attend le 4.2 et des
  contrats de lecture stables) ; données fictives `SIMULATED`, bandeau « Maquette — données fictives » ; les vues
  du laboratoire et de l'agent suivent les contrats figés (`lab`) ou brouillons (`intelligence`, `decisions`) sans
  les modifier.
- Outils : Node 24.15.0 et npm 12.0.1 présents sur le poste (vérifiés le 2026-12-07). Chaque dépendance npm est
  justifiée, en version exacte, avec `package-lock.json` versionné et installation par `npm ci` ; ni télémétrie, ni
  CDN, ni police ou script chargé depuis un tiers ; navigateurs de test (Playwright, plusieurs centaines de Mo)
  téléchargés seulement après accord de la coordination.
- CI : un contrôle de l'interface s'ajoutera aux contrôles requis par une PR de coordination (fichier de flux de
  travail transversal), quand le squelette existera.
- Ressources : serveur Vite 0,3 à 0,6 Go ; pas en même temps qu'une suite complète PostgreSQL d'un autre chantier si
  la mémoire libre passe sous 1,5 Go ; aucun serveur exposé hors de `127.0.0.1`.

## Reprise (pause du 2026-12-07, limite d'usage atteinte)

- Orientation validée par le propriétaire le 2026-12-07 (voir décisions). Étape 1 du 4.1 commencée.
- Fait : `ui/package.json` (versions exactes), `ui/.npmrc` (`ignore-scripts`, `save-exact`), `ui/package-lock.json`
  créé par `npm install` (148 paquets) ; `npm audit` : 0 vulnérabilité. Rien n'est commité.
- Choix de dépendances : TypeScript 5.9.3 (et non 7.0.2, portage natif récent) ; pas de TanStack Table (v9 récente,
  tableau triable maison et `@tanstack/react-virtual`) ; pas de `vite-plugin-pwa` (dépendances Workbox lourdes) :
  service worker maison qui ne met en cache que les ressources statiques ; palette A/B/C validée (bleu, orange, aqua,
  tous paires, deux thèmes), étiquettes directes et vue tableau en thème clair.
- `impeccable` : lanceur non exécuté (téléchargerait un binaire) ; guides lus directement. Accord du propriétaire à
  demander pour le binaire. Signature visuelle retenue : la « chaîne de contrôle » (intention, risque, conformité,
  commande, exécution) affichée sur décisions, positions et conversation.
- À faire ensuite : vérifier les licences de l'arbre installé (script sur `package-lock.json`, sans `npx`), puis
  configuration Vite (`127.0.0.1`), TypeScript, Biome, Vitest, CSP ; tokens ; composants ; fixtures typées depuis
  `schemas/` ; écrans ; tests ; captures par Edge sans interface ; `docs/ui/` ; proposition de job CI.

La pause est levée : les points « à faire ensuite » ci-dessus sont réalisés (licences vérifiées sur
`package-lock.json`, voir `docs/ui/README.md`, section Dépendances).

## Propositions à la coordination (fichiers transversaux, contrats, migrations, dépendances)

- **Job CI de l'interface** (fichier de flux de travail transversal, à écrire par la coordination) : Node 24, cache
  npm sur `ui/package-lock.json`, `npm ci` puis `npm run check` dans `ui/`. Durée locale : environ 1 min. Aucun
  navigateur à télécharger.
- **Pré-commit** : ajouter un crochet local `npx --prefix ui biome check ui` limité aux fichiers `ui/`, si la
  coordination le souhaite.
- **Contrôle navigateur** : `npm run check:browser` (après `npm run build`) n'installe rien et tourne sur les runners
  GitHub (Chrome et Edge préinstallés) ; proposé comme étape du job `ui` ou job séparé, au choix de la coordination.
  Playwright n'est plus nécessaire pour le 4.1.
- `@types/node` non installé : la configuration Vite n'en a pas besoin aujourd'hui ; à ajouter seulement si un
  script de build l'exige.
- Contrats `intelligence` et `decisions` encore en brouillon : l'interface lit les champs actuels sans les modifier ;
  toute évolution de ces contrats se reporte par `npm run contracts:gen`.

## Anomalies ouvertes

- (aucune) — limite connue : le contrôle navigateur porte sur Chromium seulement (ni Firefox ni Safari).

## Résultats de tests réellement exécutés

- 2026-12-08, rebasage du 4.2 et suites :
  - Intégration, créneau PostgreSQL de Principal (12:39 à 12:47 UTC, bases jetables), sur l'état rebasé :
    `test_pg_queue_summary`, `test_pg_schema` et `test_pg_backup` donnent **68 passés en 87 s**. Créneau libéré à
    12:42:28.
  - `pytest -m "not demo and not integration"` : **1869 passés, 1 ignoré**. ruff, format, mypy strict (298 fichiers)
    et lint-imports 12/12 sont verts ; les schémas sont à jour.
  - CI de la n°38 :
    - d'abord **4 échecs** dans `test_model_budgets.py` (integration-pg, quality ubuntu et windows), tête épinglée à
      0008 ;
    - après `ce0a5e6` : **5/5 verts**.
  - Branche `lot4/sante-mobile` :
    - `npm run check` vert, **129 tests Vitest** ; entrée 71,7 kB gzip, JavaScript total 315,8 kB, CSS 17,6 kB ;
    - `check:browser:operational` ok en 29 s, avec le repli à 375 px vérifié (état conservé, page raccourcie, axe et
      débordement) ;
    - `test_api_serve` : 41 passés ; `test_api_app` : 70 passés.
- 2026-12-08, jalon 4.2 :
  - Python, suite complète `pytest -m "not demo"` : **1890 passés, 1 ignoré** (sous Windows) en 8 min 17 s.
    - Lancée par erreur sans créneau PostgreSQL ; Principal a accordé le créneau après coup.
    - Avant la migration 0009 et les tests de schéma.
  - Après la 0009 et la revue de Principal : ruff, `ruff format --check`, mypy strict (276 fichiers) et lint-imports
    (12 contrats tenus) sont verts ; `pytest -m "not demo and not integration"` : 1652 passés, 1 ignoré.
  - Unitaires de l'API et de l'export : 135, dont la fraîcheur des schémas, l'échantillon factice validé, les refus
    d'adresse hors boucle locale et la garde de l'export.
  - Intégration, créneau PostgreSQL accordé par Principal (06:13 à 06:22, horloge de la coordination) :
    `test_pg_queue_summary`, `test_pg_schema` et `test_pg_backup` donnent **66 passés en 73 s**, sur des bases
    jetables SIMULATION et OPERATIONAL.
  - `npm run check` vert : 123 tests Vitest.
    - Build maquette : entrée 71,7 kB gzip pour 180 ; JavaScript total 314,8 kB pour 420 ; CSS 17,4 kB pour 20.
    - Build opérationnel : JavaScript 296,3 kB gzip, aucune fixture (vérifié par recherche dans le build).
  - `check:browser` (maquette) : ok en 133 s ; DOMContentLoaded 95 ms, LCP 248 ms.
  - `check:browser:operational` : ok en 26 s.
- 2026-12-07, `npm run check` dans `ui/` : `contracts:check` ok ; Biome ok ; `tsc --noEmit` ok ; Vitest 5 fichiers,
  **79 tests passés** ; build ok ; `check-bundle` ok (entrée 161,4 kB gzip pour 180 ; JavaScript total 298,1 kB pour
  420 ; CSS 15,9 kB pour 20).
- 2026-12-07, `npm audit` : 0 vulnérabilité (183 paquets).
- Vérifications manuelles : clavier complet ; rendu à 1440, 1280, 768 et 375 px dans les deux thèmes ; absence de
  débordement horizontal vérifiée par script sur toutes les routes à 375 px.
- 2026-12-07, contrôle dans un vrai navigateur (`npm run check:browser`, Edge 158 sans interface, protocole
  DevTools, aucune installation) : première exécution **298 écarts** (contraste des tons d'état du thème clair,
  repères, noms accessibles, graphique, tableau défilant, focus initial) ; après corrections : **ok** — axe-core
  contraste compris sur 16 routes × 2 thèmes × 2 palettes à 1440 px et 2 thèmes à 375 px ; aucun débordement ni
  contenu rogné à 375, 768, 1280, 1440 px ; clavier (26 à 46 arrêts par écran, focus visible partout, Ctrl+K) ;
  nombres au format français ; aucune erreur de console ni violation CSP ; vue d'ensemble DOMContentLoaded
  95 à 143 ms, LCP 200 à 336 ms (build local).
- Revue visuelle des captures par la session : étiquettes absentes sur les cartes de traders au téléphone,
  mini-courbe rognée, libellés tronqués de la barre d'onglets, limites de risque au format anglais ; corrigés.
- `npm run check` après corrections : vert (79 tests ; entrée 161,5 kB, total 298,1 kB, CSS 16,0 kB gzip).
- Les suites Python (`pytest`, ruff, mypy, lint-imports) n'ont pas été lancées : le 4.1 ne touche à aucun fichier
  Python.
- 2026-12-07, CI de la PR n°24 après le rétablissement de GitHub Actions : exécution 47905325807 sur `8b65697`
  (fusion de `main` dans la branche par le propriétaire) — quality ubuntu, quality windows, integration-pg,
  secrets-scan et **ui : succès** (premier passage réussi du job `ui`) ; exécution précédente 47902794196 sur
  `fee9e71` : succès. Aucune relance n'a été nécessaire.
- 2026-12-07, archive de la galerie `traderia-captures-jalon-4.1.zip` (hors dépôt) : 51 entrées (32 PNG, 18 JPG,
  `index.html`), noms vérifiés par motif, liens de la page tous relatifs, aucun bloc de métadonnées (texte PNG, EXIF,
  XMP), intégrité vérifiée ; 6,9 Mo, SHA-256 `383e2fcf…4b8537`.

## Compte rendu du jalon 4.1

```
Jalon : 4.1 Squelette React et TypeScript (Vite, PWA), système de composants, navigation, thèmes, accessibilité ;
        maquettes de toutes les vues sur données fictives marquées.
Fait : application ui/ ; port de lecture sans écriture ; données SIMULATED marquées (bande, puce, bandeau
       « Maquette — données fictives », badge d'origine par panneau) ; sept écrans haute fidélité (vue d'ensemble,
       A/B/C, positions et performances, décisions, conversation, laboratoire, intelligence) ; modèles, coûts,
       risques, mandats, audit, système, préférences, système de composants ; Ctrl+K, densité, thèmes, palette P&L
       bleu/orange, navigation mobile ; actions futures désactivées avec leur jalon ; docs/ui/README.md ; captures.
Tests : npm run check (contracts, Biome, tsc, 79 tests Vitest dont axe-core sur 21 routes, build, budgets) vert ;
        npm audit 0 vulnérabilité ; contrôles manuels clavier et tailles d'écran.
Critères d'acceptation couverts : lot 4, « toutes les vues de REFERENCE §17, utilisables sur téléphone » au niveau
        maquette (captures 375 px, test de débordement) ; « conversation sans pouvoir d'ordre » (saisie désactivée,
        test « aucun bouton opérationnel actif » sur chaque route). Les critères VPN, passkey, CSRF et audit
        relèvent du 4.7.
Écarts et décisions : pas de TanStack Table ni de vite-plugin-pwa (poids, maturité) ; TypeScript 5.9 et non 7 ;
        captures téléphone par le navigateur intégré ; outil impeccable utilisé par ses guides, sans exécuter son
        binaire (non autorisé) ; emil-design-eng appliqué (courbes, durées, aucune animation au clavier).
Questions : accord pour pousser lot4/jalon-4.1 et ouvrir la PR ? captures (5,9 Mo) versionnées dans docs/ui/captures
        ou gardées hors du dépôt ? job CI de l'interface à ajouter par la coordination.
Suite : ajustements UX/UI après la revue ; puis 4.2 API de lecture (jalon 1.2 fusionné), plan proposé dans
        docs/ui/plan-jalon-4.2.md, aucun code avant sa validation.
```
