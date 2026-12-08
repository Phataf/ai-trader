# Plan du jalon 1.6 (chantier 1) — Risk Engine, Compliance Engine, cycles v1, commandes signées

Date : 2026-12-08. Branche `lot1/jalon-1.6`, partie de `main` `4e10a44`. **Plan soumis à la coordination avant
toute écriture de code.**

## Cadre

- Décision du propriétaire du 2026-12-08, relayée par la coordination : « Autorise le développement hors ligne avec
  FakeBroker sans attendre le test A, après stabilisation des PR ; le passage opérationnel reste interdit. »
- Accord de la coordination du 2026-12-08 :
  - paquets `src/traderia/control/` et `src/traderia/cycles/`, plus les tests ;
  - `core/` seulement pour des ajouts approuvés ; ADR pour tout changement d'un contrat figé ;
  - premier élément : déplacer `verify_status_journal` vers `traderia.core.status_journal` (ADR 0036, point 9), en
    petit commit séparé, sans registre concurrent ;
  - dans le périmètre :
    - mandats (version et empreinte) ;
    - budget global de perte ;
    - limites mesurées du courtier, en hypothèses nommées tant qu'elles ne sont pas mesurées en démo.
- Prompt : `prompts/LOT-1.md` § 1.6 ; référence : `docs/REFERENCE.md` § 8 et § 9 ; critères AC1-16, AC1-31 à
  AC1-34 (`docs/ACCEPTANCE.md`).
- Invariants du jalon :
  - refus par défaut : une donnée absente, périmée ou ambiguë donne un refus motivé (`CheckResult`), jamais une
    valeur supposée ;
  - aucun chemin d'exécution courtier : le contrôle n'importe pas `traderia.mt5` (contrat `import-linter` existant),
    il ne reçoit que des instantanés de données ;
  - tests contre le FakeBroker et des instantanés seulement ;
  - aucun contrat figé modifié.

## Incrément 0 — vérification des statuts dans le noyau (commit séparé)

- Nouveau `src/traderia/core/status_journal.py`. Les éléments suivants y sont déplacés **à l'identique** depuis
  `lab/registry/status.py` :
  - `OWNER_KEY_PREFIX`, `JournalRow`, `StatusAnomaly`, `VerifiedStatus` et `owner_keys` ;
  - la vérification d'une ligne `OWNER` ;
  - `verify_status_journal`.
- `lab/registry/status.py` les réexporte. Il garde `open_owner_decision` et `OwnerDecisionRefusedError`, qui
  dépendent des erreurs du registre. Les appels du laboratoire et `tests/unit/test_lab_status.py` ne changent pas.
- Ajouts au noyau, à approuver :
  - `VerifiedStatus.degraded` (vrai dès qu'une anomalie existe, ADR 0036 point 9), propriété sans changement de
    forme ;
  - `StatusJournalPort` dans `core/ports.py` : `verified_status(strategy_id, version, public_keys) -> VerifiedStatus`.
    `PgLabRegistry.verified_status` le satisfait déjà par typage structurel.
- Tests :
  - mêmes cas que le laboratoire, importés depuis le noyau ;
  - une chaîne dont une ligne échoue donne `degraded`.

## Incrément 1 — Risk Engine (`control/risk/`, tests d'abord)

- `sizing.py`, fonctions pures en `Decimal` :
  - capital de dimensionnement = min(équité du registre virtuel, `capital_reference × cap_multiple`) (ADR 0021) ;
  - fraction de risque = min(souhait, `limits.risk_per_trade`), jamais plus ;
  - volume = risque ÷ (distance au stop en ticks × valeur du tick), arrondi vers le bas au pas ; refus sous le
    minimum ;
  - marge totale au plus `max_margin_fraction` du capital de trading.
  - Tests de propriétés `hypothesis` (déjà épinglé), 10 000 cas : AC1-16 et AC1-33.
- `rules.py` : une fonction par règle, un `rule_id` stable par règle, un `CheckResult` motivé par refus :
  - mandat en vigueur (registre anti-rejeu existant), mode, compte cité par le mandat ;
  - arrêt d'urgence ;
  - éligibilité du symbole ;
  - stop présent et cohérent ;
  - fraîcheur du prix ;
  - spread au plus `max_spread_multiple` × la référence ;
  - risque ouvert, positions au plus, trades par jour, pause après pertes consécutives ;
  - plancher de capital, budget de perte (total et par cycle) ;
  - détention (horizon autorisé, week-end) ;
  - fenêtres d'annonces ;
  - intégrité (`IntegrityReport.allows_new_risk`, fraîcheur comprise) ;
  - statut vérifié : intégrité dégradée = entrées bloquées ; `declared_status` jamais cru ; risque offensif
    seulement avec un `QualificationCertificate` valide de la clé de la porte ;
  - réel : `ensure_real_trading_unlocked` (verrouillé).
- `engine.py` : `RiskEngine.evaluate(intent, context) -> RiskDecision`.
  - `RiskContext` est un instantané immuable assemblé par l'appelant : mandat vérifié, registre, compte, `SymbolSpec`,
    prix, arrêt d'urgence, intégrité, statut, calendrier, horloge injectée.
  - Une pièce absente ou périmée donne un refus `*-unavailable`. Une exception dans une règle donne un refus
    journalisé, jamais avalé.
- Gestion (`ManagementIntent`) : réductions, fermetures et rapprochements de stop permis même en pause, en intégrité
  dégradée ou en `PAUSE_ENTRIES`. Un élargissement de stop est toujours refusé.
- Mandats :
  - version et empreinte : `RiskDecision` porte déjà `mandate_id` et `mandate_version` ;
  - l'empreinte (SHA-256 de l'enveloppe) est journalisée avec la décision, sans changer le contrat. Si la
    coordination veut l'empreinte **dans** `RiskDecision`, je propose une ADR (montée de version du contrat).
- Budget global de perte : `control/global_budget.py` existant, appelé pour le réel seulement, qui reste verrouillé.

## Incrément 2 — Compliance Engine (`control/compliance/`)

- Débits : politique de `config/compliance.yaml` ; budget partagé `0007` lu par un port, sinon refus.
- Doublons : même intention dans une fenêtre, refusée.
- Positions opposées entre comptes : avertissement en démo, refus en réel.
- Pratiques interdites :
  - ajout à une position perdante (moyenne à la baisse, martingale, grille) ;
  - élargissement de stop ;
  - détention minimale (`min_holding_seconds`).
- Contraintes de l'instrument (`SymbolSpec`) :
  - pas et minimum de volume ;
  - niveau de stop et de gel ;
  - mode de remplissage disponible ;
  - mode de négociation.
- Limites du courtier non mesurées : hypothèses nommées (`H-XM-LIM-*`) consignées dans `docs/runbook/xm-facts.md`,
  liées à un test en démo. Une valeur inconnue donne un refus, jamais une valeur supposée.

## Incrément 3 — commandes signées et frontières A, B, C

- `control/commands.py` assemble l'`OrderCommand` à partir des deux décisions approuvées :
  - identifiant d'idempotence ;
  - commentaire `order_comment(command_id)` ;
  - échéance de 5 minutes au plus (contrat) ;
  - signature HMAC par `core.signing.hmac_sign` et le trousseau `control/keys.py`. Les tests utilisent des clés de
    test ; aucune entrée du coffre-fort n'est créée.
- Anti-rejeu : écriture par `storage/db/records.py` existant (tables `risk_decisions`, `compliance_decisions`,
  `order_commands` de la `0001`, en ajout seul) ; aucun registre concurrent.
- Frontières :
  - une intention dont le compte n'est pas cité par le mandat en vigueur est refusée ;
  - un registre virtuel par compte ;
  - B et C sans mandat : toute intention refusée.

## Incrément 4 — gestionnaire de cycles v1 (`traderia.cycles`)

- Ouverture et clôture selon `FinancialCycle` ; fin anticipée sur objectif ou limite de perte ; politique de
  capital ; `TargetEvent` avec l'action du mandat et toutes les options ; rapports selon `ReportingSchedule`.
- Une fin de cycle n'émet aucun ordre et aucun mouvement de fonds. Les positions continuent sous les règles de
  détention. Les fenêtres d'évaluation restent celles de `config/control/evaluation_windows.yaml` (ADR 0020).
- Tests AC1-31, AC1-32 et AC1-34 ; propriétés : aucune échéance n'augmente le risque, la fréquence ou l'exposition.

## Questions à la coordination (et au propriétaire si elles touchent une règle de contrôle)

1. Approuver les ajouts au noyau de l'incrément 0 : `core/status_journal.py` (déplacé), `StatusJournalPort` et
   `VerifiedStatus.degraded`.
2. Persistance : les décisions et commandes s'écrivent-elles dès le 1.6 par `records.py`, sur base fille dans les
   tests d'intégration (créneau à demander) ? Ou les moteurs restent-ils purs au 1.6, avec la persistance au 1.7 ?
3. Fenêtres d'annonces : aucun calendrier n'existe encore (sources du lot 3). Refuser par défaut les entrées sans
   calendrier bloquerait toute entrée jusqu'au lot 3. Quelle règle le propriétaire retient-il : refus par défaut, ou
   règle explicite du mandat ?
4. Référence du spread pour `max_spread_multiple` : aucune mesure XM encore. Je propose une hypothèse nommée et un
   refus tant qu'elle n'est pas mesurée. D'accord ?
5. Seuil de fraîcheur de l'`IntegrityReport` et du prix : valeurs à fixer par le propriétaire (règle de contrôle),
   proposées comme réglages bornés.
6. Empreinte du mandat dans `RiskDecision` : journalisée seulement (sans ADR), ou ADR pour l'ajouter au contrat ?

## Hors périmètre

Aucune connexion à un compte, aucun ordre, aucune passerelle d'exécution (1.7), aucun gardien (1.8), aucun service.
