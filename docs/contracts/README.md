# Contrats d'interface entre composants

Le code fait foi : `src/traderia/core/contracts/` (modèles Pydantic immuables) et `schemas/` (schémas JSON exportés,
vérifiés par `tests/contract`). Ce document décrit qui produit, qui consomme, par quel transport, et les invariants
que le code impose ou que les composants doivent vérifier.

## Règles communes

- Modèles immuables ; tout champ inconnu est refusé ; horodatages UTC à fuseau explicite ; `Decimal` pour prix,
  volumes et montants ; identifiants UUIDv7.
- Maturité : `orders`, `journal`, `account`, `ledger`, `market`, `control`, `cycles`, `documents`, `compliance`,
  `guardian`, `events` sont **figés depuis le 2026-12-06 (version 0.3.0 du projet)** ; `lab` est figé depuis le
  jalon 2.1 (2026-12-07, ADR 0035) ; `StrategyStatusDecision` est figé à la fusion de l'ADR 0036 ; `models` et
  `CostEntry` sont figés au jalon 3.1 (ADR 0037). `FROZEN_V1` compte 75 modèles. `sources`, `intelligence`,
  `decisions` et le reste de `portfolio` sont des **brouillons v0** (`DRAFT_V0`, 16 modèles), **non figés** : ils
  peuvent encore changer sans ADR de rupture ; `sources` est figé au jalon 3.2, `intelligence` et `decisions` avant
  le jalon 3.6, `portfolio` avec les rapports consolidés (ADR 0030). Trois notions distinctes : la **version du
  format** d'un contrat (`CONTRACT_VERSION`, 1 pour tous sauf les huit contrats en version 2 ci-dessous, signée avec
  les documents) ; son **état de validation** (figé dans `FROZEN_V1`, brouillon dans `DRAFT_V0`) ; la **version du
  projet**. Seul `FROZEN_V1` est gelé. Corrections C1 à C8 intégrées avant le gel : ADR 0022.
- Signatures : forme canonique, en-tête signé (type, version, clé), enveloppe Ed25519 vérifiée avant lecture, rotation
  par `key_id` : ADR 0023 (`traderia.core.signing`).
- Mode réel : refusé par tous les contrats d'ordre tant que `REAL_TRADING_AVAILABLE` est faux (ADR 0026).
- Modifier un contrat figé : ADR, nouvelle version (nouveau modèle ou champ optionnel rétrocompatible), export des
  schémas (`python scripts/export_schemas.py`), tests mis à jour. Jamais de suppression silencieuse de champ.
- Toute donnée de marché, tout trade et tout résultat portent `data_origin` (ADR 0010). La provenance vient du port
  (`MarketDataPort.data_origin`), jamais d'un paramètre ; une donnée simulée porte `SIMULATED`, jamais `XM_DEMO`
  (ADR 0034, test de garde `tests/unit/test_xm_label_guard.py`).

## Versions et compatibilité (ADR 0034, 0036, 0046 et 0049)

Sept contrats sont en version 2 et `SignedEnvelope` en version 4. Leur forme ne change pas (mêmes champs, mêmes types, même sérialisation canonique ;
schémas JSON identiques pour les sept contrats de l'ADR 0034) :

| Contrat | v1 | v2 |
| --- | --- | --- |
| `TradeIntent`, `ExecutionReport`, `AccountSnapshot`, `DealRecord`, `TradeRecord` | Démo : `XM_DEMO` ; réel : `XM_REAL` | Démo : `XM_DEMO` ou `SIMULATED` ; réel : `XM_REAL` ; `EXTERNAL_HISTORICAL` jamais (`execution_origin_allowed`) |
| `LedgerEntry` | `XM_DEMO`, `XM_REAL` | `XM_DEMO`, `XM_REAL`, `SIMULATED` ; remise à niveau virtuelle jamais en `XM_REAL` |
| `SymbolSpec` | `XM_DEMO`, `XM_REAL` | `XM_DEMO`, `XM_REAL`, `SIMULATED` |
| `SignedEnvelope` | Cinq types de documents | v2 (ADR 0036) : six, `StrategyStatusDecision` en plus ; v3 (ADR 0046) : sept, `CalendarVerification` en plus ; v4 (ADR 0049) : huit, `RecettePhasePlan` en plus ; `envelope_version` reste 1, format signé inchangé, aucun document déjà signé n'est à resigner |

Inchangés : `QualificationCertificate` (preuves XM seulement), `ExperimentCampaign` (`XM_DEMO`), tous les documents
signés existants (version 1).

| Document | Lu par le code v2 | Équivalent v1 |
| --- | --- | --- |
| v1, toute provenance admise en v1 | Valide, contenu identique | Lui-même |
| v2, provenance XM | Valide | Identique, à l'en-tête de version près |
| v2, `SIMULATED` | Valide en mode `DEMO` seulement | Aucun : n'existe jamais dans une base `OPERATIONAL` (migration `0003`) |
| Enveloppe signée v1 (tout type) | Valide et vérifiable telle quelle | Elle-même |

Documents signés : jamais réécrits, re-signés ni convertis. L'acceptation opérationnelle exige la version courante
(`open_envelope`, ADR 0023) ; un document archivé se vérifie contre la version de sa signature, sur la liste fermée
`KNOWN_SIGNED_VERSIONS`, en lecture seule (`signing.verify_archived_envelope`, qui rend les octets exacts de la charge
signée, sans la réinterpréter). Une montée de version d'un document signé ajoute sa version à la liste sans jamais en
retirer.

## Chaîne d'ordre

| Contrat | Producteur | Consommateur | Transport | Invariants principaux |
| --- | --- | --- | --- | --- |
| `TradeIntent` | Stratégies, AI Trader | Risk Engine | Table `trade_intents` | Stop obligatoire et du bon côté ; pas de prix pour un ordre au marché ; échéance ; provenance du mode (v2 : `SIMULATED` admis en démo) ; recette interdite en réel |
| `ManagementIntent` | Stratégies, AI Trader | Risk Engine | Table `management_intents` | Paramètres cohérents avec l'action ; position ou ordre en attente visé ; le Risk Engine refuse tout stop éloigné et tout ajout |
| `ManagementCommand` | Service de contrôle (intention approuvée, arrêt d'urgence, Risk Engine, position sans stop, durée de détention, échéance d'un ordre en attente) | Passerelle d'exécution | Table `management_commands` | Signature HMAC avec `key_id` ; stop strictement resserré par rapport au stop courant (revérifié par la passerelle sur l'état MT5 avant envoi) ; clôture partielle inférieure au volume ; arrêt d'urgence et position sans stop : fermeture ou annulation seulement ; identifiants de décision exigés pour une intention |
| `RiskDecision` | Risk Engine | Compliance Engine, audit | Table `risk_decisions` | Refus = au moins une règle non respectée et aucun volume ; approbation = volume, risque, fraction, marge |
| `ComplianceDecision` | Compliance Engine | Service de contrôle | Table `compliance_decisions` | Report = `not_before` ; refus = règle citée |
| `OrderCommand` | Service de contrôle | Passerelle d'exécution | Table `order_commands` | Signature HMAC avec `key_id` ; commentaire `tia:<12>` égal à `order_comment(command_id)` (aussi pour `ManagementCommand`) ; échéance de la commande (5 min au plus) ; échéance d'un ordre en attente (`pending_expires_at`, 31 jours au plus, expiration serveur si le symbole l'accepte, sinon annulation par `ManagementCommand`) ; compte, serveur et mode attendus |
| `ExecutionReport` | Passerelle | Contrôle, cycles, audit, interface | Table `execution_reports` | Exécution = prix et volume ; provenance du mode (v2) |
| `KillSwitchCommand` | Propriétaire, gardien, Risk Engine, chien de garde, Telegram | Contrôle, passerelle | Table `kill_switch_commands` + fichier de verrou | Jamais de réarmement par cette voie |

### Machine à états d'une commande

```
PENDING --(vérifications passerelle)--> SENDING --(order_send)--> SENT | FILLED | PARTIALLY_FILLED | REJECTED
PENDING --(échéance, arrêt d'urgence, signature invalide)--> EXPIRED | CANCELLED | REJECTED
SENDING --(coupure, délai, redémarrage)--> UNKNOWN --(réconciliation)--> FILLED | SENT | FAILED | PARTIALLY_FILLED
```

`SENDING` est validé en base avant l'appel au terminal. `UNKNOWN` n'est jamais renvoyé automatiquement. Un
`command_id` ne produit jamais plus d'un ordre au courtier.

`PARTIALLY_FILLED` est définitif : exécution partielle, reliquat clos chez le courtier. Depuis `UNKNOWN`, il ne
s'atteint que par la réconciliation, sur un résultat définitif. Un reliquat encore ouvert laisse la commande `UNKNOWN`
et son entrée au registre des issues inconnues, qui bloque les entrées jusqu'à sa clôture ; rien n'est renvoyé
(ADR 0045).

### Journal des transactions (C2)

| Contrat | Producteur | Consommateur | Transport | Invariants |
| --- | --- | --- | --- | --- |
| `DealRecord` | Passerelle (historique MT5) | Registre, cycles, audit, laboratoire | Table `deals` (ajout seul) | Code MT5 brut conservé ; origine (`GATEWAY` avec `command_id`, `GUARDIAN`, `MANUAL`, `BROKER`) ; transaction hors trade sans symbole ni volume ; provenance du mode (v2) |
| `TradeRecord` | Passerelle (agrégation par position) | Cycles, rapports, laboratoire | Table `trades` (révisions) | Net = brut + commission + swap + frais ; trade clos = date, prix de sortie, multiple de R et origines de clôture ; stop initial du côté du risque ; transactions uniques |

## Compte et registre

| Contrat | Producteur | Consommateur | Transport | Invariants |
| --- | --- | --- | --- | --- |
| `AccountSnapshot` | Passerelle | Risk Engine, cycles, interface | Table `account_snapshots` | Modes bruts MT5 conservés ; CONTEST, mode inconnu, écart de mode, réel verrouillé, mode de marge non admis (couverture seule, H-ACC-01), trading ou trading algorithmique désactivé, terminal déconnecté : blocage (`blocking_reasons`) |
| `PositionState` | Passerelle | Risk Engine, gestion | Inclus dans le précédent | Position sans stop = incident critique |
| `LedgerEntry` | Risk Engine, passerelle (transactions), propriétaire (flux déclarés) | Cycles, rapports, audit | Table `ledger_entries` (ajout seul, chaînée par `chain_hash`) | Première écriture = capital d'ouverture ; performance liée à un ticket ; remise à niveau virtuelle en démo seulement ; fait passé (`effective_at <= recorded_at`) ; correction par écriture citant l'écriture corrigée et sa famille (`corrected_kind`) (ADR 0025) |
| `CycleClosure`, `PositionValuation` | Gestionnaire de cycles | Rapports, interface, audit | Table `cycle_closures` | Latent valorisé à la borne et reporté une seule fois ; résultat = réalisé + latent de fin − latent reporté ; aucun ordre, aucun mouvement de fonds, budget global jamais remis à zéro |
| `MandateLedgerState` | Risk Engine | Cycles, interface | Table `ledger_states` | Solde, équité, réalisé, latent, flux, réserve, capital de dimensionnement distincts ; budget consommé `max(0, −(P + min(0, U)))` ; verrou des entrées au budget total atteint ; capital virtuel indépendant du solde de démo ; réserve hors dimensionnement |
| `ShadowMandateResult` | Cycles | Rapports, interface | Table `shadow_results` | Période nommée (cycle ou reporting) ; approximation déclarée |

## Données de marché

| Contrat | Producteur | Consommateur | Transport | Invariants |
| --- | --- | --- | --- | --- |
| `SymbolSpec` | Connecteur (découverte quotidienne), sessions exportées par le gardien | Risk Engine, univers, laboratoire | Table `symbol_specs` + Parquet | Provenance XM, ou `SIMULATED` pour un faux courtier (v2), jamais un historique externe ; valeur brute MT5 et valeur décodée concordantes (exécution, remplissage, expiration, calcul, triple swap) ; sessions de cotation et de négociation (H-SYM-01) ; rien codé en dur ; changements journalisés |
| `Tick`, `Bar`, `SpreadSample` | Connecteur (collecte) | Stratégies, agent, laboratoire | Parquet `{origine}/{compte}/{nature}/{symbole}/{AAAA}/{MM}/{JJ}` | ask >= bid ; barres cohérentes ; heure serveur brute conservée |
| `ServerClockSample` | Connecteur | Tous | Table `server_clock` | Décalage surveillé aux changements d'heure |
| `CalendarEvent` | Gardien (export) puis connecteur | Risk Engine (fenêtres d'annonces), agent, laboratoire | Fichier puis table `calendar_events` | Source `MQL5_CALENDAR` |
| `ScheduledReleaseList` (avec `ScheduledRelease`) | Propriétaire (saisie à la main depuis les calendriers des producteurs) | Producteur `traderia.collect.calendar`, puis lecture par `control.risk` (ADR 0046) | Fichier `config/calendar/eurusd-official.yaml`, non livré | `EXTERNAL_HISTORICAL`, `untrusted` ; `source_kind` par source (`OFFICIAL_SCHEDULE`, `PUBLISHER_SCHEDULE` pour un indice privé) ; validité de 93 jours au plus ; couverture déclarée pour chaque catégorie de la liste fermée ; fenêtres `EXACT`, `RANGE`, `DAY` dans le fuseau IANA de l'éditeur ; liste vide mais couverte valable |
| `CalendarVerification` | Propriétaire (`SignedEnvelope`, clé `owner-*`) | Producteur du calendrier officiel | Enveloppe signée, une par jour de trading | Engage les versions et empreintes SHA-256 de la liste et de la table d'importance et les risques résiduels déclarés ; déclaration fixe ; `verified_at` jamais dans l'avenir, 24 h au plus ; la plus récente gouverne (ADR 0046) |
| Marge par lot | Connecteur (`order_calc_margin`, toutes les 60 s) | Risk Engine | Table `margin_cache` | Prix et instant de calcul joints ; marge de sécurité de 10 % appliquée par le Risk Engine |

## Contrôle

| Contrat | Producteur | Consommateur | Transport | Invariants |
| --- | --- | --- | --- | --- |
| `Mandate` | Propriétaire (`SignedEnvelope` Ed25519 hors du VPS) | Risk Engine, Compliance Engine, cycles | Fichier signé, copie en table `mandates` | Version et version remplacée chaînées ; échéance obligatoire (366 jours au plus) ; un seul compte en réel ; règles du gardien incluses ; changement autre qu'un resserrement : effet 24 h après réception (ADR 0023) ; réel offensif sans certificat refusé quelle que soit la signature ; réel sans budget total de perte refusé ; aucune remise à niveau automatique en réel ; plafond absolu de 50 % |
| `GlobalLossBudget` | Propriétaire (`SignedEnvelope` Ed25519, clé `owner-*`) | Risk Engine | Fichier signé, copie en table `global_loss_budgets` | Ne nomme aucun mandat : couvre tous les mandats réels, présents et futurs ; versions chaînées ; baisse immédiate, toute autre modification après 24 h ; `real_loss_budget_refusals` : budget global exigé en réel, budget de chaque mandat et somme des budgets des mandats réels au plus égaux au plafond, un mandat réel par compte (ADR 0030) |
| `GlobalLossBudgetState`, `MandateLossConsumption` | Risk Engine | Contrôle, rapports, interface | Table `global_loss_budget_states` | Consommation = somme des consommations de chaque mandat réel, mandats clos compris, sans compensation par les gains ; un mandat compté une fois ; plafond atteint : verrou `exhausted_at` sur tous les comptes réels |
| `SignedEnvelope` | CLI du propriétaire | Tout service qui charge un document signé | Fichier | Type, version de contrat, clé et instant signés ; rôle de la clé imposé par type (`owner-*`, `gate-*`) ; charge déjà canonique ; signature vérifiée avant lecture ; charge identique au document validé ; version 2 : type `StrategyStatusDecision` admis ; version 3 : `CalendarVerification` ; version 4 : `RecettePhasePlan` |
| `RecettePhasePlan` (avec `RecetteCap`, `RecetteRank`) | Propriétaire (`SignedEnvelope`, clé `owner-*`) | Registre des documents et passerelle (branchement à venir), règles `control.phase_plan` | Enveloppe signée, une par version de phase | Démo ou simulation seulement ; rattaché à la version du mandat en vigueur ; plafonds par portée, demandes et tentatives toujours plafonnées pour la campagne ; horizon de phase ; rangs au marché, en distances et en risque estimé au stop, jamais en prix, consommés une fois ; sortie prévue refusée tant qu'aucune pièce ne l'exécute ; budgets au plus égaux au budget total du mandat ; une version ne fait que resserrer, une phase suivante ne relève rien de la campagne ; campagne close à sa date calculée, une campagne restée sans demande n'empêche pas la suivante ; les sorties ne sont jamais refusées (ADR 0049 et ses amendements 1 et 2) |
| `StrategyStatusDecision` | Propriétaire (`SignedEnvelope`, clé `owner-*`) | Registre des statuts du laboratoire (jalon 2.2) | Enveloppe signée, consommée une fois | Décision (`from_status` → `to_status`), stratégie, version exacte et empreinte de sa spécification au registre du laboratoire ; fenêtre de 7 jours au plus ; anti-rejeu : `decision_id` unique et `previous_change_id` égal à la tête du journal ; règles de transition du journal ; portée démo seulement, jamais une autorisation de trading réel ; `status_change_refusals` vérifie le `StrategyStatusChange` enregistré (ADR 0036) |
| `RearmDocument` | Propriétaire | Contrôle | Enveloppe signée | Vise un arrêt d'urgence précis ; validité de 24 h au plus |
| `RealUnlockDocument` | Propriétaire | Contrôle | Enveloppe signée | Contrat et refus seulement : inutilisable tant que `REAL_TRADING_AVAILABLE` est faux ; aucun exemplaire dans le dépôt (ADR 0026) |
| `RateLimitPolicy`, `TokenBucket`, `ReconnectPolicy` | Propriétaire (`config/compliance.yaml`, revue de code) | Compliance Engine, connecteurs | Fichier | Niveaux système, VPS, terminal, compte, symbole ; partage statique vérifié au chargement ; seaux vides au redémarrage (ADR 0024) |
| `FinancialCycle`, `ProfitTargets`, `SizingRules`, `HoldingRules`, `ReportingSchedule`, `LossBudget` | Inclus dans `Mandate` | Gestionnaire de cycles, Risk Engine, rapports | Avec le mandat | Six notions indépendantes (ADR 0020) ; aucune fin de cycle ne ferme de position ; retrait jamais automatique ; tailles plafonnées (ADR 0021) |
| `EvaluationWindows` | Propriétaire (`config/control/evaluation_windows.yaml`, revue de code) | Portes, laboratoire, rapports | Fichier, copie en table `evaluation_windows` | En jours de trading, trades ou heures, jamais en cycles ; planchers imposés |
| `TargetEvent` | Gestionnaire de cycles (lot 1), enrichi par l'agent (lot 3) | Notifications, interface, audit | Table `target_events` | Action appliquée jamais un retrait ; options présentées au propriétaire |
| `QualificationCertificate` | Évaluateur de la porte (lot 5), enveloppe signée par la clé de la porte | Risk Engine | Table `certificates` | Lié à l'artefact exact (empreintes du code et de la configuration, version, instruments, horizons, risque, base et multiple de dimensionnement, modèle de coûts) ; `covers()` exige aussi les règles de dimensionnement du mandat ; provenance XM seule ; au moins 150 trades ; p de Holm au plus alpha ; alpha au plus 5 % ; contrôle aléatoire battu et borne basse de l'avantage positive pour `PASSED` ; validité de 90 jours au plus ; le statut déclaré dans `StrategyRef` n'est jamais cru |
| `KillSwitchState` | Contrôle | Tous | Table `kill_switch_states`, copie du journal local | Réarmement par document signé du propriétaire |

## Gardien MQL5

Fichiers JSON compacts, UTF-8, écrits de façon atomique (fichier temporaire puis renommage), dans le dossier commun
des terminaux (`FILE_COMMON`).

| Fichier | Écrit par | Lu par | Fréquence | Contrat |
| --- | --- | --- | --- | --- |
| `traderia_<login>_heartbeat.json` | Connecteur | Gardien | 5 s | `Heartbeat` (protocole 2) |
| `traderia_<login>_lock.json` | Connecteur ou gardien | Gardien, connecteur | À l'arrêt d'urgence | `LockFile` (protocole 1) |
| `traderia_<login>_guardian.json` | Gardien | Connecteur | 1 s | `GuardianStatus` (protocole 2) |
| `traderia_<login>_config.json` | Connecteur | Gardien | Au chargement d'un mandat | `GuardianConfig` (protocole 2 : règles du mandat signé, empreinte de l'enveloppe) |
| `traderia_calendar_<AAAAMMJJ>.json` | Gardien | Connecteur | Quotidien et sur changement | liste de `CalendarEvent` |

Battement de cœur plus vieux que `heartbeat_stale_seconds` (60 s par défaut) : le gardien signale `HEARTBEAT_STALE` ;
le comportement (signalement seul ou fermeture) est fixé par le mandat (`GuardianRules`). Une fermeture suit le silence
compté pendant que le gardien tourne, pas l'âge écrit (`mql5/README.md`, « Programme silencieux »). Verrou
`CLOSE_ALL_AND_LOCK` : le gardien ferme toutes les positions et toute nouvelle position tant que le verrou existe.

Le gardien publie l'empreinte de la configuration appliquée (`GuardianStatus.config_sha256`) ; le connecteur la
compare au mandat en vigueur et bloque toute nouvelle prise de risque en cas d'écart (ADR 0027).

**Protocole 2 (ADR 0051).** `GuardianStatus` publie en plus `can_close` (vrai seulement si les cinq drapeaux de
`trade_flags` le sont : terminal connecté, trading autorisé au terminal, par le programme, sur le compte, pour les
experts) et `guardian_magic` (le numéro avec lequel il ferme). `Heartbeat.lock_seen` nomme le verrou que le connecteur
a reconnu : l'origine et `since_utc`, **tels qu'écrits dans le fichier**, jamais réécrits ; nul si aucun verrou en
place n'est connu du journal de l'arrêt d'urgence. `GuardianRules.qualified_ea_version` est la version du gardien
qualifiée par le propriétaire : le mandat passe en version 2 et une enveloppe signée avant ce changement n'est plus
enregistrée (un registre déjà écrit se relit, et la signature d'une archive se vérifie toujours). Le connecteur refuse
toute nouvelle entrée quand le gardien ne peut pas fermer, publie un autre numéro magique que celui du connecteur ou
un numéro de stratégie, tourne sous une autre version que la version qualifiée (ou sans version qualifiée), a vu une
position sans stop, ou voit un battement plus vieux que `heartbeat_stale_seconds`. Les sorties ne passent jamais par ce
contrôle. Un état d'un ancien protocole est refusé. Hors du mode de couverture, le gardien n'envoie rien et n'écrit plus son
état : toute entrée est refusée au bout de 10 s. Limite : le numéro magique est déclaré par le gardien lui-même.

**Voie d'exception du gardien** : il ferme des positions, annule des ordres en attente ou pose un verrou sans passer
par `ManagementCommand`, pour agir sans Python ni PostgreSQL. Il n'ouvre jamais de position, n'élargit jamais un stop
et ne relève jamais un verrou. Ses transactions apparaissent avec l'origine `GUARDIAN` dans `DealRecord` et sont
réconciliées par le connecteur.

## Port courtier (lot 1, jalon 1.3)

Port interne du connecteur, défini dans `src/traderia/core/ports.py` (`MarketDataPort`, `BrokerPort`) et implémenté
par l'adaptateur MetaTrader5 (jalon 1.4) et par `FakeBroker` (`src/traderia/mt5/fake_broker.py`) pour les tests. Ses
valeurs sont typées (`Decimal`, entiers, énumérations) mais restent **au niveau du courtier** : heure du serveur
brute, valeurs brutes de MT5, aucune provenance XM affirmée. Le connecteur et la collecte les traduisent en contrats
(`SymbolSpec`, `Tick`, `Bar`, `AccountSnapshot`, `DealRecord`) en y joignant le compte, le mode et la provenance
déclarée par le port (`data_origin` : `XM_DEMO` ou `XM_REAL` pour le terminal, `SIMULATED` pour le faux terminal).

| Opération | Méthode | Rendu | Remarques |
| --- | --- | --- | --- |
| Session | `connect(login, server, password: SecretValue)`, `disconnect()` | — | Mot de passe révélé au dernier moment, jamais conservé ; échec : `BrokerConnectionError` |
| Compte et terminal | `account_info()`, `terminal_info()` | `BrokerAccountInfo`, `BrokerTerminalInfo` | Modes bruts (`trade_mode_raw`, `margin_mode_raw`) ; bouton « Algo Trading » |
| Heure du serveur | `server_time()` | secondes brutes | Le connecteur mesure le décalage (`ServerClockSample`) |
| Symboles | `symbol_names()`, `symbol_info(symbol)` | `BrokerSymbolInfo` | Valeurs brutes de `symbol_info` ; décodage par `SymbolSpec` |
| Prix | `last_tick(symbol)`, `ticks_range(symbol, start_msc, end_msc)`, `bars_range(symbol, timeframe, start, end)` | `BrokerTick`, `TickColumns`, `BarColumns` | Colonnes pour les volumes ; intervalles [début, fin) en heure du serveur |
| Marge | `calc_margin(order_type, symbol, volume, price)` | `Decimal` | `order_calc_margin`, devise du compte |
| Positions et ordres | `positions(...)`, `open_orders(...)` | `BrokerPosition`, `BrokerOrder` | Filtres par symbole, numéro magique, commentaire |
| Historique | `history_orders(start, end, ...)`, `history_deals(start, end, ...)` | `BrokerOrder`, `BrokerDeal` | Recherche par commentaire (`tia:<12>`) et numéro magique pour la réconciliation |
| Vérification | `check(request)` | `BrokerCheckResult` | `order_check` : `CHECK_OK` (0) si recevable |
| Envoi | `send(request)` | `BrokerTradeResult` | Ouverture, fermeture (`DEAL` avec position), ordre en attente, modification du stop (`SLTP`), annulation (`REMOVE`) |

`BrokerRequest` vérifie sa forme à la construction (champs exigés par action, `Decimal` finis et positifs, échéance
précise seulement avec `TimePolicy.SPECIFIED`) ; sa recevabilité relève du serveur. Issues d'un envoi :

- réponse reçue : `BrokerTradeResult.retcode` (`TradeRetcode`, codes `TRADE_RETCODE_*` de MT5), conservé brut, et
  `outcome` (`classify_retcode`) : `EXECUTED` pour `DONE`, `DONE_PARTIAL`, `PLACED` ; `REFUSED` pour la liste fermée
  `REFUSED_RETCODES` (refus certains) ; `UNKNOWN` pour tout autre code (`TIMEOUT`, `ERROR`, `CONNECTION`, code
  inconnu), hypothèse H-MT5-03 ;
- `BrokerDisconnectedError` : rien n'a été transmis, **et c'est certain** : l'implémentation ne la lève que si
  l'indisponibilité est constatée avant tout appel au terminal pour cette demande ;
- `BrokerOutcomeUnknownError` : toute défaillance une fois l'appel commencé (réponse perdue, terminal perdu pendant
  l'appel, réponse vide ou illisible) ; la passerelle passe la commande en `UNKNOWN` et réconcilie par le commentaire
  avant toute nouvelle tentative, sans jamais renvoyer automatiquement.

Provenance : la source déclare `data_origin` ; le connecteur n'en tire une donnée opérationnelle XM que par
`traderia.core.provenance.operational_origin`, qui refuse une source `SIMULATED` ou `EXTERNAL_HISTORICAL` et une source
XM d'un autre mode (preuve : `tests/unit/test_provenance_separation.py`).

Le port ne contient aucune opération de retrait, de dépôt, de transfert ni de modification du compte (règle absolue
1, vérifiée par `tests/contract/test_broker_port.py`). Les règles du système (stop qui ne s'élargit jamais, débits,
chaîne signée) ne sont pas dans le port : le faux terminal accepte ce qu'accepterait le serveur.

`FakeBroker` : compte (démo, concours ou réel simulé, couverture ou compensation déclarée), symboles fournis par le
test, prix poussés ou rejoués d'un CSV, exécution au marché avec glissement, ordres en attente et échéances, stops et
objectifs déclenchés, stop-out du courtier, commissions, swaps nocturnes (triple swap), refus du serveur, scénarios
d'envoi (code imposé, latence, glissement, exécution partielle, réponse perdue, délai dépassé, terminal perdu) et
déconnexions programmées. Ce n'est pas une reproduction fidèle de XM : ses simplifications sont des hypothèses
`H-FAKE-*` de `docs/runbook/xm-facts.md`, à confirmer en démo.

## Passerelle de modèles (lot 3, figée au jalon 3.1, ADR 0037)

Interface unique de l'agent et du laboratoire : `ModelGatewayPort.complete(ModelRequest) -> ModelResponse`
(`core/ports.py`), bibliothèque `traderia.models_gateway` au jalon 3.1, service isolé avant la démonstration. Lecture
du laboratoire par l'agent : `LabReadPort` (référence de conformité `InMemoryLabReader`, filtre `recorded_at`).

| Contrat | Producteur | Consommateur | Transport | Invariants |
| --- | --- | --- | --- | --- |
| `ModelRegistry`, `ModelRegistryEntry`, `ModelCapabilities` | Propriétaire (configuration) | Passerelle | `config/models/registry.yaml` | Un seul `ACTIVE` par rôle ; replis existants, non retirés, même rôle, sans boucle ; `knowledge_cutoff` explicite (`None` = inconnue) ; distant = `secret_ref`, jamais de clé ; `base_url` sans identifiant ni requête, HTTP en clair sur la boucle locale seulement ; `local` sur la boucle locale |
| `ModelBudgetPolicy` | Propriétaire (configuration) | Passerelle (grand livre) | `config/models/budget.yaml` | Plafonds global journalier, par requête, par rôle, par expérience de trading, ombre ; aucun au-dessus du global ; alerte 80 %, refus 100 % ; budgets du laboratoire depuis `ExperimentSpec.model_budget_usd` |
| `ModelRequest`, `ChatMessage`, `ToolSpec`, `ToolCall` | Agent, laboratoire | Passerelle | Appel du port | `input_origins` obligatoire ; `untrusted` jamais système ; résultat d'outil toujours `untrusted` ; `as_of` exactement hors `PROSPECTIVE` ; `replay_of` exactement en `DECISION_REPLAY` ; `experiment_id` (slug) et `lab_experiment_id` (UUID) exclusifs ; `request_id` = clé d'idempotence |
| `ModelResponse` | Passerelle | Agent, laboratoire | Retour du port | Garantie temporelle conforme au régime ; `VERIFIED_CUTOFF` prouvée sur une réponse aboutie ; provenance la plus faible des entrées ; ombre jamais confirmatoire ; empreintes de la requête et des paramètres |
| `ModelCallRecord` | Passerelle | Journal des appels, grand livre (`restore`) | Journal structuré (métadonnées), table à venir | Une tentative par écriture ; aucun contenu ; `NOT_BILLED` = coût nul, `UNCERTAIN` = réservation entière ; dépassement enregistré tel quel |
## Sources (lot 3)

Adaptateur = classe qui déclare un `SourceDescriptor` et produit des `SourceItem` en quarantaine. Mesure d'apport :
`SourceContribution`. Les droits (`LicenceRights`) sont vérifiés avant toute collecte automatisée.

## Laboratoire (lot 2)

Figés au jalon 2.1 (ADR 0035, huit contrats) : `DatasetDescriptor`, `DataQualityReport`, `ExperimentSpec`
(préenregistrement avant tout lancement, segment scellé identifié par son contenu), `ExperimentResult` (y compris
négatif, provenance la plus faible), `StrategySpec` (version figée), `StrategyStatusChange` (journal des statuts en
ajout seul ; un changement décidé par le propriétaire est accompagné d'une `StrategyStatusDecision` signée, ADR 0036),
`KnowledgeEntry` (connaissance avec preuves, `knowledge_as_of`, revendication `MARKET`, `TECHNICAL` ou `SYNTHETIC`) et
`RegimeState` (`usable_at`, `INSUFFICIENT_DATA` motivé). ADR 0047 : `ExperimentSpec` passe en version 2 avec le
champ facultatif `random_witness` (contrat figé `RandomWitnessDeclaration`, témoin aléatoire du critère R7), omis de
toute forme sérialisée quand il est absent : aucune empreinte existante ne change. Détail des invariants : ADR 0035 et
`docs/lab/`. Rôles de
base : le laboratoire écrit dans le schéma `lab` ; il lit les données de marché et le journal des trades par des vues
en lecture seule ; l'AI Trader lit les connaissances et les états de régime en lecture seule (rôle `tia_agent`).

## Vue consolidée des expériences (ADR 0030 ; `CostEntry` figé, le reste en brouillon v0)

| Contrat | Producteur | Consommateur | Transport | Invariants |
| --- | --- | --- | --- | --- |
| `CostEntry` (figé, ADR 0037) | Passerelle de modèles (une écriture par appel facturé), registre des abonnements, propriétaire (factures) | Rapports | Table `costs` | Coût direct d'une expérience de trading (`EXPERIMENT`, `experiment_id`), d'une expérience du laboratoire (`LAB_EXPERIMENT`, `lab_experiment_id`) ou partagé (`SHARED`, aucune) ; `model_call_id` pour les coûts d'IA seulement ; `period_end >= period_start` ; trois postes de REFERENCE §20.1 (abonnements, IA, infrastructure) ; estimation signalée ; jamais imputé au capital ni au budget de perte |
| `TradingExperimentResult` | Gestionnaire de cycles (registre de l'expérience) | Rapports, interface | Inclus dans le suivant | Une expérience = un compte, un mandat, son capital et son budget ; comparaison sur le résultat diminué des coûts directs |
| `PortfolioReport` | Rapports | Propriétaire, interface | Table `portfolio_reports` | Expériences et comptes uniques ; provenance unique (jamais démo et réel ensemble) ; chaque coût compté une fois et inclus dans la période ; coûts directs d'une expérience = somme de ses écritures ; total = directs + partagés ; aucune mutualisation de capital ni de budget |

## Journal d'audit et alertes

`AuditEvent` : `hash = SHA-256(prev_hash + JSON canonique sans hash)` ; table en ajout seul (droits `INSERT` seuls) ;
vérification quotidienne de la chaîne. `Alert` : déduplication par `dedup_key`, canaux interface, Telegram, courriel.
