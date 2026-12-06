# ADR 0022 — Évolution des contrats avant le gel (corrections C1 à C8)

Statut : acceptée, 2026-12-06 (gel des contrats v1 validé par le propriétaire, version 0.3.0).

## Contexte

L'audit réalisé dans Claude Code Online (`docs/reports/2026-12-06-audit-claude-code-online.md`) a relevé, avant le gel
des contrats v1, huit lacunes (C1 à C8) : aucune commande signée pour gérer une position ouverte, aucun journal des
transactions, un registre comptable trop pauvre pour distinguer solde, latent, flux manuels et budget de perte, des
spécifications de symbole et de compte incomplètes (modes de remplissage, d'expiration, de marge, CONTEST), des
documents signés sans enveloppe, des certificats non rattachés à l'artefact qu'ils qualifient, et un ordre en attente
sans échéance serveur ni identifiant de clé. Tant que les contrats ne sont pas figés, les corriger ne coûte qu'un
export de schémas ; après le gel, chaque correction exigerait une ADR et une montée de version.

## Décision

Les contrats v1 sont complétés avant le gel, en une seule fois :

| Correction | Contrats | Module |
| --- | --- | --- |
| C1 | `ManagementCommand` signée (rapprocher le stop, clôture partielle ou totale, annulation d'un ordre en attente, fermetures d'urgence) ; la passerelle revérifie qu'un stop ne s'élargit jamais | `orders.py` |
| C2 | `DealRecord`, `TradeRecord` (journal en ajout seul, révisions) | `journal.py` |
| C3 | `LedgerEntry`, `PositionValuation`, `CycleClosure`, `MandateLedgerState` étendu (ADR 0025) | `ledger.py` |
| C4 | `SymbolSpec` : modes d'exécution, de remplissage, d'expiration et de calcul, triple swap, sessions de cotation et de négociation ; valeur brute MT5 conservée à côté de la valeur décodée | `market.py` |
| C5 | `AccountSnapshot` : mode de marge (couverture ou compensation), mode brut, CONTEST, autorisations de trading algorithmique ; modes non admis refusés (`blocking_reasons`) | `account.py` |
| C6 | `SignedEnvelope`, `RearmDocument`, `RealUnlockDocument` (contrats et refus seulement, ADR 0023 et 0026) ; le mandat perd ses champs de signature internes | `documents.py`, `control.py` |
| C7 | `QualificationCertificate` lié à l'artefact exact (empreintes du code et de la configuration, version, instruments, horizons, caractéristiques du mandat dont les règles de dimensionnement, hypothèses de coûts, résultats, validité) ; le statut déclaré par l'émetteur d'une intention n'est jamais cru (`StrategyRef.declared_status`) | `control.py`, `orders.py` |
| C8 | `OrderCommand` : `pending_expires_at`, `key_id` ; commentaire d'ordre obligatoirement dérivé de `command_id` (commandes d'ouverture et de gestion), base de la réconciliation | `orders.py` |

S'y ajoutent les contrats des ADR 0024 (`TokenBucket`, `ReconnectPolicy`, `RateLimitPolicy`) et 0027
(`GuardianRules`, `GuardianConfig`). `FROZEN_V1` compte 52 modèles, `DRAFT_V0` 12 ; les 64 schémas de `schemas/`
sont régénérés et vérifiés par `tests/contract` (un schéma orphelin ou périmé fait échouer les tests). Après
l'ADR 0030 : 55 modèles figés, 15 brouillons, 70 schémas.
Le paquet passe en 0.2.0 cohérente (version, CHANGELOG et contrats alignés), puis en 0.3.0 au gel des contrats,
validé par le propriétaire le 2026-12-06 après la revue avant gel.

## Conséquences

- Les champs ajoutés sont obligatoires quand la sécurité l'exige (échéance d'un ordre en attente, `key_id`,
  empreintes du certificat) : aucun document antérieur n'est accepté sans eux, ce qui est sans effet puisqu'aucun
  n'a été produit hors des tests.
- Les valeurs propres au courtier (modes, sessions, triple swap) sont lues dynamiquement depuis MT5 ou le gardien ;
  rien n'est codé en dur. Les points non confirmés sont des hypothèses nommées (`docs/runbook/xm-facts.md`).
- Après le gel, toute modification d'un de ces contrats exige une nouvelle ADR et une montée de version.

## Alternatives écartées

Geler d'abord et corriger ensuite par versions successives (multiplie les migrations avant même la première
exécution) ; décrire les nouveaux besoins en dehors des contrats (règles invérifiables par les tests).
