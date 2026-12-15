# État du chantier 1 — Fin du lot 1 (jalons 1.3 à 1.12)

Fichier de continuité **propre à ce chantier**, tenu par sa session à chaque fin de jalon, décision du propriétaire
ou pause. Il prime sur la mémoire de la conversation. La coordination le reporte dans `docs/PROGRESS.md`,
`docs/NEXT_STEPS.md` et `CHANGELOG.md`.

| Élément | État |
| --- | --- |
| Prompt | `prompts/CHANTIER-1-*.md` |
| Worktree | `C:\Users\Administrateur\Downloads\tia-lot1` |
| Branche en cours | `lot1/jalon-1.5`, rebasée sur `main` `d7c780a` (non poussée) ; `lot1/migration-0004` (migration renumérotée `0007`), rebasée sur `d7c780a` et poussée |
| PR en cours | PR n°27 (migration `0007`, budgets de requêtes du courtier), ouverte le 2026-12-08, fusion par le propriétaire ; PR du jalon 1.5 après la suite complète sur l'état rebasé et l'accord de la coordination |
| Jalon en cours | 1.5 Collecte des données XM : magasin, collecte, garde de disque et migration `0007` faits sur le FakeBroker et des bases filles jetables ; aucune connexion XM encore. Jalon 1.4 : **non validé** tant que les essais sur le véritable terminal n'ont pas eu lieu |
| Prochain point d'arrêt | (1) **feu vert explicite de la coordination** (ports MCP, coffre-fort, configuration locale) avant la première connexion au compte A (Hedge) : d'abord la **seule lecture bornée** (`test_mt5_readonly`, puis horodatage) ; le relevé détaillé des instruments pilotes après validation de cette étape ; aucun ordre, aucun `order_check` ; (2) aucune collecte intensive avant la validation des protections de provenance et des migrations ; comptes B et C inactifs |

## Décisions du propriétaire du 2026-12-07 (validation du plan du jalon 1.5 ; MetaTrader 5 installé)

- Plan du 1.5 validé ; implémentation autorisée sur le FakeBroker et les bases de simulation.
- Univers progressif, configurable et dynamique : phase pilote de 3 instruments (EURUSD, XAUUSD, US500 selon les noms
  réels chez XM), puis 6, puis 12 après validation de la consommation et de la qualité. Les caractéristiques de **tous**
  les symboles sont découvertes, sans collecte intensive automatique.
- Historique initial : 30 jours de barres M1 et 7 jours de ticks, par lots bornés ; mesurer l'espace avant d'étendre.
  **Disque D: saturé : aucune collecte volumineuse avant la résolution du stockage.**
- Intégrité : reçus vérifiés, écritures idempotentes, conflits signalés, première version conservée ; des ticks
  distincts de même horodatage ne sont jamais éliminés comme doublons ; distinguer heure de l'événement, clôture
  théorique d'une barre, première réception et disponibilité effective ; un historique téléchargé après coup n'est
  jamais présenté comme une observation dont le système disposait à l'époque.
- Budgets : fréquences proposées validées comme réglages initiaux configurables ; la fréquence de collecte des
  historiques n'impose pas celle de la future gestion des risques ; plafonds globaux, protection contre les processus
  concurrents et refus si le budget partagé est indisponible, conservés. Migration 0004 après la fusion de la PR n°21
  (fusionnée le 2026-12-07 à 12 h 25 UTC).
- Compte de démo A créé (MT5 Standard Démo, 100 USD, USD, levier 1:1000, **Netting**, « my.xm.com » affiché comme
  serveur). La session principale vérifie l'installation et accompagne le coffre-fort. Premiers tests en lecture
  seule autorisés **après validation des prérequis par la coordination** ; aucun ordre, aucune collecte volumineuse,
  aucun mode réel ; ne contourner aucun contrôle ; distinguer les faits XM observés des hypothèses du FakeBroker.
- Constat du chantier 1 : `ALLOWED_MARGIN_MODES` n'admet que la couverture ; `check_account` refuse un compte en
  compensation (`MARGIN_MODE_NOT_ALLOWED`) avant toute session vérifiée, donc avant toute lecture. Aucun contournement :
  signalé à la coordination ; options : compte de démo en couverture, ou ADR pour la compensation. « my.xm.com » est
  le site web, pas le nom d'un serveur MT5 : le nom exact se lit dans la fenêtre de connexion du terminal.

## Décisions du propriétaire du 2026-12-07, suite (compte A en couverture ; reprise du jalon 1.5)

- Changements du magasin de marché validés ; reprise depuis le commit local `3926b1a`.
- Trois comptes de démo : A Ultra Low Standard (100 USD), B Standard (100 USD), C Standard (100 USD). A recréé en
  **couverture (Hedge)** : XM Global Limited, serveur `XMGlobal-MT5 9`, démo, cotations récentes, trading
  algorithmique désactivé. **Aucun contrat modifié pour accepter la compensation (Netting).** B et C restent inactifs.
- Première connexion Python en lecture seule au compte A autorisée **après confirmation des prérequis par la
  coordination** ; aucun ordre transmis. À vérifier et consigner dans `docs/runbook/xm-facts.md`, en séparant faits
  XM et hypothèses du FakeBroker : identité et statut démo, devise, levier, mode de marge, stop-out, caractéristiques
  des instruments, spreads, swaps, horaires, modes d'exécution, profondeur de l'historique, horodatage des ticks et
  des barres.
- Disque D: : 245 Go libres. Progression 3, 6 puis 12 maintenue. Aucune collecte intensive avant la validation des
  protections de provenance et des migrations. Migration du budget partagé coordonnée avec la session principale
  selon la règle de numérotation en vigueur. Aucune fusion automatique, aucune activation réelle.

## Jalon 1.5 — fait (branche `lot1/jalon-1.5`, non poussée)

- Magasin de marché (`storage/market.py`) : `write` rend `WriteResult` (fichiers, écrits, doublons, conflits) ;
  conflit signalé (`market_conflict`, clé et empreintes seulement), première version conservée ; ticks distincts de
  même milliseconde conservés (`seq_in_msc`) ; `received_at` et `acquisition` (LIVE ou BACKFILL) ; vue `usable_at` =
  max(disponibilité, ingestion) ; barre reçue avant sa clôture théorique refusée ; ligne XM sans reçu vérifié refusée.
- Marqueur d'environnement `ENVIRONMENT.json` à la racine Parquet (créé une fois, jamais réécrit, empreinte) :
  OPÉRATIONNEL n'accepte que `XM_DEMO`, SIMULATION que `SIMULATED` ; sans marqueur, magasin en lecture seule.
- Garde de disque (`storage/disk.py`) : plancher d'espace libre (20 Go par défaut) avant chaque écriture et avant le
  compactage ; refus typé `DiskSpaceError`.
- Collecteur (`collect/`) : réglages (phases PILOT 3, EXTENDED 6, FULL 12 ; ticks 15 s, barres 60 s), registre de
  couverture JSONL en ajout seul, relevés incrémentaux depuis la frontière couverte, rattrapage borné après coupure,
  erreurs isolées par symbole, historique désactivé par défaut et borné, classification des trous, rapport quotidien
  de qualité, contrôle de démarrage (nature de la base = nature du marqueur). Flux réel `mt5/feed.py` par le service
  du connecteur, avec reçus.
- Garde des serveurs MCP de MetaTrader (ports 22345 et 22346) dans les tests de démo ; option `portable` du compte.
- Relevé en lecture seule des caractéristiques XM préparé (`tests/demo/test_mt5_facts.py`), **non lancé**.

## Migration 0007 (numéro provisoire 0004 ; branche `lot1/migration-0004`, PR n°27)

- Tables `tia.broker_budget_ceilings`, `tia.broker_budget_ceiling_history` (ajout seul pour tous, empreinte de
  `config/compliance.yaml`), `tia.connector_leases` (jeton de génération), `tia.broker_budget_reservations` (ajout
  seul, horloge de la base, références bornées) ; fonctions SECURITY DEFINER (bail et réservation par `tia_exec` ;
  plafonds et purge ≥ 24 h par `tia_ops`), `search_path = pg_catalog, tia, pg_temp`, aucun `EXECUTE` pour `PUBLIC` ;
  au plus 16 clés par réservation ; verrous consultatifs préfixés `broker:` ; `PgSharedBudget` refuse si le budget
  partagé est indisponible (`SharedBudgetUnavailableError`, codes de raison seulement dans les journaux).
- Remplacement des droits directs d'écriture des plafonds par une fonction : validé par le propriétaire le
  2026-12-08 sous réserve de la revue de sécurité de la coordination ; revue faite, points 1 à 5 intégrés (historique
  des plafonds, test de catalogue de toutes les fonctions `SECURITY DEFINER` de `tia` et `lab`, matrice des rôles par
  `tests/pg_support.service_roles`, `pg_temp` en dernier, entrées bornées, propriétaire tiré de `roles`).
- Numérotation définitive `0007` sur `0006` (ordre d'arrivée sur `main` ; `0004` et `0005` restent inutilisés).
  Épingles de tête à `0007` ; `test_lab_visibility` (chantier 2) vise `0006` explicitement (2 lignes, accord de la
  coordination).

## Essais réellement exécutés (2026-12-07)

- `lot1/jalon-1.5` : unitaires et contrats 1351 réussis, 1 ignoré (Windows) ; ruff, mypy strict (224 fichiers) et
  lint-imports (12 contrats) propres. Suite d'intégration complète non relancée sur cette branche depuis le collecteur.
- `lot1/migration-0004`, sur bases filles jetables (traderia_dev intacte) : suite complète `-m "not demo"` 1551
  réussis, 4 échecs (épingles de tête sur 0003 ; droit `UPDATE` des plafonds hors de `roles.MUTABLE`, constaté par le
  test de sécurité). Correctifs : épingles à 0004, test 0003 ciblé sur 0003, plafonds écrits par la seule fonction
  `set_broker_budget_ceiling` (test de sécurité inchangé). Ensuite : intégration 208/208, ruff, mypy, lint-imports
  propres.
- Aucune connexion à XM, aucun ordre, aucune collecte.

## Essais réellement exécutés (2026-12-08)

- `lot1/migration-0004` rebasée (`0007`), bases filles jetables : suite complète `-m "not demo"` 1682 réussis,
  1 ignoré, 1 échec intermittent hors chantier (`test_lab_visibility::test_a_live_read_during_an_open_transaction_
  equals_its_later_replay`, 1 échec sur 3 même seul : temporisation du test trop juste ; signalé à la coordination) ;
  `test_pg_budget` 38 réussis après la dernière modification ; ruff, mypy strict (239 fichiers), lint-imports propres.
- `lot1/jalon-1.5` rebasée : nouveau test d'intégration `tests/integration/test_collect_startup.py` (type de la base,
  marqueur de la racine Parquet et provenance de la source concordants, bases filles `SIMULATION` et `OPERATIONAL`) :
  réussi.

## Reporté (noté, non fait)

- Flux distinct d'échantillons de spread (le spread n'est aujourd'hui lu que dans les ticks) ; journal persistant des
  tentatives de reconnexion de session ; cache de marge.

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

Partie A fusionnée (PR n°14, `b9027c5`). Correctif HMAC de la coordination (`ed7f10b`) présent sur main, vérifié par
`git merge-base --is-ancestor`.

### Partie B, composants indépendants des contrats v2 (branche `lot1/jalon-1.4-b`, 2026-12-07, non commités)

Demandés par le propriétaire le 2026-12-07 (validation de la partie A) :

- `timestamps.py` remplace `server_clock.py`. Quatre heures distinctes : valeur brute conservée, UTC normalisée,
  réception, séance. La convention documentée (UTC, sans décalage, H-CLK-01) n'applique aucune conversion, pour éviter
  toute double conversion. Les bornes de requête passent en entiers, jamais en `datetime` naïf. Une mesure n'est faite
  que sur un tick vivant (`LiveTickProbe` : apparu entre deux relevés, fenêtre ≤ 5 s) : jamais sur une cotation
  ancienne ni marché fermé. Une contradiction bloque la normalisation (`ClockError`) sans changer de convention ; la
  décision revient au propriétaire. Sous la convention `SERVER_LOCAL`, un changement d'heure est retenu après deux
  mesures concordantes. Horaires de séance : fuseau du serveur à lire au gardien (H-CLK-03).
- `scheduler.py` : `PriorityCallScheduler`, priorités commande > réconciliation > collecte > fond (ADR 0003) :
  - un travail n'est lancé que si son budget est disponible maintenant, donc pas d'attente en tête de file ;
  - une commande imminente (moins de 2 s) n'est pas doublée ;
  - à la fermeture, les travaux jamais lancés sont annulés par `SchedulerClosedError`, ce qui garantit qu'ils ne sont
    pas transmis.
- `service.py` : `ConnectorService`, en préparation :
  - fil d'appel réservé (`bind_call_thread`, `WrongThreadError` hors de ce fil) ;
  - au démarrage, garde d'environnement : provenance du port contre type de base (`EnvironmentGuard`, branchée par la
    migration 0003 de la coordination) ;
  - lectures attestées ;
  - commandes refusées tant qu'une réconciliation est due (`ReconciliationRequiredError`, aucune transmission).
- Provenance (`adapter.py`) : `session_epoch` est renouvelé à chaque connexion vérifiée. `attest(epoch)` rend une
  `SessionProvenance` seulement si la lecture s'est faite dans une seule session et si le compte, relu à l'instant
  (numéro, serveur, mode DÉMO), est conforme. Compte changé dans le terminal, ou basculé en réel : `ProvenanceError` et
  session fermée. Paquet officiel et vérification à la connexion restent nécessaires, mais ne suffisent plus.
- Budgets (`rate_limit.py`, `session.py`) :
  - journal à écriture anticipée (`BudgetJournal`) : un appel non journalisé n'a pas lieu (`BudgetJournalError`,
    aucune transmission) ;
  - au redémarrage, seule la dette de la dernière minute est restaurée, jamais de crédit. Journal illisible : une
    minute sans requête. Heure future : comptée comme maintenant ;
  - les tentatives de connexion sont journalisées aussi : une boucle de redémarrages ne contourne ni l'attente ni la
    pause des dix minutes ;
  - une reconnexion garde le même limiteur ;
  - réconciliation exigée dès le démarrage du processus (plus seulement après une reconnexion).
  - Le stockage persistant du journal relève du futur Broker Compliance Engine.
- `reconcile.py` réécrit : plusieurs preuves par ordre candidat (ticket connu, commentaire exact, tronqué ou prolongé,
  symbole, type, volume, stop, sens des transactions, nouveauté du ticket, fenêtre) :
  - commentaire d'une autre commande : candidat exclu ;
  - commentaire effacé : `PROBABLE`, confirmation humaine ;
  - contradiction ou plusieurs candidats : `AMBIGUOUS` ;
  - résultats : `FILLED`, `PARTIALLY_FILLED`, `PENDING`, `NOT_EXECUTED`, `INCOMPLETE` (historique en retard : relire
    plus tard) et `NO_TRACE`, qui ne prouve jamais une non-transmission ;
  - jamais de renvoi automatique.
- Démo, préparés et **non lancés** :
  - `tests/demo/conftest.py`, fixture commune ;
  - `test_mt5_readonly.py`, avec attestation ;
  - `test_mt5_timestamps.py` : expérience sur ticks vivants, contrôles croisés `copy_ticks_range` et
    `copy_rates_range`, rapport JSON dans `var/experiments/`, à rejouer autour des changements d'heure de 2027.
  - Runbook et `xm-facts.md` mis à jour : H-MT5-05, H-CLK-01, H-CLK-02 revus ; H-CLK-03 ajouté.

Reste du jalon 1.4 : traductions vers les contrats v2 et `operational_origin` selon l'environnement (après la PR n°15
et le rebasage) ; première connexion en démo (accord du propriétaire) ; journal des budgets persistant (avec le Broker
Compliance Engine) ; branchement de la garde d'environnement sur la migration 0003.

### Partie B, suite (2026-12-07, après la fusion de la PR n°15)

Demandée par le propriétaire le 2026-12-07 (« Poursuite du jalon 1.4 — Partie B ») :

- `translate.py` : traductions vers `SymbolSpec`, `AccountSnapshot` et `PositionState`, `Tick`, `Bar`, `DealRecord`.
  - La provenance vient du port (`contract_origin`) : port officiel vérifié -> `operational_origin` ; port simulé ->
    `SIMULATED`, refusé en mode réel ; historique externe toujours refusé.
  - Les valeurs brutes sont conservées ; une valeur inconnue devient `UNKNOWN` ou `OTHER`.
  - L'auteur d'une transaction n'est attribué que sur preuve :
    - `GATEWAY` : commentaire rattaché à une commande signée ;
    - `GUARDIAN` : numéro magique configuré ;
    - `BROKER` : SL, TP, SO, etc. ;
    - `MANUAL` : client, mobile, web, dépôt ;
    - sinon `UNKNOWN`.
  - Tests : `test_mt5_translate.py`, en `SIMULATED` seulement.
- Reçu de provenance XM (`core/provenance.py`, fichier partagé) : `ReceiptAuthority`, `VerifiedSession`,
  `ProvenanceReceipt`, `payload_digest`.
  - Le reçu est lié à la session vérifiée (numéro, clé HMAC aléatoire en mémoire, oubliée à la fermeture), au compte,
    à l'opération, aux heures et à l'empreinte canonique des lignes effectivement obtenues.
  - Un reçu fabriqué, recopié ou altéré, ou une simple étiquette, ne passent pas `verify`.
  - Audit `mt5.session.verified`, sans login.
  - Défense en profondeur, pas une barrière.
  - Tests : `test_provenance_receipt.py`, ajouté à la liste fermée de la garde `XM_DEMO`, sous réserve de l'accord de
    la coordination.
- `service.py` :
  - au démarrage, refus selon `environment_refusal(port, EnvironmentKind)` : `EnvironmentRefusedError`, session
    fermée, aucun audit ;
  - les sessions XM sont ouvertes et fermées dans l'autorité des reçus ;
  - `read_rows` rend les lignes, l'attestation et le reçu.
- Ordonnanceur (`scheduler.py`) :
  - rangs : réduction du risque, réconciliation, augmentation du risque, collecte, fond ;
  - anti-famine : 5 s pour la réconciliation, 30 s pour la collecte, 120 s pour le fond ;
  - une commande déclare son effet sur le risque (`classify_request`) ;
  - `block_entries` bloque les seules augmentations du risque ; la réduction n'est jamais doublée.
- Réconciliation bloquante (`reconcile.OutstandingBook`) : une issue inconnue reste au registre.
  - Clôture automatique seulement sur un état sûr confirmé : `FILLED`, `PARTIALLY_FILLED`, `PENDING`, `NOT_EXECUTED`.
  - `INCOMPLETE` et `NO_TRACE` restent ouverts : relire, jamais conclure.
  - `PROBABLE` et `AMBIGUOUS` attendent une `OwnerResolution` auditée, dont le ticket figure parmi les candidats
    observés et qui nomme sa preuve.
  - Tant que le registre n'est pas vide, les entrées sont refusées et `acknowledge_reconciliation` aussi ; la
    réduction du risque reste permise ; aucun renvoi.
- Budgets (`rate_limit.py`) :
  - verrou entre fils ;
  - `SharedBudget` et `BudgetScope` : réservation atomique commune sous les plafonds système, VPS, terminal et compte ;
    ni un terminal de trop ni un processus en double ne contournent les limites ;
  - budget indisponible = aucun appel.
  - Version PostgreSQL : migration 0004, schéma proposé dans
    `docs/reports/2026-12-07-chantier-1-proposition-0004.md`, **non écrite**.
- Fermeture de session dans `stop()` : soumise au rang de la réconciliation (ce n'est pas une commande).


- 2026-12-07 (coordination, décisions du propriétaire relayées après la fusion des PR n°16, 17 et 18 ; 0002 appliquée
  à `traderia_dev` après une sauvegarde vérifiée et restaurée) :
  - **Mode dégradé XM, « Decide at 1.6 »** : pas de réserve locale de requêtes. Aux jalons 1.6 et 1.7, étude d'un mode
    dégradé strictement limité aux opérations dont la réduction du risque est démontrable. Toute augmentation du risque
    y reste interdite. La conception tiendra compte de l'état réel des positions, des signatures, des limites de
    requêtes, de l'audit, des ordres d'issue inconnue et du gardien MQL5. D'ici là, budget indisponible = aucun appel ;
  - suite pour ce chantier, sans nouvelle revue générale : finaliser le connecteur et préparer la collecte (1.5). Les
    obligations datées du reçu sont exigées au 1.5 : `verify` sur le chemin d'écriture, idempotence prouvée ;
  - migrations dans l'ordre :
    - la coordination écrit 0003 ;
    - 0004 s'écrit sur une branche partie de `main` après la fusion de 0003, selon le schéma revu ;
    - avancer plus tôt est possible en partant de la branche de 0003, en prévenant la coordination (nom de branche
      communiqué à la poussée de 0003) ;
  - préparation du 1.6, statuts signés : une chaîne de décisions invalide rend le dernier statut vérifié seulement
    informatif. Elle entraîne un état d'intégrité dégradée, une alerte et le blocage des nouvelles entrées de la
    stratégie jusqu'à résolution ; les sorties et la réduction du risque restent permises. La coordination livre
    `verify_status_journal` et `StatusJournalPort` dans le noyau avant le 1.6 ; le Risk Engine les consommera ;
  - créneau PostgreSQL : à demander avant chaque suite complète.
- 2026-12-07 (coordination, réponses sur le stockage) :
  - (a) correctif de `storage/market.py` accordé dans la PR du 1.5, revu par la coordination :
    - même clé et mêmes valeurs : sans effet (idempotence, rejeu d'un reçu) ;
    - même clé et valeurs différentes : jamais d'écrasement, la première version reste. La ligne en conflit n'est pas
      écrite, et le magasin rend un conflit typé (clé, empreintes ancienne et nouvelle, provenance) que la collecte
      consigne en anomalie ;
    - choix de ce chantier : les lignes valides du lot sont écrites et les conflits rendus dans le résultat. Refuser le
      lot entier créerait des trous artificiels ;
    - tests exigés : conflit détecté, rien d'écrasé, idempotence conservée, aucune perte des lignes valides ;
    - côté collecte, la première barrière reste : barres closes seulement, conflit détecté avant écriture ;
    - choix accepté par la coordination, avec deux précisions :
      - aucun conflit ne disparaît : le magasin journalise lui-même chaque conflit (structlog, niveau warning, clé
        et empreintes, jamais les valeurs), même si l'appelant ne lit pas le résultat ;
      - conflit à l'intérieur d'un lot : la première occurrence est écrite et les suivantes sont rendues en conflit,
        de façon déterministe (ordre d'entrée), avec un test ;
  - (b) `symbol_specs` et 16 autres tables sans colonne `data_origin` : les déclencheurs de 0003 liront
    `payload::jsonb ->> 'data_origin'` ; liste des tables couvertes à venir. D'ici là, la vérification du reçu avant
    écriture (AC1-20) est la mesure retenue.
- 2026-12-07 (coordination) : migration 0003 poussée, PR n°21, branche `coord/migration-0003` (`e850143`) ; fusion
  par le propriétaire.
  - Tables gardées (`roles.ENVIRONMENT_GUARDED`, 11) : trade_intents, execution_reports, deals, trades,
    ledger_entries, account_snapshots, symbol_specs (provenance lue dans le payload), cycle_closures, shadow_results,
    experiment_campaigns, experiment_results.
    - Une base OPERATIONAL n'y accepte que XM, une base SIMULATION que SIMULATED ; une provenance illisible est
      refusée.
    - Tables sans provenance : refus de démarrer par `traderia.storage.db.environment.check_startup(engine,
      port_origin)`, **à brancher au démarrage du connecteur et de la collecte au 1.5**.
  - Pour 0004 :
    - `down_revision = "0003"` ;
    - les bases jetables des tests sont de type SIMULATION ; les lignes XM s'éprouvent avec
      `pg_db.child(kind=EnvironmentKind.OPERATIONAL)` ;
    - `migrate.upgrade(environment_kind=...)` n'est nécessaire que pour franchir 0003.
  - Choix de ce chantier : écrire 0004 sur une branche partie de `main` après la fusion de la PR n°21 (pas de rebasage
    sur une branche en revue).
- 2026-12-07, validation de la partie B (PR n°18) :
  - validés : traductions v2, provenance XM, budgets partagés, ordonnanceur, réconciliation bloquante ;
  - conditions de la coordination pour la migration 0004 validées ;
  - réserve locale de requêtes en cas d'indisponibilité de PostgreSQL : décision **reportée aux jalons 1.6 et 1.7**.
    D'ici là, toute requête est refusée quand le budget partagé est indisponible. Un mode dégradé, réservé aux
    opérations dont la réduction du risque est démontrable, sera étudié plus tard ;
  - après intégration de la PR et des migrations nécessaires, préparer le jalon 1.5 selon la roadmap, avec une
    attention particulière à :
    - la collecte incrémentale des ticks et des barres ;
    - la vérification des reçus avant toute écriture XM ;
    - l'idempotence des écritures répétées ;
    - la détection des données manquantes ;
    - la reprise après déconnexion ;
    - la qualité et l'intégrité des historiques ;
    - la conservation des horodatages ;
    - la maîtrise des requêtes vers XM ;
  - les données doivent alimenter le laboratoire et le Market Intelligence Engine ;
  - le 1.4 n'est pas entièrement validé sans essai sur le véritable terminal ; autorisation explicite avant la première
    connexion au compte A, aucun ordre ; aucune fusion automatique, aucun trading réel.
- 2026-12-07, poursuite de la partie B :
  - horodatages, ordonnanceur, reconnexion, provenance, persistance des budgets et réconciliation validés ;
  - après la fusion de la PR n°15 : rebaser, traduire vers les contrats v2, brancher la provenance sur le type de base,
    coordonner le reçu ;
  - le reçu doit être lié à la session, au compte, à la lecture, à son horodatage et aux données obtenues ; un reçu
    fabriqué ou une simple étiquette ne prouvent rien ;
  - migration 0004 confirmée pour ce chantier, schéma soumis avant implémentation ; vérifier les limites après
    redémarrage, les accès concurrents, la persistance des tentatives et les budgets partagés entre terminaux ; les
    compteurs locaux ne contournent pas les limites globales ;
  - ordonnanceur : pas de privation indéfinie de la collecte ni de la réconciliation ; distinguer les commandes qui
    augmentent le risque de celles qui le réduisent ; une anomalie qui bloque les entrées ne désactive ni les
    protections ni la réduction sûre ;
  - réconciliation : une absence de trace ne prouve jamais une absence d'exécution ; aucun renvoi automatique ;
    `PROBABLE` et `AMBIGUOUS` restent bloquants jusqu'à résolution conforme ;
  - finalisation : créneau PostgreSQL, suite complète, contrats et schémas, commit, push, PR ;
  - la validation XM reste conditionnée à l'installation de MT5, au compte A et à son autorisation de connexion en
    lecture seule ; le jalon ne sera pas déclaré entièrement validé sans essai sur le véritable terminal ; aucun ordre
    à la première connexion ; aucune fusion automatique, aucune activation réelle.
- 2026-12-07 (coordination, pour le jalon 1.6, aucune action maintenant) : le Risk Engine lit les statuts de stratégie
  seulement par le lecteur vérifié du chantier 2 (`verified_status`), jamais `lab.strategy_status_changes` directement.
  `declared_status` n'est jamais cru. Un statut n'est jamais une qualification statistique : le risque offensif exige
  un `QualificationCertificate` valide (90 jours au plus). Un certificat expiré retire l'effet `OFFENSIVE_QUALIFIED`
  sans réécrire le journal (ADR 0036).
- 2026-12-07 : partie A du jalon 1.4 validée globalement ; fusion de la PR n°14 dans l'ordre de la coordination.
  Partie B : attendre les contrats v2 pour les traductions ; avancer l'ordonnanceur et le service ; séparation stricte
  opérationnel / simulé ; paquet officiel et compte validé nécessaires mais pas suffisants pour la provenance des
  données persistées (garanties à coordonner) ; horodatages UTC selon la documentation, sans double conversion, valeurs
  brutes conservées, expérience à préparer (changements d'heure), aucun décalage déduit d'une cotation ancienne ;
  redémarrages et reconnexions sans contournement des limites, budgets à coordonner avec le Broker Compliance Engine ;
  issue inconnue jamais renvoyée, commentaire non seul juge (tronqué, modifié, réponse perdue, exécution partielle,
  historique incomplet). Le propriétaire installe MT5 et configure le compte de démo A ; **première connexion en
  lecture seule seulement sur son autorisation explicite**, aucun ordre même en démo. Aucune fusion automatique, aucun
  accès au réel.
- 2026-12-07 (coordination) : contrats v2 dans la PR n°15, partie B des traductions après sa fusion ; garde
  `test_xm_label_guard.py` : `XM_DEMO` seulement dans une liste fermée de fichiers de test (les nouveaux tests
  construisent `SIMULATED`) ; un seul créneau PostgreSQL à la fois, sur demande.
- 2026-12-07 (coordination, réponse aux propositions de provenance) : conception `session_epoch` / `attest()`
  approuvée. (b) PR n°15 (`6e70c39`) : `traderia.core.provenance` exporte `EnvironmentKind` (OPERATIONAL /
  SIMULATION) et `environment_refusal(port_origin, kind)` (seuls compatibles : port XM et OPERATIONAL, port SIMULATED
  et SIMULATION) ; brancher `EnvironmentGuard` dessus après la fusion ; type lu en base avec la migration 0003, injecté
  explicitement dans les tests d'ici là. (a) Collecte et stockage exigeront un reçu pour toute ligne XM (rien pour
  SIMULATED) : ce chantier propose en partie B, dans `core/provenance.py` (fichier partagé, revue de la coordination
  avant la PR), `ProvenanceReceipt` : dataclass figée (pas un contrat, aucun schéma) ; champs `data_origin` (XM
  seulement), `account_ref`, `session_epoch`, `verified_at` (UTC, horloge injectée), `terminal_build`,
  `module_version` ; l'écriture vérifie provenance et compte du reçu contre la ligne, et que l'époque est toujours
  courante (session fermée = reçus invalides) ; un `AuditEvent` par session vérifiée, sans aucun identifiant de
  connexion ; documenté comme défense en profondeur, pas comme barrière (les barrières restent le port,
  `operational_origin`, les déclencheurs de 0003 et `EnvironmentKind` au démarrage) ; jeton privé au module facultatif ;
  aucune colonne d'époque persistée sans ADR. (c) **Migration 0004 réservée** à ce chantier (journal persistant des
  budgets de requêtes, après 0003) : schéma à soumettre à la coordination avant de l'écrire.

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

Envoyées le 2026-12-07 (partie B). **Réponse du même jour :**

- Reçu accepté comme défense en profondeur. Faits ensuite :
  - fichiers en LF ;
  - docstring : `verify` ne consomme pas le reçu, donc écriture idempotente, prouvée au 1.5 ;
  - obligation datée : la collecte appelle `verify` à partir du 1.5, dans le processus du connecteur ;
  - heure sans fuseau refusée dans `issue` ;
  - deux tests ajoutés.
- Garde `XM_DEMO` : ajout de `unit/test_provenance_receipt.py` accepté.
- 0004 : orientation acceptée, avec ces décisions :
  - bail avec jeton de fencing (`generation`) et test « A figé, B reprend, A refusé » ;
  - plafonds dans `tia.broker_budget_ceilings`, jamais fournis par l'appelant ;
  - rétention configurable, 14 jours par défaut, plancher de 24 h ;
  - purge par une fonction dédiée, aucun `DELETE` direct ;
  - aucune réserve de secours au 1.4 : question remise au propriétaire, sujet des jalons 1.6 et 1.7 ;
  - écriture seulement après 0003.
  Le tout est consigné dans `docs/reports/2026-12-07-chantier-1-proposition-0004.md`.
- Créneau PostgreSQL accordé ; prévenir la coordination à la fin de la suite.

Contenu de l'envoi :

- Relecture du reçu de provenance dans `core/provenance.py` (ajout seul, aucun contrat figé touché).
- Ajout de `unit/test_provenance_receipt.py` à la liste fermée de `test_xm_label_guard.py`.
- Schéma de la migration 0004. Questions posées :
  - réserve locale de secours pour les seules réductions du risque si la base est indisponible (règle de contrôle :
    accord nécessaire) ;
  - durée de rétention ;
  - bail en table ou verrou consultatif.
- Demande du créneau PostgreSQL.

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

Aucune propre au chantier.

- Trouvée et corrigée le 2026-12-15 (`lot1/mode-observation`) : la garde des tests de démo
  (`tests/demo/conftest.py::listening_mcp_ports`, 0,5 s) prenait un délai dépassé pour un port MCP fermé ; elle passe
  par `traderia.mt5.host.port_listening` (3 s), un refus seul vaut « fermé », tout autre résultat fait échouer la garde.
- Résolue : le test HMAC instable (ci-dessous) a été corrigé par la coordination (`ed7f10b`, PR n°12, sur main).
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

- Jalon 1.4, partie B (2026-12-07), sur le créneau PostgreSQL accordé par la coordination :
  - `uv run pytest -m "not demo" --cov --cov-report=json` : **1149 réussis, 1 ignoré**, couverture 94,64 % ;
  - couverture par module : `core/provenance.py` 100 %, `mt5/translate.py` 100 %, `rate_limit` 99,5 %, `reconcile`
    97,9 %, `scheduler` 97,4 %, `service` 97,2 % ;
  - branches de `control/` : 100 % (58) ;
  - `ruff check`, `ruff format`, `mypy` strict (168 fichiers) et `lint-imports` (9 contrats tenus) : propres ;
  - schémas inchangés.
  Aucun essai sur un véritable terminal : MT5 n'est pas installé et aucune connexion n'est autorisée.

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

- Jalon 1.4, partie B, composants indépendants (2026-12-07, branche `lot1/jalon-1.4-b`, sans PostgreSQL) :
  `uv run pytest -m "not demo and not integration" --cov` : **923 réussis, 1 ignoré, 102 désélectionnés**,
  couverture 88 % (hors tests d'intégration) ; `mt5/` 97 % (accounts, discovery, errors 100 %, rate_limit 99 %,
  reconcile 97 %, timestamps 97 %, scheduler 96 %, service 96 %, session 98 %, adapter 95 %) ; `ruff check`,
  `ruff format --check` (269 fichiers), `mypy` strict (163 fichiers), `lint-imports` (9 contrats tenus) propres ;
  schémas inchangés. Suite complète avec PostgreSQL non lancée (créneau à demander à la coordination). Tests en démo
  non lancés (aucune connexion).
