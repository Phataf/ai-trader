# Chantier 1 — Connecteur XM/MT5, collecte et passerelle (lot 1 : jalons 1.3, 1.4, 1.5, 1.7)

Prompt de session Claude Code, rédigé à la clôture du jalon 1.2 (2026-12-06). À lire avec `CLAUDE.md`,
`docs/PROGRESS.md`, `docs/NEXT_STEPS.md`, `prompts/LOT-1.md` (§4, jalons 1.3 à 1.7, §5 et §7) et
`docs/reports/jalon-1.2.md` (§12, interfaces stabilisées).

## Branche et worktree

```powershell
git worktree add ..\tia-connecteur -b lot1/chantier-connecteur main
```

Une PR par jalon (1.3, 1.4, 1.5, 1.7), fusionnée par le propriétaire seulement, CI verte (Linux, Windows,
`integration-pg`, Gitleaks). Rebase sur `main` avant chaque PR.

## Périmètre (paquets modifiables)

- `src/traderia/mt5/` (seul paquet qui importe `MetaTrader5`), `FakeBroker` et port courtier ;
- `src/traderia/collect/` (à créer) : collecte des spécifications, ticks, spreads, barres M1, marge, horloge,
  calendrier (via le gardien), contrôle qualité, rattrapage ;
- `tests/` correspondants, `docs/runbook/xm-facts.md`, `docs/runbook/` (procédures de connexion en démo).

Interdit : modifier `core/contracts` (contrats figés : ADR et accord du propriétaire), `control/`, `storage/` hors
correctif validé, la migration `0001` (toute évolution du schéma = nouvelle migration `0002`, présentée d'abord).

## Interfaces stabilisées à utiliser (jalon 1.2)

- `ContractStore(engine)` (`storage/db/records.py`) sous le rôle `tia_exec` : `ExecutionReport`, `DealRecord`
  (idempotent par `(login, serveur, ticket)`), `TradeRecord` (révisions), `AccountSnapshot`, `SymbolSpec`,
  `CalendarEvent`, alertes. Lecture à une date : `symbol_spec_as_of`, `calendar_as_of`.
- `PgQueue` (`storage/db/queues.py`) : consommer `exec.commands`, publier `control.reports`. Livraison au moins une
  fois : la passerelle reste seule garante du « au plus une fois » chez XM (commentaire `order_comment(command_id)`,
  état `UNKNOWN`, réconciliation, jamais de renvoi ; AC1-12).
- `MarketStore` (`storage/market.py`) : ticks, barres, spreads en Parquet, provenance `XM_DEMO`, `available_at` et
  `ingested_at` ; fusion quotidienne ; jamais `XM_REAL`.
- Horloge `Clock` injectée ; secrets par `SecretStore` (jamais d'import de `traderia.vault` hors amorçage CLI).

## Travail attendu

1. 1.3 — port courtier au niveau des contrats ; `FakeBroker` programmable (codes de retour, déconnexion, réponse
   perdue, exécution partielle, latence, modes de remplissage, marché fermé, week-end, swaps).
2. 1.4 — session MT5 (terminal portable, identifiants du coffre), vérification du compte avant toute action (numéro,
   serveur, `trade_mode` = démo, devise, levier), reconnexion AC1-10, ordonnanceur à un seul fil d'appel, horloge du
   serveur (AC1-22), découverte des symboles. **Point d'arrêt : avant la première connexion à un compte de démo** ;
   le propriétaire crée les comptes et saisit les mots de passe lui-même.
3. 1.5 — collecte quotidienne et continue (AC1-20 à AC1-24), rapport de trous, rattrapage après coupure.
4. 1.7 — machine à états de la passerelle, `order_check` puis `order_send`, réconciliation, positions sans stop,
   gestion (stop rapproché seulement, fermeture partielle et totale) ; tests de propriétés AC1-12 et pannes de
   `docs/TESTING.md` §5. **Point d'arrêt : avant le premier ordre en démo.**

## Ce qui exige le terminal XM (et ce qui n'en dépend pas)

- Sans terminal : port courtier, `FakeBroker`, machine à états, tests de propriétés, collecte contre `FakeBroker`,
  écriture PostgreSQL et Parquet, contrôle qualité sur données fictives (`SIMULATED`).
- Avec terminal de démo : hypothèses H-ACC-*, H-SYM-*, H-RATE-01, H-MT5-*, S1 et S3, faits XM (`xm-facts.md`), recette.
  MT5 et MetaEditor ne sont pas encore installés : procédure `docs/runbook/install-poste-dev.md`.

## Ressources

Un terminal MT5 (300 à 500 Mo), les tests et le conteneur PostgreSQL partagé (base de test jetable par session).
Ne pas lancer la collecte continue en même temps que l'interface en mode développement et le laboratoire sur le poste
de 16 Go (voir `docs/reports/jalon-1.2.md` §8).

## Compte rendu

Format de `prompts/LOT-1.md` §7 à chaque jalon ; `docs/PROGRESS.md` et `docs/NEXT_STEPS.md` à jour.
