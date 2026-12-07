# État du chantier 1 — Fin du lot 1 (jalons 1.3 à 1.12)

Fichier de continuité **propre à ce chantier**, tenu par sa session à chaque fin de jalon, décision du propriétaire
ou pause. Il prime sur la mémoire de la conversation. La coordination le reporte dans `docs/PROGRESS.md`,
`docs/NEXT_STEPS.md` et `CHANGELOG.md`.

| Élément | État |
| --- | --- |
| Prompt | `prompts/CHANTIER-1-*.md` |
| Worktree | `C:\Users\Administrateur\Downloads\tia-lot1` |
| Branche en cours | `lot1/jalon-1.4`, partie de `origin/main` à `81ec0c9` (fusion de la PR n°11, jalon 1.3) |
| PR en cours | PR n°14, « Jalon 1.4, partie A : connecteur MT5 sans traductions » (ouverte le 2026-12-07, aucune fusion de ce chantier) ; PR n°11 du jalon 1.3 fusionnée |
| Jalon en cours | 1.4 Connecteur MT5 — adaptateur, session, limites, horloge, découverte, réconciliation et tests sans terminal écrits localement |
| Prochain point d'arrêt | (1) contrôles de la PR n°14, puis décision du propriétaire ; (2) **accord du propriétaire avant la première connexion au compte de démo** ; (3) contrats v2 fusionnés avant toute traduction en contrats |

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

## Jalon 1.4 — connecteur MT5 (partie A en PR n°14 ; partie B à venir)

Fichiers nouveaux, dans `src/traderia/mt5/` (seul paquet à importer `MetaTrader5`) :

- `official.py` : seul import du paquet officiel ; `is_official_module` (même objet que `sys.modules`, même nom,
  fichier appartenant à la distribution `MetaTrader5` installée : un module simulé, même enregistré sous ce nom,
  n'est jamais « officiel »).
- `errors.py` : codes `last_error()` conservés ; classement TEMPORAIRE / PERMANENT, code inconnu = permanent
  (H-MT5-04) ; `Mt5Error`, `Mt5ConnectionError`, `AccountVerificationError`, `NotVerifiedError`.
- `accounts.py` : `DemoAccountConfig` (`mode: DEMO` seul, `account_ref` `xm-demo-*`, `secret_ref` cloisonné) ;
  `load_demo_accounts` refuse un compte réel dès le chargement ; `check_account` (réel, concours, mode inconnu,
  numéro, serveur, devise, levier, couverture, liaison) ; `blocking_for_orders`.
- `adapter.py` : `Mt5Broker`, port courtier sur un module MetaTrader5 injecté. Identifiants refusés avant
  `initialize` s'ils ne sont pas ceux de la configuration ; vérification juste après, session fermée au moindre écart
  (et stop-out en pourcentage, H-ACC-03) ; provenance `XM_DEMO` seulement si paquet officiel ET compte vérifié,
  `SIMULATED` sinon ; **lecture seule par défaut** (`check` et `send` refusés avant tout appel) ; `send` :
  `BrokerDisconnectedError` seulement sur constat AVANT `order_send` (session fermée, `terminal_info` vide ou sans
  liaison), toute exception ou réponse vide = `Mt5OutcomeUnknownError` avec le code (H-MT5-06) ; `retcode` et
  commentaire bruts conservés, `retcode_external` journalisé ; limites appliquées avant chaque appel ; conversions
  brutes (heures du serveur, `Decimal` par `repr`, 0 = absent) ; valeur hors périmètre (stop-limit manuel) signalée,
  jamais ignorée. Aucune traduction en contrats (attente des contrats v2).
- `rate_limit.py` : seaux par terminal, par compte et par symbole de `config/compliance.yaml`, vides au démarrage,
  plafond par minute glissante, attente avant l'appel.
- `session.py` : `SessionSupervisor` ; secret lu au coffre à chaque tentative ; attente exponentielle 1 s à 300 s,
  gigue ± 25 % ; au-delà de 5 tentatives en dix minutes : pause et alerte ; erreur permanente : arrêt jusqu'à
  `resume()` ; reconnexion = revérification du compte et `reconciliation_required`.
- `server_clock.py` : décalage serveur-UTC au quart d'heure, tick ancien rejeté, changement d'heure confirmé par deux
  mesures et daté ; `ServerClockSample` (contrat sans provenance de marché) ; H-CLK-01, H-CLK-02.
- `discovery.py` : catalogue lu du terminal, différences (apparus, disparus, caractéristiques modifiées, spread exclu),
  `classify_asset` (H-SYM-03).
- `reconcile.py` : recherche par commentaire et numéro magique dans positions, ordres, historiques ; `FOUND`,
  `NOT_FOUND` (fenêtre rendue), `AMBIGUOUS`.

`.gitignore` : `config/demo/accounts.yaml` (fichier rempli, local au poste et au VPS).

Tests : `tests/mt5_simulator.py` (module MetaTrader5 simulé adossé au `FakeBroker`, pannes injectables),
`tests/mt5_support.py`, `tests/unit/test_mt5_adapter.py`, `test_mt5_rate_limit.py`, `test_mt5_session.py`,
`test_mt5_clock_discovery.py`, `test_mt5_accounts_official.py` (dont un test Windows qui compare les constantes au
paquet officiel, import seul), `test_mt5_demo_guard.py`, `tests/fault/test_mt5_send_faults.py`.
Préparé, **non lancé** : `tests/demo/test_mt5_readonly.py` (lecture seule) et la procédure
`docs/runbook/mt5-premiere-connexion-demo.md`. Hypothèses ajoutées à `xm-facts.md` : H-MT5-04 à 06, H-ACC-03,
H-CLK-01, H-CLK-02, H-SYM-03.

Reste du jalon 1.4 après les points d'arrêt : première connexion en démo (accord du propriétaire), traductions en
contrats v2 (après leur fusion), `operational_origin` selon le type d'environnement (ADR 0034), ordonnanceur à priorités
du fil unique (ADR 0003), service du connecteur.

## Décisions du propriétaire propres au chantier

- 2026-12-06 : le propriétaire demande de commencer effectivement l'implémentation du jalon 1.3 dans cette session,
  sans recommencer le cadrage (dispense explicite de la présentation préalable du plan pour ce jalon).
- 2026-12-06 : jalon 1.3 validé dans son principe. `core/ports.py` est conservé tel quel (découpage éventuel plus
  tard, seulement s'il améliore vraiment la maintenance). Une donnée simulée ne doit jamais pouvoir être enregistrée
  comme donnée XM : solution à proposer avec la coordination, sans modifier de contrat figé sans validation
  architecturale, avec des tests de non-contamination. « Rien transmis » seulement si c'est certain, sinon issue
  inconnue et réconciliation. Commit, push, PR et contrôles après la validation de la coordination ; aucune fusion.
- 2026-12-06 (coordination) : PR n°11 fusionnée ; **ADR 0034 acceptée** par le propriétaire, avec quatre exigences
  ajoutées (versions explicites et tableau de compatibilité, documents signés jamais réécrits, migration 0003 sans
  réécriture de lignes, tests contre la contamination). La coordination fait les contrats v2 dans une PR dédiée :
  aucune traduction depuis le `FakeBroker` vers ces contrats avant sa fusion. Une migration appliquée n'est plus
  modifiée ; toute nouvelle table de 1.5 à 1.10 prend le numéro libre suivant (0004 au plus tôt), réservé auprès de la
  coordination. Arrêt avant toute connexion à un compte.
- 2026-12-07 (coordination) : feu vert pour la suite PostgreSQL, puis la PR 1.4 partielle (« partie A : connecteur
  sans traductions »), le jalon n'étant pas déclaré clos. `config/demo/accounts.yaml` rempli va dans `.gitignore`
  (dépôt public : numéro et serveur identifient le propriétaire) ; une seule ligne ajoutée, avec un test
  `git check-ignore` ; l'exemple reste suivi. Ne jamais recopier un numéro de compte réel.
- 2026-12-06, consignes du propriétaire pour 1.4 : connecteur effectif par les interfaces officielles, tests
  indépendants du terminal ; attention à l'identification du compte, au refus systématique du réel, à la découverte
  des symboles, aux horodatages, aux déconnexions et à la reconnexion progressive (pas de boucle agressive), aux
  limites de requêtes, à la distinction erreur certaine / issue inconnue, aux codes MT5, à la réconciliation et à la
  provenance authentique. Attendre les contrats v2 pour les conversions qui en dépendent. Tests de connexion et de
  lecture seule préparés, **première connexion seulement avec son autorisation** ; aucun ordre, réel ou de démo, dans
  un test de connexion. Aucune fusion automatique.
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

- Hors périmètre, signalée à la coordination le 2026-12-07 : `tests/unit/test_hmac_keyring.py::
  test_tampered_command_is_refused` échoue au hasard (environ une fois sur 32). Il altère le commentaire en remplaçant
  son dernier caractère par « X » ; ce caractère, aléatoire (base32 de `uuid7`), vaut parfois déjà « X » : la
  commande n'est alors pas modifiée et la signature reste valide. Défaut du test, pas de la vérification. Non modifié
  par ce chantier (règle 11, périmètre de la coordination).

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

- Jalon 1.4 (2026-12-07, développement, sans PostgreSQL) : tests ciblés du connecteur 84 réussis, 1 ignoré (test en démo, non lancé) ;
  `uv run pytest -m "not demo and not integration" --cov` : **687 réussis, 1 ignoré, 101 désélectionnés**,
  couverture 85,47 % (hors tests d'intégration) ; `mt5/` : adapter 94 %, session 97 %, rate_limit, discovery,
  reconcile, errors 100 %, server_clock 91 %, accounts 82 % avant les tests ajoutés ensuite ; `ruff check`, `ruff
  format`, `mypy` strict (src, tests, scripts : 145 fichiers) et `lint-imports` (9 contrats tenus) propres. Le test
  Windows d'identité du paquet officiel tourne sur ce poste (import seul, aucune connexion). Suite complète avec PostgreSQL
  (créneau accordé par la coordination, 3,4 Go de mémoire libre) : `uv run pytest -m "not demo" --cov` : premier
  passage 788 réussis, 1 échoué (test HMAC aléatoire, voir anomalies), 1 ignoré ; second passage **789 réussis,
  1 ignoré**, couverture 93,78 % ; branches de `control/` 100 % (58) ; mypy 147 fichiers propre ; schémas inchangés.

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
