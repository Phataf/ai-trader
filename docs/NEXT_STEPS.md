# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-06.

## Point d'arrêt en cours : gel des contrats (fin du jalon 1.0)

Revue avant gel et finalisation faites (`docs/reports/2026-12-06-revue-avant-gel.md`, §13). Rien du jalon 1.1 ne
commence avant :

1. à faire par le propriétaire : relire la PR n°3 (finalisation) et sa CI, puis la fusionner lui-même ;
2. à décider par le propriétaire : protéger `main` (`docs/runbook/protection-branche-main.md`, ensemble de règles prêt
   à appliquer) ;
3. sa décision sur le **gel des contrats v1** (55 modèles), l'**acceptation des ADR 0022 à 0030** et le **passage à
   la version 0.3.0**.

Après accord, les modifications préparées dans `stash@{0}` (« freeze-0.3.0 ») sont appliquées et complétées :
- statut des ADR 0022 à 0030 passé à « acceptée » (l'ADR 0030 est à ajouter au stash) ;
- CHANGELOG « Non publié » → `0.3.0` ; version du paquet 0.3.0 dans `pyproject.toml`, `src/traderia/__init__.py` et
  `uv.lock` ;
- en-têtes de PROGRESS, NEXT_STEPS et du rapport mis à jour ;
- vérifications complètes, puis commit poussé dans une PR que le propriétaire fusionne. L'étiquette `v0.3.0` est posée
  par lui après la fusion.

## Questions en attente pour le propriétaire

- Gel des contrats v1, acceptation des ADR 0022 à 0030, version 0.3.0 : accord ?
- Protection de `main` par l'ensemble de règles proposé : l'appliquez-vous vous-même, ou m'autorisez-vous à le
  faire ?
- `.wslconfig` : moment de l'application (arrêt de WSL2 et de tous les conteneurs) ; besoin réel de mémoire de BRVM à
  confirmer avant d'appliquer ; `autoMemoryReclaim=gradual` ou valeur par défaut (`dropCache`) ?
- Budgets de perte des expériences de démo A, B et C : 100 USD chacune (valeurs d'exemple) ?
- Montant du budget global de perte du réel : sans objet tant que le réel est verrouillé ; il sera exigé avant tout
  mandat réel (ADR 0030).
- Installation du terminal MT5 de démo XM et de MetaEditor (`install-poste-dev.md` §1), création du compte Windows
  dédié : nécessaires à S1 à S3 (poste d'abord), au plus tôt au jalon 1.1 pour S2, au jalon 1.4 pour S1 et S3.

## Plan proposé du jalon 1.1 (configuration, coffre-fort, horloge, journaux, audit)

Ne commence qu'après le gel. Tests d'abord pour tout le code de sécurité.

| Étape | Contenu | Tests et critères |
| --- | --- | --- |
| 1. Horloge | `Clock` système et horloge figée (`FrozenClock`) ; aucune lecture directe de l'heure dans la logique | Test d'absence de `datetime.now()` hors de l'horloge système |
| 2. Journaux | `traderia.observability` : structlog JSON, filtre de rédaction (secrets, jetons, requêtes MT5 complètes, contenu d'abonnement) | Tests d'abord : faux secrets injectés jamais présents dans la sortie (AC1-03, volet journaux) |
| 3. Coffre-fort | `traderia.vault` : `SecretStore` sur `keyring`, repli DPAPI direct (H-VAULT-01) ; `traderia vault set` à saisie masquée ; dépôt de la clé HMAC dans les coffres du contrôle et de la passerelle, rotation par `key_id` avec chevauchement | Tests unitaires avec coffre factice ; essai réel = **S2** sur le poste (sur accord, compte Windows dédié), puis sur le VPS |
| 4. Configuration | `traderia.config` : chargement des YAML ; documents signés ouverts par `open_envelope` (rôle de clé, charge canonique) ; trousseau des clés publiques `config/keys/` | Mandat non signé, altéré, signé par la mauvaise clé ou non canonique : démarrage refusé (AC1-04) |
| 5. Registres anti-rejeu | Registre des versions de mandat **et** de budget global de perte : version strictement croissante, version remplacée, même version au contenu différent refusée, enveloppe déjà vue refusée ; délai de 24 h compté à l'enregistrement par le VPS | Tests d'abord, avec horloge figée ; resserrement immédiat, hausse après 24 h |
| 6. Budget global | Vérification `real_loss_budget_refusals` à l'acceptation de tout mandat réel (sans effet tant que le réel est verrouillé) | Tests : mandat réel sans budget global, somme dépassée, deux mandats sur un compte |
| 7. Audit | Journal d'audit chaîné (`AuditEvent`, `chain_hash`), vérification de chaîne, détection d'une altération | Tests : écriture modifiée, supprimée ou réordonnée détectée |
| 8. CLI | `traderia mandate sign` (sur le poste du propriétaire seulement : sa clé ne va jamais sur le VPS), `traderia mandate verify`, `traderia vault set`, `traderia audit verify` | Tests de bout en bout sur fichiers temporaires |

Hors périmètre du 1.1 : PostgreSQL (1.2), connecteur MT5 (1.4), S1 et S3 (1.4).

## Ensuite

Jalon 1.2 (stockage PostgreSQL 16, migrations Alembic, Parquet et DuckDB), puis proposition des quatre chantiers
parallèles (prompt du lot 1, section 6).
