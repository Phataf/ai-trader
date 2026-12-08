# Interface de supervision — jalons 4.1 (squelette PWA et maquettes) et 4.2 (API de lecture)

Interface web du chantier 4 (lot 4), dans `ui/`. Elle n'a **aucune action opérationnelle** : pas d'ordre, pas de
signature, pas de modification de limite, pas de secret. Les actions sensibles arrivent au 4.7, par l'API
d'exploitation avec réauthentification.

Il existe deux modes, fixés au build et jamais mélangés :

- **maquette** (par défaut) : données fictives (`data_origin = SIMULATED`, horloge figée au 2026-12-07 14:30 UTC),
  avec un bandeau « Maquette — données fictives » ; aucun appel à l'API ;
- **opérationnel** (`--mode operational`, jalon 4.2) : la vue d'ensemble lit l'API locale en lecture seule
  (services, intégrité, protections, comptes de démo) ; toutes les autres vues affichent « Non disponible » ;
  aucune fixture dans le build. Le lancement et les états d'une donnée sont décrits dans
  [api-locale.md](api-locale.md) ; la recette sur la vraie base, dans [recette-locale-reelle.md](recette-locale-reelle.md).

## Lancer et contrôler

Depuis `ui/`, avec Node 24 et npm 11 ou plus récent :

```powershell
npm ci
```

```powershell
npm run dev
```

Le serveur écoute sur `http://127.0.0.1:5173` seulement.

```powershell
npm run check
```

`npm run check` enchaîne : vérification des types générés depuis `schemas/` (`contracts:check`) et `schemas/api/`
(`api:check`), Biome (lint et
format), TypeScript strict, Vitest (129 tests), build de production, puis `scripts/check-bundle.mjs` (budgets, absence
de cartes sources, CSP présente, aucun hôte externe hors liste blanche). C'est la commande proposée pour le job CI de
l'interface.

## Architecture

| Dossier | Rôle |
| --- | --- |
| `src/app/` | coquille (`AppShell`), routeur TanStack typé, navigation (`nav.ts`), palette Ctrl+K chargée à la demande, préférences (thème, densité, palette P&L) |
| `src/data/` | port de lecture `DataSource` (aucune méthode d'écriture), implémentation fictive `mockSource.ts`, crochets React Query |
| `src/domain/` | types de vue de l'interface |
| `src/contracts/generated.ts` | types générés depuis les schémas JSON des contrats (`npm run contracts:gen`), jamais modifiés à la main |
| `src/lib/decimal.ts` | montants décimaux exacts (chaînes), mise en forme `Intl` |
| `src/components/` | composants partagés : chiffres, badges d'origine et d'environnement, chaîne de contrôle, tableaux, panneaux, graphiques |
| `src/screens/` | écrans, un module CSS par groupe |
| `src/i18n/` | messages français, typés ; architecture prête pour d'autres langues |
| `src/mocks/` | jeux de données fictives déterministes (graine fixe) |
| `src/styles/` | jetons de conception (`tokens.css`) et base |
| `public/` | manifeste PWA, icônes SVG, service worker |

Le port `DataSource` est la seule frontière avec les données. Le 4.2 branchera un client généré de l'API de lecture
(rôle `tia_ui`) à la place de `mockDataSource`, sans toucher aux écrans. Chaque réponse est un `Sourced<T>` qui porte
`data_origin`, l'instant de mesure et l'environnement ; chaque panneau affiche son badge d'origine.

### Précision décimale

Les prix, volumes et montants voyagent en **chaînes décimales** de bout en bout. `formatAmount`, `formatPercent` et
`formatExact` passent la chaîne à `Intl.NumberFormat` (arrondi `halfExpand`, « 1,005 » donne « 1,01 »), sans passer
par un `number`. Le signe est toujours visible (`+`, et `−` U+2212). `toNumberForGeometry` ne sert qu'à placer des
points sur un graphique, jamais à afficher une valeur. Le composant `Exact` montre la valeur complète au survol et
aux lecteurs d'écran.

## Système de conception

- **Typographie** : IBM Plex Sans (texte) et IBM Plex Mono (chiffres, identifiants), servies localement par
  `@fontsource` ; chiffres tabulaires ; échelle de 11 à 28 px.
- **Thèmes** : graphite sombre et clair, chacun réglé séparément (pas d'inversion automatique) ; préférence système
  par défaut.
- **Gains et pertes** : vert et rouge par défaut, palette accessible bleu et orange dans les préférences ; le signe et
  le texte portent toujours l'information, la couleur ne la porte jamais seule.
- **Traders A, B, C** : bleu, orange, aqua, validés pour la distinction en vision des couleurs altérée dans les deux
  thèmes, avec étiquette directe (lettre) partout.
- **Environnements** : simulation (violet, bande hachurée), démonstration (ambre), réel (rouge, verrouillé). La bande
  en haut de l'écran et la puce d'environnement sont permanentes ; le bandeau « Maquette — données fictives » l'est
  tant que la source est fictive.
- **Signature visuelle** : la chaîne de contrôle (intention, Risk Engine, Compliance Engine, commande signée,
  exécution) affichée sur les décisions, les positions et la conversation.
- **Densité** : confortable ou compacte (hauteur de ligne 36 ou 28 px).
- **Mouvement** : courbes `ease-out` personnalisées, 140 à 320 ms ; aucune animation sur les actions au clavier
  (palette Ctrl+K comprise) ; `prefers-reduced-motion` respecté.
- **Icônes** : lucide-react, aucun emoji.

L'écran « Système de composants » (`/design-system`) montre les jetons, les échelles, les chiffres, les états de la
chaîne, les badges, les boutons, les jauges et l'état vide, dans le thème courant.

## Écrans

| Écran | Route | Fidélité | Contenu |
| --- | --- | --- | --- |
| Vue d'ensemble | `/` | haute | traders de la campagne (équité, résultat, repli, budget de perte), arrêt d'urgence (inactif, action au 1.8), intégrité, services, décisions et alertes récentes |
| Comparaison A/B/C | `/traders` | haute | courbes d'équité, tableau comparatif, budgets de perte, fenêtres d'évaluation en jours de trading |
| Positions, ordres et performances | `/trading` | haute | positions ouvertes, graphique en chandeliers avec stops et niveaux, transactions, grand livre et attribution |
| Décisions et justifications | `/decisions` | haute | liste filtrable, chaîne de contrôle complète, justification, preuves (contenu externe marqué non fiable), contrôles, coût des modèles |
| Conversation | `/conversation` | haute | espace de travail à trois volets : fils, transcription (texte, preuves, décisions, métriques, brouillons de mandat), contexte cité ; saisie désactivée jusqu'au 4.6 |
| AI Research Lab | `/lab` | haute | expériences (intervalle de confiance, histogramme en R), stratégies, connaissances, expositions |
| Intelligence financière | `/intelligence` | haute | dépêches non fiables et quarantaine, régimes, calendrier économique, sources et droits |
| Modèles et fournisseurs | `/models` | moyenne | registre, budget, nom de référence du secret seulement |
| Coûts et abonnements | `/costs` | moyenne | neuf postes, abonnements |
| Risques et incidents | `/risk` | moyenne | consommation des limites, budgets de perte, incidents |
| Mandats et autorisations | `/mandates` | moyenne | mandats signés, brouillons (signature au 4.7), mode réel verrouillé |
| Journal d'audit | `/audit` | moyenne | 5 000 événements virtualisés, filtres, vérification du chaînage des empreintes |
| Services et intégrité | `/system` | moyenne | services, versions, points de contrôle |
| Préférences | `/settings` | moyenne | thème, densité, palette P&L, source de données, raccourcis |
| Système de composants | `/design-system` | référence | voir plus haut |

Toute action future est un bouton désactivé qui indique son jalon (« Disponible au jalon 4.7 ») ; aucune ne simule
un succès. Les états vides expliquent pourquoi la liste est vide et ce qui la remplira.

### Navigation

Barre latérale repliable (groupes : supervision, trading, décisions, intelligence, recherche, gouvernance, système),
palette de commandes Ctrl+K (écrans et décisions), barre d'onglets sous 768 px, filtres dans l'URL (liens
partageables, retour arrière cohérent), tableaux triables au clavier et virtualisés au-delà de quelques centaines de
lignes.

## Sécurité

- **CSP** injectée au build : `default-src 'self'`, scripts du même origine seulement, `object-src 'none'`,
  `base-uri 'none'`, `form-action 'none'`. `style-src` autorise `'unsafe-inline'` parce que la bibliothèque de
  graphiques pose des attributs `style` sur ses calques. `frame-ancestors` sera envoyé en en-tête par l'API (4.2).
- **Aucun tiers** : ni CDN, ni police distante, ni télémétrie ; `check-bundle.mjs` échoue si un hôte inattendu
  apparaît dans le build.
- **Service worker** (`public/sw.js`) : ne met en cache que la coquille et les ressources statiques hachées du même
  origine ; jamais `/api/`, jamais une requête qui porte `Authorization`, jamais une requête autre que GET ni d'un
  autre origine. Navigation en réseau d'abord, coquille en secours hors ligne. Politique vérifiée par
  `src/app/serviceWorker.test.ts`.
- **Serveurs** : développement et prévisualisation sur `127.0.0.1` seulement.
- **Contenu externe** : dépêches, preuves et contenus de sources portent la marque « non fiable » et ne sont jamais
  rendus en HTML.
- **Secrets** : l'interface n'en affiche, n'en stocke et n'en demande aucun ; les modèles montrent le nom de la
  référence (`secret_ref`), jamais la valeur. `localStorage` ne garde que les préférences d'affichage.
- **npm** : `.npmrc` impose versions exactes, `package-lock.json`, `ignore-scripts=true` et `engine-strict`.

## Dépendances

Versions exactes, installées par `npm ci`. `npm audit` : 0 vulnérabilité (2026-12-07). 183 paquets au total, dont 46
embarqués dans l'application.

| Paquet | Version | Licence | Raison |
| --- | --- | --- | --- |
| react, react-dom | 19.3.1 | MIT | rendu |
| @tanstack/react-router | 1.171.0 | MIT | routes typées, filtres dans l'URL, chargement des écrans à la demande |
| @tanstack/react-query | 5.108.6 | MIT | cache de lecture, états de chargement et d'erreur |
| @tanstack/react-virtual | 3.14.32 | MIT | tableaux longs (audit, transactions) |
| react-aria-components | 1.23.0 | Apache-2.0 | onglets, sélecteurs, dialogue de la palette accessibles |
| lightweight-charts | 5.3.0 | Apache-2.0 | chandeliers et équité ; logo d'attribution conservé comme l'exige la licence |
| d3-scale, d3-shape | 4.0.3, 3.2.1 | ISC | graphiques SVG légers (barres, intervalles, courbes) |
| lucide-react | 1.88.0 | ISC | icônes |
| @fontsource/ibm-plex-sans, -mono | 5.3.1, 5.3.2 | OFL-1.1 | polices locales |

Licences des 46 paquets embarqués : MIT, Apache-2.0, ISC, OFL-1.1 (polices), 0BSD (`tslib`), Unlicense (`isbot`).
Outils de développement seulement : vite 8.4.1, vitest 5.1.2, jsdom 31.0.1, @testing-library, axe-core 4.14.1,
Biome 2.6.10, TypeScript 5.9.3, json-schema-to-typescript 16.0.0 ; on y trouve aussi des licences MPL-2.0
(axe-core), BlueOak, BSD et PSF/Python-2.0, toutes permissives et hors de l'application livrée.

Écartés : TanStack Table (v9 trop récente ; tableau triable maison), `vite-plugin-pwa` (Workbox lourd ; service
worker maison d’une soixantaine de lignes), TypeScript 7 (portage natif trop récent), Playwright (navigateurs de plusieurs centaines
de Mo, en attente de l'accord de la coordination).

### Budgets (gzip, build du 2026-12-07)

| Mesure | Budget | Mesuré |
| --- | --- | --- |
| Point d'entrée | 180 kB | 161,4 kB |
| Plus gros morceau chargé à la demande | 70 kB | 55,9 kB (graphiques en chandeliers) |
| JavaScript total | 420 kB | 298,1 kB en 23 fichiers |
| CSS total | 20 kB | 15,9 kB |

Les écrans, la palette Ctrl+K et la bibliothèque de chandeliers se chargent à la demande.

## Internationalisation

Tous les textes sont dans `src/i18n/fr.ts`, objet typé : une clé manquante ou mal orthographiée est une erreur de
compilation. `useI18n()` fournit les messages et la locale ; nombres, dates et pourcentages passent par `Intl` avec
cette locale. Ajouter une langue revient à fournir un objet du même type et à l'enregistrer dans `catalogues` (`src/i18n/index.tsx`).
Les heures affichées sont en UTC explicite.

## Tests et accessibilité

| Fichier | Vérifie |
| --- | --- |
| `src/lib/decimal.test.ts` | exactitude des décimaux, signes, arrondi `halfExpand`, pourcentages |
| `src/components/components.test.tsx` | chaîne de contrôle lisible, montants, action désactivée, tri et clavier des tableaux |
| `src/app/screens.test.tsx` | les 21 routes : titre, marqueurs « Simulation » et « Maquette », aucun bouton opérationnel actif, axe-core sans violation (WCAG 2.0, 2.1 et 2.2 A et AA, bonnes pratiques) |
| `src/app/serviceWorker.test.ts` | politique de cache du service worker |
| `src/screens/audit.test.ts` | détection d'une rupture du chaînage des empreintes |

### Contrôle dans un vrai navigateur

`npm run check:browser` (après `npm run build`) lance `ui/scripts/browser-check.mjs`. Le script ne télécharge rien :
il pilote le navigateur Chromium déjà présent (Microsoft Edge ou Google Chrome, ou celui que désigne `BROWSER_BIN`)
par le protocole DevTools, avec le client WebSocket intégré à Node 24, sur le build servi par `vite preview` en
`127.0.0.1`. Il vérifie :

- axe-core dans le moteur de rendu réel, **contraste compris** : 16 routes, deux thèmes, deux palettes P&L à
  1440 px, plus les deux thèmes à 375 px ;
- l'absence de débordement horizontal et de contenu rogné à 375, 768, 1280 et 1440 px ;
- le clavier : lien d'évitement en premier arrêt, indicateur de focus visible à chaque arrêt (70 tabulations sur
  quatre écrans), aucun piège, palette Ctrl+K (ouverture, focus, filtre, Entrée, Échap) ;
- les nombres au format français (virgule décimale) dans le texte affiché, hors identifiants et numéros de jalon ;
- au téléphone (375 px) : bandeau des priorités (incidents, protections, fraîcheur et provenance) en tête de la vue
  d'ensemble, aucune commande d'arrêt d'urgence présentée comme active, tous les onglets visibles, tableaux rendus
  en fiches dont chaque champ est étiqueté, clavier sur deux écrans ;
- aucune erreur de console ni violation de la CSP ;
- une mesure indicative de performance (DOMContentLoaded et LCP de la vue d'ensemble, build local).

`npm run check:browser:operational` construit le mode opérationnel (`dist-operational/`, sans fixture) et le
contrôle de la même façon, en deux temps : d'abord sans API (chaque bloc « API locale injoignable », environnement
« Inconnu », aucun zéro ni valeur de maquette), puis avec une API factice sur `127.0.0.1:8765` (réponses
`SIMULATED` de `ui/scripts/api-sample.json`, validées contre les modèles Pydantic). Il vérifie : axe dans les deux
thèmes à 1440 et 375 px, le débordement aux quatre largeurs, les priorités au-dessus de tout autre bloc, aucune
commande d'arrêt d'urgence, le clavier sur ordinateur et téléphone, et « Non disponible » sur sept autres vues.
Durée : environ 25 s. Le job CI `ui` exécute les deux contrôles.

Le navigateur dispose de 30 s pour ouvrir son port DevTools ; s'il échoue, sa sortie d'erreur est écrite dans
`browser-stderr.txt` (dossier `BROWSER_LOG_DIR`, l'artefact du job CI, ou le dossier temporaire).

### Cohérence des maquettes

`src/mocks/fixtures.test.ts` prouve que les données fictives ne se contredisent pas : chaque position est valorisée au
dernier cours, qui est la clôture de la dernière bougie ; l'entrée est dans la bougie de l'ouverture, et ni le stop ni
l'objectif n'ont été touchés depuis ; position et décision concordent (instant, sens, niveaux, côté du stop) ; le
risque de chaque intention découle de l'entrée, du stop, du volume et de la taille du contrat, reste sous 2 % du
capital de dimensionnement, et le refus du Risk Engine correspond à un risque ouvert supérieur à 3 % ; le solde plus
le latent égale l'équité ; une dépêche en quarantaine n'est jamais une preuve admise (elle reste au dossier, marquée
« Exclue de la décision » avec son motif) ; la comparaison A/B/C déclare l'écart de type de compte et n'est donc pas
présentée comme contrôlée ; une conclusion positive du laboratoire n'est jamais affichée comme une qualification.

Durée : environ 2 minutes. Code de sortie 1 si un écart est relevé, tous les écarts étant listés. Les runners GitHub hébergés ont Chrome et Edge
préinstallés : le script peut devenir un job CI sans installation.

Sa première exécution (2026-12-07) a relevé 298 écarts que jsdom ne voyait pas, tous corrigés au 4.1 : tons d'état
du thème clair sous 4,5:1 sur fond teinté (vert, ambre, rouge assombris), texte tertiaire du thème sombre sur ligne
sélectionnée, bandeau de maquette hors repère, bouton de recherche sans nom sur téléphone, nom accessible des badges
de provenance qui ne contenait pas le texte visible, graphique `role="img"` contenant le lien d'attribution, tableau
défilant non focalisable, focus déplacé dès le premier chargement. La revue des captures a ensuite corrigé
l'étiquetage des cartes de traders sur téléphone, la mini-courbe rognée, les libellés tronqués de la barre d'onglets
et les limites de risque affichées avec un point décimal.

## Captures

Les captures restent **hors du dépôt** (dépôt public). `npm run captures` les écrit avec une galerie `index.html`
dans `%USERPROFILE%\Downloads\traderia-captures\jalon-4.1\` (autre dossier : `node scripts/browser-check.mjs
--captures <dossier>`), après les mêmes contrôles :

- `NN-ecran-sombre-1440.png` et `NN-ecran-clair-1440.png` : 16 écrans, 1440 × 1000 px ;
- `NN-ecran-sombre-375.jpg` et `NN-ecran-clair-375.jpg` : 9 écrans de revue sur téléphone, 375 × 812 px, densité 2
  (émulation d'appareil par DevTools, ce qui lève la largeur minimale d'Edge sans interface).

Toutes portent le bandeau « Maquette — données fictives » : aucune n'est une mesure XM.
