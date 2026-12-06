# Compte rendu du jalon 1.0 — socle du dépôt et contrats avant gel

Date : 2026-12-06. Branche : `lot1/jalon-1.0-contrats` (depuis `main` = `2d99d4a`). État : **terminé ; gel des
contrats v1 et version 0.3.0 validés par le propriétaire le 2026-12-06** (voir `2026-12-06-revue-avant-gel.md`,
§13 et §14). Aucun élément du jalon 1.1 n'est commencé.

Tous les résultats ci-dessous proviennent de commandes réellement exécutées sur le poste Windows du propriétaire le
2026-12-06 ; rien n'est supposé.

## 1. Modifications

- Contrats : `orders.py`, `account.py`, `market.py`, `control.py`, `cycles.py`, `guardian.py`, `events.py`,
  `enums.py`, `base.py`, `__init__.py` modifiés ; `journal.py`, `ledger.py`, `documents.py`, `compliance.py` créés.
- Noyau : `core/signing.py` réécrit (forme canonique, enveloppe, rotation) ; `core/safety.py` créé (double verrou du
  réel) ; `core/ports.py` (noms de secrets, `ScopedSecretStore`).
- Configuration : `config/compliance.yaml` réécrit (limites hiérarchiques) ; trois exemples de mandats datés et bornés.
- Outillage : `pyproject.toml` (version 0.2.0, mypy sur `src`, `tests`, `scripts` ; deux contrats d'import du
  coffre-fort), CI réécrite, `.pre-commit-config.yaml`, `.gitleaks.toml`, `.gitignore`, `scripts/export_schemas.py`,
  `scripts/check_branch_coverage.py`.
- Tests : `tests/factories.py` ; neuf nouveaux fichiers de tests de contrat ; un test unitaire du contrôle de
  couverture ; tests existants mis à jour sans retrait ni affaiblissement d'assertion.
- Documentation : ADR 0022 à 0029, index des ADR, `docs/contracts/README.md`, `docs/REFERENCE.md` §8.2 à §8.4,
  `docs/ROADMAP.md`, `docs/TESTING.md`, runbook (`install-poste-dev.md`, `xm-facts.md`), `CHANGELOG.md`,
  `docs/PROGRESS.md`, `docs/NEXT_STEPS.md`, copie de l'audit, `CLAUDE.md` (continuité entre sessions).
- Exploitation locale : `ops/dev/docker-compose.yml` (PostgreSQL 16, non démarré).

## 2. Corrections C1 à C8 et preuves

| Correction | Réalisation | Preuves (tests exécutés) |
| --- | --- | --- |
| C1 | `ManagementCommand` signée HMAC avec `key_id` ; motifs (intention, arrêt d'urgence, Risk Engine, position sans stop, détention, échéance d'ordre en attente) ; stop strictement resserré ; clôture partielle inférieure au volume ; arrêt d'urgence limité à fermer ou annuler ; voie d'exception du gardien documentée (ADR 0027) | `test_management.py` (14) |
| C2 | `DealRecord` (codes MT5 bruts, origine, `command_id` exigé pour la passerelle) ; `TradeRecord` (net, multiple de R, révisions) | `test_journal.py` (10) |
| C3 | `LedgerEntry` chaînée ; `PositionValuation` ; `CycleClosure` sans double comptage du latent ; `MandateLedgerState` étendu ; budget consommé et verrou du budget global | `test_ledger.py` (23) |
| C4 | `SymbolSpec` : exécution, remplissage, expiration, calcul, triple swap, séances ; valeur brute et décodée concordantes | `test_market_account.py` (19, partagé avec C5) |
| C5 | `AccountSnapshot` : mode de marge, mode brut, CONTEST, autorisations algorithmiques, `blocking_reasons` | `test_market_account.py` |
| C6 | `SignedEnvelope`, `RearmDocument` (24 h au plus), `RealUnlockDocument` (contrat et refus seulement) ; aucun document réel dans le dépôt | `test_documents.py` (19), `test_signing.py` (28) |
| C7 | `QualificationCertificate` lié à l'artefact exact ; `covers()` ; `declared_status` jamais cru | `test_certificate.py` (6), `test_contracts.py` |
| C8 | `OrderCommand.pending_expires_at` (obligatoire pour LIMIT et STOP, interdit au marché, 31 jours au plus) et `key_id` | `test_contracts.py` (91) |

Défaut réel trouvé et corrigé : `Decimal.normalize()` arrondit à 28 chiffres ; deux montants différents pouvaient
partager la même forme signée (essai de propriété Hypothesis). La forme canonique est désormais exacte.

## 3. ADR

0022 évolution des contrats avant le gel ; 0023 forme canonique, signatures, anti-rejeu, délai de 24 h, rotation et
partage de la clé HMAC ; 0024 limites hiérarchiques des requêtes ; 0025 registre en ajout seul ; 0026 double verrou du
réel ; 0027 gardien rattaché au mandat signé ; 0028 objectifs atteints et limites de perte ; 0029 environnement local.
Statut : **proposée**, acceptation au gel. Numérotation 0026 et suivantes reconstituée (l'ADR 0026 d'origine n'a
jamais été transmise). Index mis à jour : 0005, 0006, 0008, 0011, 0020, 0021 signalées comme complétées ou précisées.

## 4. Nouveaux contrats et schémas

`FROZEN_V1` : 52 modèles (dont 15 nouveaux : `ManagementCommand`, `DealRecord`, `TradeRecord`, `LedgerEntry`,
`PositionValuation`, `CycleClosure`, `TradingSession`, `SignedEnvelope`, `RearmDocument`, `RealUnlockDocument`,
`TokenBucket`, `ReconnectPolicy`, `RateLimitPolicy`, `GuardianRules`, `GuardianConfig`) ; `DRAFT_V0` : 12 ; 64
schémas JSON régénérés (15 nouveaux, 15 modifiés), fins de ligne LF ; un test fait échouer tout schéma périmé ou
orphelin. `__all__` explicite (121 noms).

## 5. Tests sous Windows

`uv run --locked pytest -m "not demo"` : **257 réussis**, 0 échec, 0 ignoré ; couverture totale 94,12 % (seuil 85 %).
`scripts/check_branch_coverage.py` : `traderia.control` et la passerelle ne contiennent pas encore de code, signalés
« en attente » (le seuil de 95 % s'appliquera dès leurs jalons). Tests de démo non exécutés (aucun terminal MT5).

## 6. Typage

`uv run --locked mypy` (strict, `src/traderia`, `tests`, `scripts`) : **aucune erreur sur 62 fichiers**. Les
erreurs de typage des tests relevées par l'audit en ligne sont résorbées (fabriques typées, annotations complètes).

## 7. Sécurité

- `lint-imports` : 7 contrats respectés, dont deux nouveaux sur le coffre-fort (lu seulement par le connecteur, le
  contrôle, la CLI, les notifications, la passerelle de modèles et les sources ; ne dépend que du noyau).
- `REAL_TRADING_AVAILABLE = False` : tout ordre, toute commande de gestion et tout compte réels sont refusés ; aucune
  configuration réelle, aucun document de déverrouillage, aucun script d'activation dans le dépôt (vérifié par test).
- Recherche de motifs de secrets dans les fichiers suivis et nouveaux : aucune occurrence. Gitleaks non exécuté
  localement (absent du poste) ; il tourne en CI (8.29.1, `.gitleaks.toml`).
- CI : actions épinglées par empreinte de commit, `uv sync --locked` ; ruff 0.17.6 identique dans `uv.lock` et le
  pré-commit (vérifié par test) ; `uv lock --check` réussi.
- `ruff check` et `ruff format --check` : propres.

## 8. Anomalies ouvertes

MT5, MetaEditor, GitHub CLI et Gitleaks absents du poste ; PostgreSQL 16 non démarré ; CI jamais exécutée sur la
branche ; hypothèses H-ACC-01, H-SYM-01, H-SYM-02, H-RATE-01, H-VAULT-01 non vérifiées ; image `postgres:16` à
épingler par empreinte. Détail : `docs/PROGRESS.md`.

## 9. Branche et PR

Branche `lot1/jalon-1.0-contrats`, commits en anglais, poussée sur `origin`. PR vers `main` à ouvrir par le
propriétaire (GitHub CLI absent) ; aucune fusion, aucun force-push.

## 10. Plan du jalon 1.1

Voir `docs/NEXT_STEPS.md` : chargement des documents signés et registre des versions de mandat (anti-rejeu, délai de
24 h compté à la réception, horloge contrôlée), coffre-fort DPAPI et dépôt de la clé HMAC par CLI, horloge, journaux
structurés avec rédaction, audit chaîné. Démarrage seulement après le gel.
