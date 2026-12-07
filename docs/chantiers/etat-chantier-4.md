# État du chantier 4 — Interface de supervision (lot 4, jalons 4.1 à 4.7)

Fichier de continuité **propre à ce chantier**, tenu par sa session à chaque fin de jalon, décision du propriétaire
ou pause. Il prime sur la mémoire de la conversation. La coordination le reporte dans `docs/PROGRESS.md`,
`docs/NEXT_STEPS.md` et `CHANGELOG.md`.

| Élément | État |
| --- | --- |
| Prompt | `prompts/CHANTIER-4-*.md` |
| Worktree | `C:\Users\Administrateur\Downloads\tia-interface` |
| Branche en cours | `lot4/jalon-4.1` (créée le 2026-12-06 par la coordination, réalignée sur `main` `f0f460a` le 2026-12-07 par avance rapide, sans commit propre) |
| PR en cours | Aucune |
| Jalon en cours | 4.1 Squelette PWA et maquettes — **réalisé le 2026-12-07**, contrôles verts, commit local sur `lot4/jalon-4.1` ; ni push ni PR |
| Prochain point d'arrêt | Revue du 4.1 par le propriétaire (captures dans `docs/ui/captures/`) ; accord pour pousser la branche et ouvrir la PR |

## Fait

- 2026-12-07, jalon 4.1 : application `ui/` (React 19, TypeScript strict, Vite 8, PWA), port de lecture
  `DataSource` sans écriture et source fictive `SIMULATED` à horloge figée, types générés depuis `schemas/`,
  décimaux exacts en chaînes, système de conception (jetons, deux thèmes, palette P&L accessible, environnements),
  composants partagés, coquille (barre latérale repliable, Ctrl+K, densité, barre d'onglets mobile), sept écrans haute
  fidélité et huit vues secondaires réelles, tests (79), budgets du build, CSP, service worker sans cache de données,
  captures (32 PNG à 1440 px, sombre et clair ; 7 JPG à 375 px), documentation `docs/ui/README.md`.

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
- **Playwright** (plus tard, accord requis) : tests de bout en bout et de contraste dans un vrai navigateur ; quelques
  centaines de Mo de navigateurs.
- `@types/node` non installé : la configuration Vite n'en a pas besoin aujourd'hui ; à ajouter seulement si un
  script de build l'exige.
- Contrats `intelligence` et `decisions` encore en brouillon : l'interface lit les champs actuels sans les modifier ;
  toute évolution de ces contrats se reporte par `npm run contracts:gen`.

## Anomalies ouvertes

- (aucune) — limites connues : contraste non vérifié automatiquement (axe sous jsdom ne rend rien) ; captures
  téléphone prises dans le navigateur intégré, pas par le script (Edge sans interface refuse moins d'environ 500 px).

## Résultats de tests réellement exécutés

- 2026-12-07, `npm run check` dans `ui/` : `contracts:check` ok ; Biome ok ; `tsc --noEmit` ok ; Vitest 5 fichiers,
  **79 tests passés** ; build ok ; `check-bundle` ok (entrée 161,4 kB gzip pour 180 ; JavaScript total 298,1 kB pour
  420 ; CSS 15,9 kB pour 20).
- 2026-12-07, `npm audit` : 0 vulnérabilité (183 paquets).
- Vérifications manuelles : clavier complet ; rendu à 1440, 1280, 768 et 375 px dans les deux thèmes ; absence de
  débordement horizontal vérifiée par script sur toutes les routes à 375 px.
- Les suites Python (`pytest`, ruff, mypy, lint-imports) n'ont pas été lancées : le 4.1 ne touche à aucun fichier
  Python.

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
Suite : 4.2 API de lecture (dépend du jalon 1.2) ; en attendant, aucun travail hors maquettes.
```
