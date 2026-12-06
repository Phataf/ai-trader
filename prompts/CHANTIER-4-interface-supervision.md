# Chantier 4 — Interface de supervision (lot 4)

Prompt de session Claude Code, rédigé à la clôture du jalon 1.2 (2026-12-06). À lire avec `CLAUDE.md`,
`docs/PROGRESS.md`, `docs/NEXT_STEPS.md`, `docs/REFERENCE.md` (interface, ADR 0015 : VPN et passkeys), `ui/README.md`
et `docs/reports/jalon-1.2.md` (§12).

## Branche et worktree

```powershell
git worktree add ..\tia-interface -b lot4/interface main
```

PR par incrément, fusionnée par le propriétaire seulement, CI verte.

## Périmètre

- `ui/` : React et TypeScript (Vite, PWA), responsive ;
- `src/traderia/api/` : lecture seule tant que le jalon 1.9 n'a pas livré l'API minimale (santé, état, positions,
  cycle, collecte, arrêt d'urgence) ; aucun import de `traderia.mt5`.

Interdit : tout ordre depuis l'API ou l'interface (contrat import-linter « L'API et l'interface ne passent jamais
d'ordre directement ») ; tout secret dans le navigateur ; toute commande de retrait, de dépôt ou de transfert.

## Interfaces stabilisées à utiliser

- Rôle PostgreSQL `tia_ui` : lecture seule de tout `tia` et du schéma `lab` (vérifié par les tests de moindre
  privilège) ; aucune écriture possible, même en cas d'erreur de l'API.
- Vues : intentions, décisions, commandes, comptes rendus, transactions, registre comptable par (compte, mandat),
  cycles et clôtures, budgets, alertes, état des services (`service_states`), files (compteurs : la sécurité au
  niveau des lignes masque aujourd'hui les messages à `tia_ui` ; une vue d'agrégats passera par une migration `0002`
  présentée au propriétaire),
  expériences A/B/C (comparaison contrôlée et recherche libre affichées séparément), coûts.
- Intégrité : afficher le résultat de `traderia db verify` (problèmes, points de contrôle vérifiés).
- Chaque chiffre porte sa provenance (`data_origin`) ; `SIMULATED` et `EXTERNAL_HISTORICAL` ne sont jamais présentés
  comme des mesures XM.

## Travail attendu

1. Squelette PWA, navigation, thème clair et sombre, accessibilité.
2. API de lecture (FastAPI, liée à 127.0.0.1) sur `tia_ui` ; contrats de réponse typés ; tests sans réseau.
3. Vues de supervision et d'administration, puis conversation avec l'agent (lot 3) et administration des modèles,
   sources et abonnements.
4. Passkeys et accès VPN (ADR 0015) avant toute exposition hors du poste.

## Indépendant du connecteur XM

Toute l'interface se construit sur une base de test peuplée de données fictives (`SIMULATED`, marquées comme
telles à l'écran). Le branchement sur l'API minimale attend le jalon 1.9.

## Ressources

Serveur Vite et Node (300 à 600 Mo). Ne pas lancer en même temps que la collecte continue et un backtest lourd sur
le poste de 16 Go.

## Compte rendu

Format de `prompts/LOT-1.md` §7 ; `docs/PROGRESS.md` et `docs/NEXT_STEPS.md` à jour.
