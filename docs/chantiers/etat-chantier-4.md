# État du chantier 4 — Interface de supervision (lot 4, jalons 4.1 à 4.7)

Fichier de continuité **propre à ce chantier**, tenu par sa session à chaque fin de jalon, décision du propriétaire
ou pause. Il prime sur la mémoire de la conversation. La coordination le reporte dans `docs/PROGRESS.md`,
`docs/NEXT_STEPS.md` et `CHANGELOG.md`.

| Élément | État |
| --- | --- |
| Prompt | `prompts/CHANTIER-4-*.md` |
| Worktree | `C:\Users\Administrateur\Downloads\tia-interface` |
| Branche en cours | `lot4/jalon-4.1` (créée le 2026-12-06 par la coordination, réalignée sur `main` `db2154f` le 2026-12-07, sans commit propre) |
| PR en cours | Aucune |
| Jalon en cours | 4.1 Squelette PWA et maquettes — **non commencé** : présenter la compréhension et le plan, attendre la validation |
| Prochain point d'arrêt | Validation du plan du jalon par le propriétaire |

## Fait

- (rien encore)

## En cours

- (rien encore)

## Décisions du propriétaire propres au chantier

- 2026-12-06 : interface moderne, professionnelle, intuitive, responsive et fluide, proche d'un terminal financier
  professionnel avec une identité propre ; outils `impeccable`, `emilkowalski/skill` et `taste-skill` à utiliser
  quand ils améliorent la qualité, après vérification de leur disponibilité, sans leur transmettre de donnée
  sensible (prompt du chantier, §1 bis).
- 2026-12-07 : préparer le lancement sur les composants UX/UI **indépendants des futures API** (jalon 4.1 seulement :
  squelette, système de composants, navigation, thèmes, accessibilité, maquettes sur données fictives marquées),
  en tenant compte des ressources ; instructions relatives aux trois outils de conception conservées.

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

## Propositions à la coordination (fichiers transversaux, contrats, migrations, dépendances)

- (aucune)

## Anomalies ouvertes

- (aucune)

## Résultats de tests réellement exécutés

- (aucun)
