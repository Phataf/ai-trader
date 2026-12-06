# Rapport du jalon 1.1 — configuration, coffre-fort, horloge, journaux, audit, CLI

Branche `lot1/jalon-1.1` (depuis `main` = `0dd72c1`, gel 0.3.0). Date : 2026-12-06. Aucune fusion automatique : la
PR est à fusionner par le propriétaire après CI verte sur son dernier commit. Aucun ordre, aucune connexion à un
compte, aucun accès réseau dans les tests. Le mode réel reste verrouillé (`REAL_TRADING_AVAILABLE = False`).

## 1. Fonctionnalités réellement implémentées

| Étape | Livré | Fichiers |
| --- | --- | --- |
| 0. Harmonisation A/B/C (ADR 0031, proposée) | Corps de mandat commun aux trois approches ; seules l'intelligence de décision et les stratégies autorisées diffèrent. Campagnes d'expérience : comparaison contrôlée (exactement A, B, C, mêmes conditions) ou recherche libre (comptes isolés), jamais mélangées dans un rapport | `config/demo/mandates/`, `config/demo/experiments/`, `core/contracts/portfolio.py` |
| 1. Horloge | `CheckedClock` : monotone, petit recul absorbé, grand recul ou recul sous un plancher = `ClockRegressionError`. Test statique : aucune lecture directe de l'heure dans `src/` hors de l'horloge système et d'`uuid7` | `core/ports.py` |
| 2. Journaux | structlog JSON ; rédaction des `SecretValue`, des clés sensibles, des motifs (clé privée, jetons GitHub, AWS, Bearer, clés d'API, Slack), des secrets enregistrés auprès du `SecretScrubber` ; requête MT5 réduite à la liste de ses champs ; contenu d'abonnement réduit à une empreinte | `observability/logging.py` |
| 3. Coffre-fort | `KeyringSecretStore` (Gestionnaire d'identification), repli `DpapiFileSecretStore` (DPAPI portée utilisateur par `ctypes`, entropie applicative, écriture atomique, **répertoire réservé au compte**), vue en lecture seule pour les services. Trousseau HMAC des commandes : clé active, clés acceptées (rotation avec chevauchement, refus d'une clé retirée) | `vault/`, `control/keys.py` |
| 4. Documents signés | Chargeur YAML sûr (clés en double refusées), fenêtres d'évaluation refusées sous leur plancher (AC1-32), clés publiques `config/keys/<key_id>.pub` (rôle vérifié), vérification d'enveloppe puis règles de temps et de mode : mandat expiré refusé, mandat de démo limité aux comptes `xm-demo-*`, réarmement dans sa fenêtre, certificat non expiré ; tout document réel lève `RealTradingLockedError` | `config/` |
| 5. Registres anti-rejeu | Mandats et budgets globaux : enveloppe rejouée, version ancienne, déjà vue ou qui saute une version refusées, y compris après redémarrage ; prise d'effet immédiate pour un resserrement de la version en vigueur **et** de la dernière enregistrée, sinon après 24 heures comptées à la réception ; aucun retour à une version antérieure quand la version en vigueur expire ; recul d'horloge refusé | `storage/chained_log.py`, `control/registry.py` |
| 6. Budget global | Consommation par mandat persistante, jamais en baisse, mandats clos comptés ; verrou d'épuisement persistant, levé seulement par une version ultérieure en vigueur au-dessus de la consommation ; pas de budget en vigueur = refus ; contrôle d'entrée réelle : verrou du réel d'abord, puis `real_loss_budget_refusals`, puis marge « tous stops touchés » | `control/global_budget.py` |
| 7. Audit chaîné | `AuditEvent` (contrat v1) chaîné par `chain_hash`, sur un journal chaîné en ajout seul (verrou entre processus, ancre de tête, écriture interrompue) ; double vérification ; charge rédigée avant l'empreinte | `storage/audit.py` |
| 8. CLI | `traderia keys generate`, `doc sign`, `doc verify`, `doc register`, `vault set`, `vault check`, `audit verify`, `config check` ; saisie masquée, clé privée chiffrée et refusée dans un dépôt git, aucune signature de document réel | `cli/`, `docs/runbook/cli-administration.md` |

Les moteurs de contrôle (registres, budget global, trousseau HMAC, audit) n'importent ni n'appellent aucun composant
d'IA : contrats `import-linter` respectés et tests sans réseau (`pytest-socket`).

## 2. Tests et preuves de validation (exécutés sur le poste Windows, 2026-12-06)

| Contrôle | Résultat |
| --- | --- |
| `uv lock --check` | à jour |
| `uv run pytest -m "not demo" --cov` | **428 réussis, 1 ignoré** (refus DPAPI hors Windows, vérifié sur la CI Linux), couverture **96 %** |
| `ruff check`, `ruff format --check` | propres |
| `mypy` strict | aucune erreur (88 fichiers) |
| `lint-imports` | 7 contrats respectés |
| `scripts/export_schemas.py` | 72 schémas, inchangés |
| Gitleaks (historique de la branche) | aucune fuite (voir §5, faux positif corrigé avant envoi) |
| `traderia config check` sur le dépôt | « Configuration valide » ; avertissement : aucune clé publique dans `config/keys` |

Exigences transversales et tests qui les prouvent :

| Exigence | Tests |
| --- | --- |
| Persistance après redémarrage | `test_records_survive_a_restart`, `test_old_mandate_is_refused_after_restart`, `test_consumption_is_summed_across_mandates_and_survives_restart`, `test_reaching_the_cap_latches…`, `test_chain_continues_after_restart`, `test_dpapi_file_store_persists_across_instances` |
| Concurrence entre processus | `test_concurrent_processes_never_fork_the_chain` (4 processus réels × 25 ajouts : séquence continue, aucune perte) |
| Mises à jour atomiques | décision et écriture sous le même verrou (`test_builder_sees_current_records_and_can_refuse_atomically`) ; ligne non confirmée ignorée puis retirée (`test_torn_last_line…`) ; écriture DPAPI atomique |
| Rotation des clés | `test_rotation_with_overlap_then_retirement`, `test_only_the_active_key_signs` |
| Expiration des documents | `test_expired_mandate_is_refused`, `test_rearm_document_is_only_valid_inside_its_window`, `test_expired_document_cannot_be_registered`, `test_expired_registered_mandate_is_never_active_and_no_fallback`, `test_expired_mandate_is_not_signed` |
| Refus des anciens mandats | `test_replays_old_versions_and_gaps_are_refused`, `test_same_envelope_twice_is_a_replay` |
| Intégrité de l'audit (AC1-07) | `test_verification_detects_modified_deleted_or_inserted_lines`, `test_event_level_chain_is_checked_even_if_transport_chain_is_rebuilt`, `test_any_tampering_is_detected` |
| Cohérence du budget global | `test_a_mandate_loss_never_decreases`, `test_lowering_the_cap_below_consumption_latches`, `test_entry_refusals_are_pure_and_conservative`, `test_missing_budget_fails_closed` |
| Protection des secrets (AC1-03) | `test_injected_fake_secret_never_reaches_the_audit`, `test_log_redaction.py`, `test_vault_set_is_masked_confirmed_and_never_echoed` |
| Verrou du réel (AC1-09) | `test_real_documents_are_always_refused_while_real_mode_is_locked`, `test_real_entry_check_hits_the_real_lock_first`, `test_cli_never_signs_real_documents` |
| Mandat non signé, altéré, clé inconnue (AC1-04) | `test_unsigned_tampered_or_foreign_mandate_prevents_start`, `test_unsigned_or_foreign_document_is_never_registered` |
| Fenêtres sous plancher (AC1-32) | `test_evaluation_window_below_its_floor_is_refused`, `test_config_check_refuses_a_window_below_its_floor` |

La CI GitHub (Linux, Windows, Gitleaks) sur le dernier commit de la PR est la preuve de référence : voir la PR.

## 3. Résultats de l'expérience S2

Détail : `docs/reports/experiences/2026-12-06-S2-poste-proprietaire.md` (preuve JSON sans aucune valeur).

- Sous le **compte interactif** du propriétaire : `keyring` retient `WinVaultKeyring` ; écriture, relecture et
  effacement corrects ; DPAPI direct correct, clair absent du fichier.
- **Écart trouvé et corrigé** : le fichier DPAPI héritait des droits `Système` et `Administrateurs`. Le répertoire du
  coffre perd désormais l'héritage et ne garde que le compte courant (test Windows dédié).
- **Non fait, en attente de votre accord** : la partie décisive de S2 (compte de service dédié, session 0, lecture
  refusée depuis un autre compte, redémarrage, changement et réinitialisation du mot de passe). Elle exige de créer un
  compte Windows et une tâche planifiée.
- H-VAULT-01 : **partiellement vérifiée**. AC1-05 n'est donc pas encore prouvé.

## 4. Risques résiduels

1. **S2 incomplète** : le fonctionnement sans session interactive sous un compte de service reste à constater.
2. **Ancrage local de l'audit et des registres** : quelqu'un qui peut réécrire à la fois un journal et son ancre peut
   reconstruire une chaîne cohérente. Il faut des droits NTFS par compte de service (jalon 1.10), une copie hors du
   poste (AC1-27) et PostgreSQL avec des rôles séparés (jalon 1.2).
3. **Horloge** : seul le recul sous le dernier enregistrement est détecté. Le contrôle contre l'heure du serveur MT5
   (`ServerClockSample`, ADR 0023) arrive avec le connecteur (jalon 1.4).
4. **Premier mandat** : interprétation prudente retenue. Une version 1 attend aussi 24 heures, car passer de
   « aucun mandat » à un mandat est une hausse. Pour démarrer une expérience à une date donnée, il faut enregistrer le
   mandat la veille. À confirmer (question 2).
5. **Échec intermittent non expliqué** : un passage de la suite complète avec couverture a signalé 1 échec. Le
   détail n'a pas été conservé, et l'échec ne s'est pas reproduit en 6 passages complets ni en 15 passages des tests
   sur fichiers. Durcissement appliqué au point fragile connu sous Windows (`os.replace` gêné par un antivirus :
   reprises ; ancre de tête mise à jour au mieux après la ligne durable). À surveiller sur la CI.
6. **Dossier de profil sous git** : `C:\Users\Administrateur` est un dépôt git avec un dépôt distant. Un fichier du
   profil, une clé privée par exemple, pourrait y être validé par erreur. La CLI refuse d'y écrire une clé privée.
   Vérifiez ce que ce dépôt suit et où il pousse.
7. **Aucune clé publique** dans `config/keys` : aucun document signé ne peut encore être vérifié en service. Vous
   générez `owner-2026` vous-même, hors du profil (`docs/runbook/cli-administration.md`).
8. **Budget global non branché** : la consommation viendra du registre comptable (jalons suivants) ; le contrôle reste
   inaccessible tant que le réel est verrouillé, et c'est voulu.
9. **CI** : le job `quality` utilise encore `actions/checkout` v4.2.2 et `setup-uv` v6.4.3 (Node 20). Leur mise à
   jour demande votre accord, comme pour Gitleaks.
10. **Branche locale `backup/jalon-1.1-avant-fixup`** : sauvegarde d'avant la correction du faux positif (§5), jamais
    poussée. À supprimer avec votre accord.

### État des risques après la validation du propriétaire (2026-12-06, finalisation)

| Risque | Suite donnée |
| --- | --- |
| 1. S2 incomplète | Outillage complet, essayé en lecture seule sous le compte du propriétaire : `scripts/s2_full_probe.py`, `scripts/s2_lsa_rights.py`, `ops/s2/s2.ps1`. Exécution sous le compte dédié sur accord, étape par étape (`docs/runbook/experiences-s1-s3.md`). **Toujours ouvert** |
| 2. Ancrage local | Point de contrôle externe (`seq:empreinte`) : `traderia audit verify --checkpoint`. Garanties et limites dans l'ADR 0033, proposée. Tests : modification, suppression intermédiaire, troncature de la fin, restauration d'un état ancien, réécriture cohérente du journal et de son ancre, interruption entre l'événement et l'ancre, écritures concurrentes |
| 3. Horloge | Inchangé (jalon 1.4) |
| 4. Premier mandat | Tranché par l'ADR 0032 : en démo, prise d'effet à réception ; en réel, 24 heures pour le premier mandat et toute hausse ; un changement de mode est refusé |
| 5. Échec intermittent | **Ouvert.** Capture automatique de tout échec (nom, trace, graine Hypothesis, environnement, erreurs Windows, sorties rédigées) en local et en artefact de CI. Nouveaux tests : `os.replace` refusé puis repris, refus persistant sans perte de ligne confirmée, échec de l'ancre après une ligne durable, quatre processus qui rejouent la même enveloppe (une seule acceptée) |
| 6. Profil sous git | Examiné en lecture seule : lié au dépôt GitHub d'Epicure, aucun fichier suivi ni commit. Neutralisation proposée (`docs/runbook/cle-proprietaire.md` §6). Rien n'est modifié |
| 7. Clé publique | Espace `C:\TraderIA-Secure` préparé (droits réservés au compte, hors de tout dépôt) ; `traderia keys check` et empreinte SHA-256 ajoutés ; procédure de sauvegarde et de restauration écrite |
| 8. Budget global | Inchangé. Le suivi garde désormais une perte enregistrée avant la prise d'effet du budget |
| 9. Actions Node 20 | Fait : `actions/checkout` v7.0.1, `astral-sh/setup-uv` v10.4.2, `actions/upload-artifact` v7.0.2 (nouveau, échecs seulement). Toutes en Node 24, épinglées par SHA vérifié. Noms des contrôles inchangés, aucune exigence réduite |
| 10. Branche de sauvegarde | Vérifiée, puis supprimée en local : seul écart, le renommage de trois lignes, présent dans la branche poussée |

**Échec de la CI de la PR n°6** (premier envoi après la fusion de `main`), corrigé sans baisser aucun seuil :

- Linux : la porte de couverture des branches de `control/` (95 %) n'avait pas été lancée localement : 92,6 %. Ajout
  de tests de refus (clé active absente, perte antérieure au budget) et retrait d'une vérification morte : 100 %. La
  porte fait désormais partie des contrôles locaux.
- Windows : `icacls` rendait 0 sans retirer l'héritage sur le runner, et le test du coffre l'a vu. Les droits passent
  par l'API Windows native : liste protégée, relecture, `AclError` si le résultat n'est pas exact. Un répertoire de
  coffre existant ouvert à d'autres comptes est refusé.

Résultats locaux après les corrections : 447 tests réussis, 1 ignoré ; couverture totale 96 % ; `control/` à 100 %
des branches ; ruff, format, mypy strict, lint-imports (7 contrats) propres ; 72 schémas inchangés ; Gitleaks sans
fuite.

## 5. Incident de la session : faux positif Gitleaks corrigé avant envoi

Avant l'envoi, Gitleaks a signalé la règle `generic-api-key` dans `tests/unit/test_config_loading.py`, sur la
signature d'une fonction de test, dont un paramètre s'appelait « key » avec une clé de test par défaut. Ce n'est
pas un secret, seulement un nom de paramètre. La branche n'avait
jamais été poussée. Le paramètre a été renommé et la correction fusionnée dans le commit d'origine (sauvegarde
préalable dans une branche locale). Aucune exclusion n'a été ajoutée à Gitleaks, et le scan de l'historique à
pousser est propre.

## 6. Plan détaillé du jalon 1.2 — stockage

Prérequis, sur votre accord explicite :

- (a) application de `ops/dev/wslconfig.proposed.ini`, ce qui arrête WSL2 et tous les conteneurs ;
- (b) démarrage de PostgreSQL 16 dans Docker sur le port 5434 (`ops/dev/docker-compose.yml`), PostgreSQL 18 intact ;
- (c) mot de passe des rôles saisi par vous dans le coffre (`traderia vault set db.<rôle>`).

| Étape | Contenu | Tests et critères |
| --- | --- | --- |
| 1. Socle SQL | SQLAlchemy 2, moteur et sessions, paramètres de connexion sans secret, mot de passe lu dans le coffre ; Alembic initialisé | Connexion refusée sans secret ; aucune chaîne de connexion journalisée |
| 2. Schéma | Tables de `docs/contracts/README.md` : commandes, événements d'ordre, transactions et trades, registre comptable, audit, registres de mandats et de budgets, consommation, arrêt d'urgence, alertes, métadonnées de marché ; `data_origin` partout | Migrations montantes et descendantes sur base vide et sur base peuplée (AC1-06) |
| 3. Rôles | Un rôle par compte de service, moindre privilège : par exemple, les stratégies n'écrivent jamais dans `order_commands` ; ajout seul pour l'audit et le registre comptable (pas d'`UPDATE` ni de `DELETE`) | Tests d'intégration par rôle : chaque interdiction vérifiée par une vraie requête refusée |
| 4. Files | `FOR UPDATE SKIP LOCKED`, `LISTEN/NOTIFY` | Concurrence : plusieurs consommateurs, aucun message traité deux fois |
| 5. Portage | Audit, registres anti-rejeu et budget global sur PostgreSQL, mêmes règles (transaction sérialisable ou verrou consultatif) ; import vérifié des journaux fichiers | Mêmes tests que le 1.1, rejoués sur PostgreSQL |
| 6. Parquet et DuckDB | Stockage partitionné (symbole, jour), fichiers horaires, compaction quotidienne, vues DuckDB, provenance | Écriture, compaction et relecture ; pas de perte ni de doublon |
| 7. CI | Service PostgreSQL 16 dans le job Linux pour les tests marqués `integration` ; Windows sans base | CI verte sur les trois contrôles |
| 8. Clôture | Rapport `docs/reports/jalon-1.2.md` ; signal de démarrage possible des lots 2 à 4 en parallèle (prompt du lot 1) | Critères AC1-06 prouvés |
