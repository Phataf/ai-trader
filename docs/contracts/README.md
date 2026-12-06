# Contrats d'interface entre composants

Le code fait foi : `src/traderia/core/contracts/` (modèles Pydantic immuables) et `schemas/` (schémas JSON exportés,
vérifiés par `tests/contract`). Ce document décrit qui produit, qui consomme, par quel transport, et les invariants
que le code impose ou que les composants doivent vérifier.

## Règles communes

- Modèles immuables ; tout champ inconnu est refusé ; horodatages UTC à fuseau explicite ; `Decimal` pour prix,
  volumes et montants ; identifiants UUIDv7.
- Maturité : `orders`, `account`, `market`, `control`, `guardian`, `events` sont en **v1**, figés au jalon 1.0 du lot 1 ;
  `models`, `sources`, `lab` sont des **brouillons v0**, figés au début des lots 2 et 3.
- Modifier un contrat figé : ADR, nouvelle version (nouveau modèle ou champ optionnel rétrocompatible), export des
  schémas (`python scripts/export_schemas.py`), tests mis à jour. Jamais de suppression silencieuse de champ.
- Toute donnée de marché, tout trade et tout résultat portent `data_origin` (ADR 0010).

## Chaîne d'ordre

| Contrat | Producteur | Consommateur | Transport | Invariants principaux |
| --- | --- | --- | --- | --- |
| `TradeIntent` | Stratégies, AI Trader | Risk Engine | Table `trade_intents` | Stop obligatoire et du bon côté ; pas de prix pour un ordre au marché ; échéance ; provenance XM du mode ; recette interdite en réel |
| `ManagementIntent` | Stratégies, AI Trader | Risk Engine | Table `management_intents` | Paramètres cohérents avec l'action ; le Risk Engine refuse tout stop éloigné et tout ajout |
| `RiskDecision` | Risk Engine | Compliance Engine, audit | Table `risk_decisions` | Refus = au moins une règle non respectée et aucun volume ; approbation = volume, risque, fraction, marge |
| `ComplianceDecision` | Compliance Engine | Service de contrôle | Table `compliance_decisions` | Report = `not_before` ; refus = règle citée |
| `OrderCommand` | Service de contrôle | Passerelle d'exécution | Table `order_commands` | Signature HMAC ; commentaire `tia:<12>` ; échéance ; compte, serveur et mode attendus |
| `ExecutionReport` | Passerelle | Contrôle, cycles, audit, interface | Table `execution_reports` | Exécution = prix et volume ; provenance du mode |
| `KillSwitchCommand` | Propriétaire, gardien, Risk Engine, chien de garde, Telegram | Contrôle, passerelle | Table `kill_switch_commands` + fichier de verrou | Jamais de réarmement par cette voie |

### Machine à états d'une commande

```
PENDING --(vérifications passerelle)--> SENDING --(order_send)--> SENT | FILLED | PARTIALLY_FILLED | REJECTED
PENDING --(échéance, arrêt d'urgence, signature invalide)--> EXPIRED | CANCELLED | REJECTED
SENDING --(coupure, délai, redémarrage)--> UNKNOWN --(réconciliation)--> FILLED | SENT | FAILED
```

`SENDING` est validé en base avant l'appel au terminal. `UNKNOWN` n'est jamais renvoyé automatiquement. Un
`command_id` ne produit jamais plus d'un ordre au courtier.

## Compte et registre

| Contrat | Producteur | Consommateur | Transport | Invariants |
| --- | --- | --- | --- | --- |
| `AccountSnapshot` | Passerelle | Risk Engine, cycles, interface | Table `account_snapshots` | `trade_mode_reported` comparé au mode ; écart = blocage |
| `PositionState` | Passerelle | Risk Engine, gestion | Inclus dans le précédent | Position sans stop = incident critique |
| `MandateLedgerState` | Risk Engine | Cycles, interface | Table `ledger_states` | Capital virtuel indépendant du solde de démo ; stop-out émulé ; réserve hors dimensionnement ; capital de dimensionnement au plus le capital de trading |
| `ShadowMandateResult` | Cycles | Rapports, interface | Table `shadow_results` | Période nommée (cycle ou reporting) ; approximation déclarée |

## Données de marché

| Contrat | Producteur | Consommateur | Transport | Invariants |
| --- | --- | --- | --- | --- |
| `SymbolSpec` | Connecteur (découverte quotidienne) | Risk Engine, univers, laboratoire | Table `symbol_specs` + Parquet | Provenance XM ; changements journalisés |
| `Tick`, `Bar`, `SpreadSample` | Connecteur (collecte) | Stratégies, agent, laboratoire | Parquet `{origine}/{compte}/{nature}/{symbole}/{AAAA}/{MM}/{JJ}` | ask >= bid ; barres cohérentes ; heure serveur brute conservée |
| `ServerClockSample` | Connecteur | Tous | Table `server_clock` | Décalage surveillé aux changements d'heure |
| `CalendarEvent` | Gardien (export) puis connecteur | Risk Engine (fenêtres d'annonces), agent, laboratoire | Fichier puis table `calendar_events` | Source `MQL5_CALENDAR` |
| Marge par lot | Connecteur (`order_calc_margin`, toutes les 60 s) | Risk Engine | Table `margin_cache` | Prix et instant de calcul joints ; marge de sécurité de 10 % appliquée par le Risk Engine |

## Contrôle

| Contrat | Producteur | Consommateur | Transport | Invariants |
| --- | --- | --- | --- | --- |
| `Mandate` | Propriétaire (signature Ed25519 hors du VPS) | Risk Engine, Compliance Engine, cycles | Fichier signé, copie en table `mandates` | Réel offensif sans certificat refusé quelle que soit la signature ; réel sans budget total de perte refusé ; aucune remise à niveau automatique en réel ; plafond absolu de 50 % |
| `FinancialCycle`, `ProfitTargets`, `SizingRules`, `HoldingRules`, `ReportingSchedule`, `LossBudget` | Inclus dans `Mandate` | Gestionnaire de cycles, Risk Engine, rapports | Avec le mandat | Six notions indépendantes (ADR 0020) ; aucune fin de cycle ne ferme de position ; retrait jamais automatique ; tailles plafonnées (ADR 0021) |
| `EvaluationWindows` | Propriétaire (`config/control/evaluation_windows.yaml`, revue de code) | Portes, laboratoire, rapports | Fichier, copie en table `evaluation_windows` | En jours de trading, trades ou heures, jamais en cycles ; planchers imposés |
| `TargetEvent` | Gestionnaire de cycles (lot 1), enrichi par l'agent (lot 3) | Notifications, interface, audit | Table `target_events` | Action appliquée jamais un retrait ; options présentées au propriétaire |
| `QualificationCertificate` | Évaluateur de la porte (lot 5) | Risk Engine | Table `certificates` | Provenance XM seule ; au moins 150 trades ; p de Holm au plus alpha ; alpha au plus 5 % |
| `KillSwitchState` | Contrôle | Tous | Table `kill_switch_state` | Réarmement par document signé du propriétaire |

## Gardien MQL5

Fichiers JSON compacts, UTF-8, écrits de façon atomique (fichier temporaire puis renommage), dans le dossier commun
des terminaux (`FILE_COMMON`).

| Fichier | Écrit par | Lu par | Fréquence | Contrat |
| --- | --- | --- | --- | --- |
| `traderia_<login>_heartbeat.json` | Connecteur | Gardien | 5 s | `Heartbeat` |
| `traderia_<login>_lock.json` | Connecteur ou gardien | Gardien, connecteur | À l'arrêt d'urgence | `LockFile` |
| `traderia_<login>_guardian.json` | Gardien | Connecteur | 1 s | `GuardianStatus` |
| `traderia_calendar_<AAAAMMJJ>.json` | Gardien | Connecteur | Quotidien et sur changement | liste de `CalendarEvent` |

Battement de cœur plus vieux que 60 s : le gardien signale `HEARTBEAT_STALE` ; le comportement (signalement seul ou
fermeture) est fixé par le mandat. Verrou `CLOSE_ALL_AND_LOCK` : le gardien ferme toutes les positions et toute
nouvelle position tant que le verrou existe.

## Port courtier (lot 1)

Le connecteur s'appuie sur un port interne, implémenté par l'adaptateur MetaTrader5 et par `FakeBroker` pour les
tests. Il expose, au niveau des contrats : connexion et déconnexion (identifiants passés en `SecretValue`) ;
photographie du compte ; liste et caractéristiques des symboles ; dernier tick ; ticks et barres sur un intervalle
(format colonnaire pour les volumes) ; marge par lot ; vérification et envoi d'un ordre ; recherche d'ordres et de
transactions par commentaire et numéro magique ; positions ; modification de stop ; fermeture ; heure serveur. Le
détail est défini au jalon 1.3 et documenté ici.

## Passerelle de modèles (lot 3)

`POST /v1/complete` en HTTP local : corps `ModelRequest`, réponse `ModelResponse`. Le routeur choisit le modèle si
`model_ref` est absent ; il refuse toute classe de données non autorisée pour le fournisseur ; il refuse un contenu
`untrusted` en message système ; il applique le budget ; il journalise coût et latence. `shadow: true` = comparaison
sans effet sur aucun ordre. Registre : `ModelRegistryEntry`.

## Sources (lot 3)

Adaptateur = classe qui déclare un `SourceDescriptor` et produit des `SourceItem` en quarantaine. Mesure d'apport :
`SourceContribution`. Les droits (`LicenceRights`) sont vérifiés avant toute collecte automatisée.

## Laboratoire (lot 2)

`ExperimentSpec` (préenregistrement avant tout lancement), `ExperimentResult` (y compris négatif), `StrategySpec`
(version figée, statut de validation), `KnowledgeEntry` (connaissance avec preuves). Rôles de base : le laboratoire
écrit dans le schéma `lab` ; il lit les données de marché et le journal des trades par des vues en lecture seule.

## Journal d'audit et alertes

`AuditEvent` : `hash = SHA-256(prev_hash + JSON canonique sans hash)` ; table en ajout seul (droits `INSERT` seuls) ;
vérification quotidienne de la chaîne. `Alert` : déduplication par `dedup_key`, canaux interface, Telegram, courriel.
