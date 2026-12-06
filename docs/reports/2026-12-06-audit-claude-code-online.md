# Audit initial de Claude Code Online et décisions du propriétaire

Copie de référence, établie le 2026-12-06 à partir des conclusions transmises par le propriétaire au début de la
session Claude Code Desktop. La session en ligne avait produit un audit et une proposition de plan, **sans rien
implémenter ni pousser sur GitHub** : le dépôt contenait alors le seul commit `2d99d4a` (kit 0.2.0).

Ce document distingue :

- **les constats initiaux** (partie A), tels que l'audit les a formulés ;
- **les décisions du propriétaire** (partie B) ;
- **ce qui a été effectivement réalisé** (partie C), mis à jour à chaque jalon. Le texte d'origine de l'ADR 0026
  n'a jamais été transmis : la numérotation à partir de 0026 a été reconstituée (voir C.3).

## A. Constats initiaux de l'audit

Vérifiés dans le code le 2026-12-06 par la session Desktop (état des lieux) :

| # | Constat | Preuve dans le kit 0.2.0 |
| --- | --- | --- |
| A1 | Versionnement incohérent | `pyproject.toml` et `traderia.__version__` en 0.1.0, `CHANGELOG.md` en 0.2.0 |
| A2 | Contrats d'interface insuffisants | `SymbolSpec` sans modes de remplissage, d'exécution, d'expiration, de calcul, ni séances ; `AccountSnapshot` sans mode de marge ni mode brut (CONTEST non distingué) |
| A3 | Aucune commande de gestion signée | `ManagementIntent` existe, mais seule `OrderCommand` est signée |
| A4 | Aucun journal complet des transactions | Aucun contrat de transaction, de frais, de swap ni de résultat en R |
| A5 | Double comptage possible entre cycles | `MandateLedgerState.equity = capital_start + realized + unrealized`, sans report du latent aux bornes |
| A6 | Budget global de perte insuffisant | `LossBudget` porte des plafonds, aucun état consommé cumulé d'un cycle à l'autre |
| A7 | Canonicalisation des signatures fragile | `0.02` et `0.020` (valeurs égales) donnent des octets signés différents ; ni type ni version dans les données signées |
| A8 | Certificats de qualification insuffisants | Pas d'empreinte d'artefact, de configuration, d'instruments, d'hypothèses de coûts ; témoin facultatif |
| A9 | Pas de limites hiérarchiques des requêtes | `config/compliance.yaml` : limites plates |
| A10 | MetaTrader 5 à vérifier sous Windows | Paquet `MetaTrader5` importable ; terminal non installé sur le poste |
| A11 | Hygiène | `__all__` dynamique ; 76 erreurs `mypy --strict` dans les tests ; CI sans `--locked` ; actions non épinglées ; ruff 0.7.4 (pré-commit) contre 0.17.6 (verrou) ; pas de configuration gitleaks ; mandats d'exemple sans expiration ; dépendances de jalons divergentes dans la roadmap |

## B. Décisions du propriétaire (2026-12-06)

### B.1 Corrections des contrats

- **C1** — `ManagementCommand` signée : rapprochement du stop, fermeture partielle, fermeture totale, annulation d'un
  ordre en attente, fermetures d'urgence ; la passerelle vérifie indépendamment qu'aucun stop ne s'élargit ; chemin
  exceptionnel du gardien MQL5 documenté.
- **C2** — `DealRecord` et `TradeRecord` ; journal en ajout seul alimenté par la passerelle (transactions, exécutions
  partielles, ouvertures et fermetures, résultats, commissions, swaps, frais, R, identifiants du courtier,
  horodatages, provenance).
- **C3** — `LedgerEntry` et `CycleClosure` ; `MandateLedgerState` complété (perte cumulée, budget consommé, latent
  reporté, remises à niveau virtuelles, flux manuels, valorisation aux bornes) ; aucun double comptage ; une clôture
  de cycle ne réinitialise jamais le budget global de perte.
- **C4** — `SymbolSpec` complété (remplissage, exécution, expiration, calcul, triple swap, séances de cotation et de
  trading), relevé dynamiquement dans MetaTrader 5, sans rien coder en dur.
- **C5** — `AccountSnapshot` complété (mode de marge, couverture ou compensation, mode brut, CONTEST, trading
  algorithmique) ; refus systématique des modes non autorisés.
- **C6** — Informations de signature du `Mandate` ; `RearmDocument` et `RealUnlockDocument` ; pour le réel,
  uniquement contrats, vérifications et refus.
- **C7** — Certificat lié à l'artefact exact (empreinte, configuration, version, instruments, périmètre, mandat,
  coûts, résultats, provenance, validité) ; le statut déclaré par l'émetteur d'une intention n'est jamais cru sans
  vérification.
- **C8** — `OrderCommand` : `pending_expires_at`, `key_id` ; expiration des ordres en attente et des commandes.

### B.2 Décisions d'architecture

- **ADR 0022** — Évolution des contrats : C1 à C8 intégrées avant le gel, schémas régénérés, documentation à jour.
- **ADR 0023** — Canonicalisation et signatures : enveloppe signée, forme canonique des décimaux, type et version dans
  les données signées, protection contre la réutilisation d'anciens mandats, refus des versions obsolètes, délai de
  24 heures avant une hausse de risque, référence temporelle fiable, rotation des clés, signature vérifiée avant de
  faire confiance au contenu.
- **ADR 0024** — Limites hiérarchiques des requêtes : système, VPS, terminal, compte, catégorie, symbole ; partage
  statique accepté s'il garantit le plafond global ; redémarrages, reconnexions et changement du nombre de terminaux.
- **ADR 0025** — Registre comptable en ajout seul : cycles = vues reconstructibles ; valorisation au marché aux bornes ;
  budget global jamais remis à zéro ; remises à niveau virtuelles sans effacement des pertes historiques.

### B.3 Autres décisions

- Objectifs : comportement configurable (poursuivre, réduire, sécuriser, suspendre, attendre la période suivante,
  proposer un retrait) ; l'atteinte d'un objectif ne bloque pas l'agent jusqu'à l'intervention du propriétaire ; une
  limite globale de perte n'autorise aucune reprise automatique.
- Comptabilité : objectifs détectés sur l'équité valorisée au marché ; un gain latent n'est jamais présenté comme
  acquis ni retirable ; solde, équité, réalisé, latent, commissions, swaps, frais, flux manuels, capital disponible,
  réservé et de dimensionnement toujours distingués.
- Gardien MQL5 : indépendant de Python et de PostgreSQL ; paramètres vérifiés contre le mandat signé ; incohérence =
  blocage des nouvelles prises de risque et alerte ; tests réels de fonctionnement, redémarrage et déconnexion.
- Réel : double verrou, dont `REAL_TRADING_AVAILABLE = False` jusqu'au lot approprié ; certificat toujours obligatoire
  pour les mandats offensifs.
- Environnement : Windows natif, Python 3.13 par uv, MT5 et MetaEditor sous Windows, DPAPI, PostgreSQL 16 dans
  Docker sans toucher à PostgreSQL 18, Docker Desktop et WSL2 conservés, GitHub et GitHub Actions (Linux et Windows).
- Versionnement : 0.2.0 mis en cohérence immédiatement ; 0.3.0 après validation et gel des contrats ; branche de
  travail et pull request par jalon ; aucune fusion automatique, aucun force-push sur `main`.
- Hygiène : exports explicites, imports et docstrings corrigés, tests typés, frontières du coffre-fort, restrictions
  d'accès aux secrets, `uv sync --locked`, actions épinglées par empreinte, ruff harmonisé, configuration gitleaks,
  contrôle de couverture de 95 % des branches des moteurs de contrôle, mandats d'exemple datés et expirant,
  dépendances de jalons harmonisées, partage des clés HMAC documenté.

## C. Réalisation

### C.1 Jalon 1.0 (branche `lot1/jalon-1.0-contrats`)

Voir `docs/reports/jalon-1.0.md` pour les preuves détaillées, et `docs/reports/2026-12-06-revue-avant-gel.md`
pour la revue critique avant gel (8 écarts de contrat supplémentaires corrigés). État : **réalisé, en attente de validation du
propriétaire au point d'arrêt du jalon 1.0**.

| Point | Statut | Où |
| --- | --- | --- |
| A1 / versionnement 0.2.0 | Fait | `pyproject.toml`, `traderia.__version__`, test de cohérence |
| C1 | Fait (contrat, invariants, documentation du gardien) | `core/contracts/orders.py`, ADR 0022 et 0027 |
| C2 | Fait (contrats) ; table en ajout seul au jalon 1.2 | `core/contracts/journal.py` |
| C3 | Fait (contrats et définitions) ; calcul par le Risk Engine au jalon 1.6 | `core/contracts/ledger.py`, ADR 0025 |
| C4 | Fait (contrat) ; relevé MT5 au jalon 1.5 | `core/contracts/market.py` |
| C5 | Fait (contrat et refus) | `core/contracts/account.py` |
| C6 | Fait (contrats et refus) ; chargement signé au jalon 1.1 | `core/contracts/control.py`, `core/contracts/documents.py` |
| C7 | Fait (contrat) ; vérification par le Risk Engine au jalon 1.6 | `core/contracts/control.py` |
| C8 | Fait | `core/contracts/orders.py` |
| ADR 0023 | Fait (enveloppe et forme canonique) ; registre des versions au jalon 1.1 | `core/signing.py` |
| ADR 0024 | Fait (contrat et configuration) ; limiteur au jalon 1.6 | `core/contracts/compliance.py`, `config/compliance.yaml` |
| Hygiène (A11) | Fait | voir le rapport du jalon |

### C.2 Restes volontairement reportés

Ils dépendent de code qui n'existe pas encore et sont inscrits dans `docs/NEXT_STEPS.md` : registre persistant des
versions de mandat (1.1), table du journal en ajout seul et rôles (1.2), limiteur de débit (1.6), calcul du registre
virtuel (1.6), vérification des paramètres du gardien (1.4 et 1.8), contrôle effectif de la couverture de 95 % des
branches (dès que `traderia.control` contient du code).

### C.3 Numérotation des ADR

0022 à 0025 suivent l'audit. Le contenu exact de l'ADR 0026 d'origine n'ayant jamais été transmis, les numéros
suivants documentent des décisions effectivement prises par le propriétaire le 2026-12-06, sans prétendre restituer
un document qui n'a jamais été créé : 0026 (double verrou du mode réel), 0027 (gardien MQL5 rattaché au mandat
signé), 0028 (objectifs atteints et limites de perte), 0029 (environnement de développement local).
