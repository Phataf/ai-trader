# État du chantier 1 — Fin du lot 1 (jalons 1.3 à 1.12)

Fichier de continuité **propre à ce chantier**, tenu par sa session à chaque fin de jalon, décision du propriétaire
ou pause. Il prime sur la mémoire de la conversation. La coordination le reporte dans `docs/PROGRESS.md`,
`docs/NEXT_STEPS.md` et `CHANGELOG.md`.

| Élément | État |
| --- | --- |
| Prompt | `prompts/CHANTIER-1-*.md` |
| Worktree | `C:\Users\Administrateur\Downloads\tia-lot1` |
| Branche en cours | `lot1/jalon-1.3`, partie de `origin/main` à `efd28e6` (vérifié le 2026-12-06 : aucun écart) |
| PR en cours | PR du jalon 1.3 en cours d'ouverture (validée par le propriétaire et par la coordination) |
| Jalon en cours | 1.3 Port courtier et `FakeBroker` — code, tests et compléments demandés par le propriétaire terminés localement |
| Prochain point d'arrêt | Quatre contrôles verts sur la PR 1.3, puis fusion par le propriétaire ; ensuite le jalon 1.4 (branche `lot1/jalon-1.4` depuis `origin/main`), avec un arrêt avant toute connexion à un compte |

## Fait

- Jalon 1.3, port courtier dans `src/traderia/core/ports.py` (ajout autorisé à ce chantier, `COORDINATION.md` §2) :
  `MarketDataPort` (lecture du marché, pour la collecte) et `BrokerPort` (session, compte, positions, ordres,
  historique, `check`, `send`) ; types de valeur au niveau du courtier (`BrokerAccountInfo`, `BrokerTerminalInfo`,
  `BrokerSymbolInfo`, `BrokerTick`, `TickColumns`, `BarColumns`, `BrokerPosition`, `BrokerOrder`, `BrokerDeal`,
  `BrokerRequest` vérifiée à la construction, `BrokerCheckResult`, `BrokerTradeResult`) ; constantes brutes de MT5
  (`TradeRetcode`, `TradeAction`, `BrokerOrderType`, `FillingPolicy`, `TimePolicy`, `OrderState`, `DealTypeRaw`,
  `DealEntryRaw`, `DealReasonRaw`, `SymbolTradeMode`, `SwapMode`) ; erreurs typées (`BrokerConnectionError`,
  `BrokerDisconnectedError` = rien transmis, `BrokerOutcomeUnknownError` = issue inconnue, `BrokerSymbolError`).
- `src/traderia/mt5/fake_broker.py` : `FakeBroker` complet et programmable (docs/TESTING.md §4) : compte démo,
  concours ou réel simulé ; couverture ou compensation déclarées ; symboles fournis par le test ; prix poussés ou
  rejoués d'un CSV ; ticks et barres agrégées ; exécution au marché avec glissement ; requote en exécution instantanée ;
  ordres en attente, échéances (précise, jour) ; stops et objectifs déclenchés (au prix de l'écart) ; stop-out du
  courtier ; commissions ; swaps nocturnes (triple swap, rien le week-end) portés par la transaction de sortie ; marché
  fermé hors séances et le week-end ; refus du serveur (volume, remplissage, stops, prix, échéance, marge, modes du
  symbole, droits du compte, « Algo Trading », liaison, gel, aucune modification, position close, limite d'ordres) ;
  scénarios d'envoi (`ForceRetcode`, `Latency`, `Slippage`, `PartialFill`, `LoseResponse`, `Timeout`,
  `DisconnectBeforeSend`) ; pertes programmées du terminal ou de la liaison ; provenance `SIMULATED`.
- Tests : `tests/contract/test_broker_port.py` (forme des demandes, codes de retour, conformité des ports, absence de
  toute fonction de mouvement de fonds), `tests/unit/test_fake_broker.py`, `tests/fault/test_fake_broker_faults.py`,
  outillage `tests/fake_broker_support.py`, fichier de ticks fictif `tests/fixtures/fake_broker/ticks_testfx.csv`
  (symboles `TESTFX`, `TESTGOLD` : aucun nom ni aucune valeur XM).
- Documentation : `docs/contracts/README.md` « Port courtier » (détail promis au jalon 1.3) ; hypothèses `H-FAKE-01` à
  `H-FAKE-05` dans `docs/runbook/xm-facts.md` (simplifications du faux terminal à confirmer en démo).
- Compléments demandés par le propriétaire après la validation de principe (2026-12-06) :
  - garanties de transmission : `BrokerDisconnectedError` n'est levée que si la non-transmission est certaine
    (constatée avant tout appel au terminal) ; toute défaillance pendant l'appel lève `BrokerOutcomeUnknownError` ;
    `SendOutcome`, `classify_retcode` et la liste fermée `REFUSED_RETCODES` : `TIMEOUT`, `ERROR`, `CONNECTION` et
    tout code inconnu donnent `UNKNOWN` (hypothèse `H-MT5-03`) ; scénario `DisconnectDuringSend` du faux terminal ;
  - provenance : `src/traderia/core/provenance.py` (`operational_origin` refuse une source non XM ou d'un autre mode) ;
    `tests/unit/test_provenance_separation.py` (quatre barrières : source, connecteur, contrats, magasin de marché) ;
  - le faux terminal est explicitement présenté comme une simulation non fidèle à XM tant que les hypothèses
    `H-FAKE-*` ne sont pas vérifiées (docstring du module, `docs/contracts/README.md`).

## En cours

- PR du jalon 1.3 : ouverture, puis vérification des quatre contrôles requis. Suite prévue : jalon 1.4 (code du connecteur
  MT5, tests contre `FakeBroker`), sur une nouvelle branche `lot1/jalon-1.4` ; point d'arrêt avant toute connexion à un
  compte de démo.

## Décisions du propriétaire propres au chantier

- 2026-12-06 : le propriétaire demande de commencer effectivement l'implémentation du jalon 1.3 dans cette session,
  sans recommencer le cadrage (dispense explicite de la présentation préalable du plan pour ce jalon).
- 2026-12-06 : jalon 1.3 validé dans son principe. `core/ports.py` est conservé tel quel (découpage éventuel plus
  tard, seulement s'il améliore vraiment la maintenance). Une donnée simulée ne doit jamais pouvoir être enregistrée
  comme donnée XM : solution à proposer avec la coordination, sans modifier de contrat figé sans validation
  architecturale, avec des tests de non-contamination. « Rien transmis » seulement si c'est certain, sinon issue
  inconnue et réconciliation. Commit, push, PR et contrôles après la validation de la coordination ; aucune fusion.
- 2026-12-06, jalon 1.4 (après l'intégration de 1.3) : connecteur MT5 par les interfaces officielles, découverte
  dynamique, validation stricte du compte, refus du réel, reconnexion progressive, débits, erreurs temporaires ou
  permanentes, réconciliation, horodatages normalisés, codes de retour conservés, tests avec un adaptateur MT5
  simulé. Le propriétaire installe MT5 et crée le compte de démo A. Tests en lecture seule à préparer ; **aucune
  connexion effective sans son autorisation ; aucun ordre transmis à XM** sans validation de la phase.

## Propositions à la coordination (fichiers transversaux, contrats, migrations, dépendances)

Envoyées le 2026-12-06 à la session de coordination. **Réponse du même jour : verdict favorable.**
- `core/ports.py`, `SendOutcome`, `classify_retcode`, `REFUSED_RETCODES` et la section du README acceptés.
- Ajustement demandé et fait : `Timeframe` défini une seule fois dans `core/contracts/market.py` (alias additif, sans
  changement de schéma). Le chantier 2 l'importera depuis `traderia.core.contracts.market` après la fusion de 1.3.
- Recommandation suivie : la provenance est déplacée dans `src/traderia/core/provenance.py`, pour la collecte (1.5).
- Propositions a), b), c) reprises dans l'**ADR 0034** « Provenance stricte et cloisonnement des données simulées »
  (proposée, en attente du propriétaire) : migration **0003** (et non 0002) avec un type d'environnement de base,
  OPERATIONAL ou SIMULATION, et des déclencheurs ; contrats v2 et garde de test portés par la coordination ;
  `operational_origin` sera adapté à l'environnement au jalon 1.4, après l'acceptation de l'ADR. Ce n'est pas un
  préalable à la PR 1.3.
- Ordre d'intégration : PR 1.3, puis PR 2.1 rebasée, puis contrats v2 et migration 0003.
- Règle de ressources : pendant le développement, tests ciblés et `-m "not demo and not integration"` ; la suite
  complète avec PostgreSQL seulement avant un commit ou une PR, une session à la fois, sur feu vert de la coordination
  et avec au moins 1,5 Go de mémoire libre.

Propositions initiales :

1. **Relecture de `core/ports.py`** (ajout du port courtier) : le propriétaire le garde tel quel pour l'instant.
2. **Provenance**, proposition à arbitrer (ADR éventuelle) :
   a) ADR « Séparation des provenances simulées » : la provenance vient de la source, jamais de la configuration ;
      l'adaptateur MT5 (1.4) ne déclare `XM_DEMO` qu'après la vérification du compte et seulement s'il pilote le vrai
      module `MetaTrader5` (contrôle d'identité du module) ; un module simulé injecté en test donne `SIMULATED` ;
   b) migration 0002 (numéro à réserver) : la CHECK de 0001 admet `SIMULATED` partout ; restreindre `data_origin` à
      `XM_DEMO` dans `deals`, `trades`, `ledger_entries`, `account_snapshots`, `symbol_specs`, `certificates` ;
      `SIMULATED` et `EXTERNAL_HISTORICAL` admis seulement dans `lab.*` et les tables de recherche ;
   c) statistiques et qualification : vues et requêtes de la porte et des rapports filtrant `data_origin` XM, avec un
      test d'intégration prouvant que des lignes `SIMULATED` n'entrent dans aucune statistique ni dans aucun
      `evidence_sha256`.
   b) et c) touchent `storage/`, les migrations et `lab` : hors de mon périmètre, non faits.
3. `docs/contracts/README.md` : section « Port courtier » complétée par ce chantier (provenance, classement des issues) ;
   relecture demandée.

## Anomalies ouvertes

- (aucune)

## Résultats de tests réellement exécutés

2026-12-06, poste du propriétaire (Windows 10, Python 3.13 par `uv`), worktree `tia-lot1` :

- Référence avant le jalon : `uv run pytest -m "not demo"` : 584 réussis, 1 ignoré (refus du coffre hors Windows).
- Après le jalon : `uv run pytest -m "not demo" --cov --cov-report=json` : **681 réussis, 1 ignoré** ; couverture
  totale 93,43 % (seuil 85 %) ; `core/ports.py` 99 %, `mt5/fake_broker.py` 98 % ;
  `scripts/check_branch_coverage.py` : `control/` 100 % de 58 branches, `mt5/gateway` en attente de son jalon.
- Deux erreurs mypy de typage dans `tests/unit/test_fake_broker.py` corrigées ensuite ; relancés : `uv run mypy`
  (126 fichiers, aucune erreur), `pytest tests/unit/test_fake_broker.py` (53 réussis).
- `uv run ruff check .` et `uv run ruff format --check .` : propres. `uv run lint-imports` : 9 contrats tenus, 0 rompu.
- `uv run python scripts/export_schemas.py` : aucun schéma modifié (aucun contrat figé touché).
- gitleaks non lancé localement (contrôle `secrets-scan` de la CI) ; le seul « mot de passe » des tests est la valeur
  fictive `not-a-real-password` enveloppée dans `SecretValue`.

- Après les compléments (même jour) : `uv run pytest -m "not demo" --cov --cov-report=json` : **704 réussis,
  1 ignoré**, couverture 93,53 % ; branches de `control/` 100 % ; ruff, format, mypy (128 fichiers), lint-imports
  (9 contrats tenus) : propres ; schémas inchangés.
- Après les ajustements de la coordination (`Timeframe` dans `core/contracts/market.py`, provenance déplacée dans
  `core/provenance.py`) : `pytest -m "not demo and not integration"` 604 réussis, 1 ignoré ; puis, créneau
  PostgreSQL accordé par la coordination, `pytest -m "not demo" --cov` : **704 réussis, 1 ignoré**, couverture
  93,53 % ; ruff, format, mypy, lint-imports propres ; schémas inchangés.

## Compte rendu du jalon 1.3 (format de `prompts/LOT-1.md` §7)

```
Jalon : 1.3 Port courtier et faux terminal
Fait : BrokerPort et MarketDataPort dans core/ports.py ; FakeBroker programmable (mt5/fake_broker.py) ; classement
       des issues d'envoi (SendOutcome) ; garde de provenance (core/provenance.py) ; 120 tests nouveaux (contrat,
       unitaires, pannes, non-contamination) ; documentation du port ; hypothèses H-FAKE-01 à 05, H-MT5-03.
Tests : pytest -m "not demo" 704 réussis / 1 ignoré, couverture 93,53 % ; ruff, format, mypy strict, lint-imports,
        export des schémas : propres (détail ci-dessus).
Critères d'acceptation couverts : aucun critère AC n'est propre au jalon 1.3 ; préparation de AC1-08 (le faux terminal
       rapporte un compte réel, de concours ou en compensation et la photographie bloque tout ordre :
       test_reported_modes_feed_the_account_refusals), de AC1-12 et des pannes de docs/TESTING.md §5 (réponse perdue,
       délai dépassé, terminal perdu, exécution partielle : tests/fault/test_fake_broker_faults.py), de AC1-15 (mode de
       remplissage refusé : INVALID_FILL). Preuves complètes aux jalons 1.4 et 1.7.
Écarts et décisions : présentation préalable du plan dispensée par le propriétaire ; types du port au niveau du
       courtier (pas de contrats figés modifiés) ; simplifications du faux terminal nommées H-FAKE-*.
Questions : propositions 1 à 3 ci-dessus (coordination) ; accord pour le commit et la PR du jalon 1.3.
Suite : jalon 1.4 (code du connecteur MT5 contre FakeBroker), point d'arrêt avant la première connexion en démo.
```
