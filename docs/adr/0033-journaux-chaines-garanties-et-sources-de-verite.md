# ADR 0033 — Journaux chaînés : garanties, limites et source de vérité par catégorie

Statut : **acceptée** par le propriétaire le 2026-12-06, avec une exigence ajoutée : point de contrôle externe
authentifiable, protégé contre la modification et indépendant du stockage contrôlé (§2.2, mise en œuvre au jalon 1.2).

Complète les ADR 0004 (PostgreSQL), 0018 (audit chaîné), 0023 (anti-rejeu) et 0025 (registre comptable).

## Contexte

Le jalon 1.1 a livré sur fichiers le journal chaîné (`traderia.storage.chained_log`), l'audit, les registres
anti-rejeu et le suivi du budget global. Le jalon 1.2 apporte PostgreSQL. Le propriétaire demande deux choses :
documenter ce que la chaîne garantit et ne garantit pas, et éviter deux sources de vérité concurrentes pour les
mandats, les budgets et l'audit.

## Décision

### 1. Garanties et limites du journal chaîné

| Situation | Détectée par la chaîne et l'ancre locales | Test |
| --- | --- | --- |
| Écriture modifiée | Oui (empreinte) | `test_any_tampering_is_detected[modify]`, `test_verification_detects_…` |
| Suppression intermédiaire, insertion, réordonnancement | Oui (séquence et chaînage) | idem (`delete_middle`, `insert`, `swap`) |
| Suppression des dernières écritures | Oui, par l'ancre de tête (borne basse) | `[truncate_last]`, `test_missing_head_anchor_is_detected` |
| Écriture interrompue (fragment final) | Fragment jamais confirmé, ignoré puis retiré ; rien de confirmé n'est perdu | `test_torn_last_line…` |
| Interruption entre l'écriture et l'ancre, ancre bloquée sous Windows | Admise : l'ancre rattrape au prochain ajout ; la ligne confirmée reste | `test_lagging_head_anchor…`, `test_persistent_replace_failure…`, `test_registration_survives_an_anchor_write_failure` |
| Écritures concurrentes | Verrou entre processus : aucune bifurcation, aucun double enregistrement | `test_concurrent_processes_never_fork_the_chain`, `test_concurrent_processes_register_a_replayed_envelope_only_once` |
| **Restauration d'un état antérieur complet** (journal et ancre) | **Non** | `test_restored_older_state_passes_local_checks_but_not_an_external_checkpoint` |
| **Réécriture cohérente du journal et de l'ancre** | **Non** : la chaîne n'utilise aucun secret | `test_consistent_rewrite_of_log_and_anchor_is_caught_by_the_external_checkpoint` |
| Administrateur local malveillant | Non, localement | — |

Une chaîne de hachage n'est **pas** une garantie absolue contre la réécriture. Seul un **point de contrôle externe**
(`Checkpoint`, `<seq>:<empreinte>`) détecte les deux cas en gras, à condition d'être conservé hors de portée de
celui qui réécrit. Ce mécanisme existe dès le jalon 1.1 (`traderia audit verify --checkpoint`).

Un retour à un état antérieur est particulièrement dangereux pour le budget de perte : il effacerait un verrou
d'épuisement. Toute reprise vérifie donc le dernier point de contrôle externe avant d'autoriser une entrée.

### 2. Mécanismes complémentaires retenus pour le jalon 1.2 (sans complexité inutile)

1. **Tables en ajout seul dans PostgreSQL** pour l'audit, les registres et le registre comptable :
   - les rôles des services ont `INSERT` et `SELECT` seulement, jamais `UPDATE`, `DELETE` ni `TRUNCATE` ;
   - les migrations utilisent un rôle propriétaire distinct ;
   - les colonnes `seq`, `prev_hash` et `hash` gardent la même règle ;
   - une contrainte d'unicité sur `seq` garantit l'absence de bifurcation ;
   - l'écriture se fait dans une transaction avec un verrou consultatif par flux.
2. **Points de contrôle externes signés, quotidiens et à chaque événement critique** (arrêt d'urgence, verrou de
   budget, enregistrement de mandat), mis en œuvre par `traderia.storage.checkpoints` :
   - **authentifiables** : signature Ed25519 d'une clé de rôle `ckpt-` propre au service. Le domaine de signature
     (`traderia.checkpoint.v1`) est distinct de celui des documents et des commandes. La clé privée est dans le
     coffre du service et la clé publique dans `config/keys/checkpoint/`, hors du dossier des signataires de
     documents ; les contrats v1 ne changent pas ;
   - **protégés contre la modification** : chaque dépôt est un journal chaîné ; un point de contrôle publié ne recule
     jamais (séquence plus basse, ou même séquence avec une autre empreinte : refus) ; un dépôt altéré est refusé ;
   - **indépendants** : un dépôt qui recouvre un répertoire contrôlé est refusé. En exploitation, il faut au moins un
     dépôt hors du poste (sauvegarde chiffrée hors site, AC1-27), et le point de contrôle figure dans le rapport
     quotidien au propriétaire. Sur le poste de développement : un répertoire sur un autre support ;
   - au démarrage, un service vérifie chaque flux contre le dernier point de contrôle de chaque dépôt. Au moindre
     écart (signature, flux plus court, enregistrement réécrit), il refuse d'ouvrir de nouvelles positions et alerte.

   Limite assumée : la clé `ckpt-` est sur le poste du service. Celui qui la détient peut signer un **nouveau** faux
   point de contrôle, mais ne peut ni modifier ni retirer ceux déjà sortis de sa portée. La détection vaut jusqu'au
   dernier point de contrôle copié hors du poste. La signature empêche aussi qu'un dépôt peu fiable (support
   amovible, stockage distant) fasse accepter un point de contrôle forgé sans la clé.
3. **Vérification périodique** des chaînes par le service de contrôle, et par la CLI à la demande.

Écartés pour l'instant :
- l'horodatage par un tiers (RFC 3161) et l'ancrage public ;
- la signature HMAC des points de contrôle, remplacée par Ed25519 : la vérification n'exige que la clé publique, donc
  aucun secret dans les dépôts ni chez qui vérifie.

Ils pourront être reconsidérés au jalon 1.10 (VPS, comptes de service) si le modèle de menace l'exige.

### 3. Une source de vérité par catégorie, à partir du jalon 1.2

| Catégorie | Source de référence | Copies ou vues dérivées | Reprise et réconciliation |
| --- | --- | --- | --- |
| Contenu des mandats et des budgets globaux | Les enveloppes signées par le propriétaire | — | Revérifiées (signature, mode, échéance) à chaque chargement |
| Ordre d'acceptation, prise d'effet, anti-rejeu | Table PostgreSQL du registre des documents | Le registre fichier du 1.1, importé une fois puis gelé | Import vérifié : chaîne, enveloppes revérifiées, `received_at` d'origine conservé ; fichier renommé `*.imported` et en lecture seule ; aucune double écriture |
| Consommation du budget de perte, verrou d'épuisement | Registre comptable PostgreSQL (`LedgerEntry`, ADR 0025) | État calculé (`GlobalLossBudgetState`) | Le suivi fichier du 1.1 est importé une fois ; consommation recalculée depuis le registre comptable ; la plus prudente des deux l'emporte en cas d'écart |
| Audit des services | Table PostgreSQL `audit_events` | — | Chaîne vérifiée au démarrage, point de contrôle externe |
| Audit du poste du propriétaire (clés, signatures, hors ligne) | Fichier chaîné local, flux distinct | — | Point de contrôle noté par le propriétaire ; jamais mélangé avec l'audit des services |
| Commandes, événements d'ordre | PostgreSQL | — | Réconciliation avec le terminal MT5 (jalon 1.4) |
| Positions, transactions réelles chez le courtier | Le serveur MT5 (vérité externe) | Copies PostgreSQL | Réconciliation avant toute nouvelle commande ; un écart bloque les entrées |
| Données de marché historiques | Fichiers Parquet avec `data_origin` | Vues DuckDB (reconstructibles), catalogue PostgreSQL | Compaction vérifiée (aucune perte ni doublon) ; catalogue reconstruit depuis les fichiers |
| Secrets | Coffre-fort par compte de service | — | Jamais dans PostgreSQL ni dans Parquet |
| Configuration sans secret | Dépôt git (`config/`) | — | `traderia config check` |
| État d'arrêt d'urgence | PostgreSQL et fichier d'état du gardien MQL5 | — | L'état le plus restrictif l'emporte |

## Conséquences

- Au jalon 1.2, les modules `control.registry` et `control.global_budget` gardent leurs règles. Seul le stockage
  change : leur interface devient un port, mis en œuvre sur fichier (1.1) et sur PostgreSQL (1.2). Les mêmes tests
  sont rejoués sur les deux.
- La CLI d'import refuse un fichier dont la chaîne, l'ancre ou un point de contrôle fourni est invalide.

## Alternatives écartées

- **Double écriture fichier et PostgreSQL** : deux sources concurrentes, et des écarts sans arbitre.
- **Chaîne signée ligne par ligne** : la clé serait sur le même poste que le journal, donc sans gain contre un
  administrateur local. Seuls les points de contrôle sortis du poste sont signés.
