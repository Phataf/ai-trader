# ADR 0033 — Journaux chaînés : garanties, limites et source de vérité par catégorie

Statut : **acceptée** par le propriétaire le 2026-12-06, avec une exigence ajoutée : point de contrôle externe
authentifiable, protégé contre la modification et indépendant du stockage contrôlé (§2.2, mise en œuvre au jalon 1.2).

**Amendée le 2026-12-06** (validation du jalon 1.2 par le propriétaire) : migration par marqueur `.migrated.json` et
lecture seule validée, à condition de ne pas reposer sur le seul fichier local (§4) ; fraîcheur des points de contrôle
et indépendance du dépôt de référence (§5) ; clé de point de contrôle distincte des clés du propriétaire et de la
porte statistique ; toute anomalie d'intégrité bloque les nouvelles prises de risque (§6).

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
| Ordre d'acceptation, prise d'effet, anti-rejeu | Table PostgreSQL du registre des documents | Le registre fichier du 1.1, importé une fois puis gelé | Import vérifié : chaîne, enveloppes revérifiées, `received_at` d'origine conservé ; fichier achevé par un enregistrement final de migration, marqué `.migrated.json` et en lecture seule (§4, au lieu du renommage `*.imported` d'abord prévu) ; aucune double écriture |
| Consommation du budget de perte, verrou d'épuisement | Registre comptable PostgreSQL (`LedgerEntry`, ADR 0025) | État calculé (`GlobalLossBudgetState`) | Le suivi fichier du 1.1 est importé une fois ; consommation recalculée depuis le registre comptable ; la plus prudente des deux l'emporte en cas d'écart |
| Audit des services | Table PostgreSQL `audit_events` | — | Chaîne vérifiée au démarrage, point de contrôle externe |
| Audit du poste du propriétaire (clés, signatures, hors ligne) | Fichier chaîné local, flux distinct | — | Point de contrôle noté par le propriétaire ; jamais mélangé avec l'audit des services |
| Commandes, événements d'ordre | PostgreSQL | — | Réconciliation avec le terminal MT5 (jalon 1.4) |
| Positions, transactions réelles chez le courtier | Le serveur MT5 (vérité externe) | Copies PostgreSQL | Réconciliation avant toute nouvelle commande ; un écart bloque les entrées |
| Données de marché historiques | Fichiers Parquet avec `data_origin` | Vues DuckDB (reconstructibles), catalogue PostgreSQL | Compaction vérifiée (aucune perte ni doublon) ; catalogue reconstruit depuis les fichiers |
| Secrets | Coffre-fort par compte de service | — | Jamais dans PostgreSQL ni dans Parquet |
| Configuration sans secret | Dépôt git (`config/`) | — | `traderia config check` |
| État d'arrêt d'urgence | PostgreSQL et fichier d'état du gardien MQL5 | — | L'état le plus restrictif l'emporte |

### 4. Migration des journaux du 1.1 : preuve persistante et authentifiable (amendement du 2026-12-06)

Le renommage `*.imported` d'abord prévu est remplacé : un service mal configuré repartirait d'un registre **vide**
(perte de l'anti-rejeu et du verrou de budget). Le marqueur fait échouer, mais il ne suffit pas seul. Quatre
protections indépendantes, posées par `traderia db import-chain` (`storage.db.streams.import_chained_log`) :

1. **Enregistrement final de migration** (`traderia.chain.migrated.v1`), ajouté au journal fichier et chaîné comme les
   autres. Un journal qui le porte est refusé en lecture et en écriture, avec ou sans marqueur ; une ligne écrite
   après lui est une altération. Le retirer exige de tronquer le fichier : l'ancre de tête le voit.
2. **Preuve de migration dans PostgreSQL** (`tia.chain_migrations`, en ajout seul, une ligne par flux, écrite par
   l'administrateur seul) : nom et empreinte SHA-256 du fichier importé, nombre d'enregistrements, tête importée,
   enregistrement final. Une seconde migration du même flux est refusée.
3. **Point de contrôle signé de la migration** (`migration:<table>:<flux>`), déposé avec celui du flux
   PostgreSQL dans les dépôts de points de contrôle ; l'import exige la clé `ckpt-` et au moins un dépôt.
4. **Marqueur `.migrated.json` et lecture seule**, pour l'exploitant.

PostgreSQL est ensuite la seule source de vérité de ces catégories. Les services ouvrent un registre par
`storage.db.truth.open_source_of_truth` (catégories `mandates`, `global-budgets`, `loss-budget`, `audit`), jamais par
un chemin de fichier. Comportements prouvés par `tests/integration/test_pg_truth.py` :

| Situation | Comportement |
| --- | --- |
| Marqueur supprimé | Fichier toujours refusé (enregistrement final) ; PostgreSQL s'ouvre normalement |
| Enregistrement final retiré | Ancre de tête incohérente ; empreinte différente de la preuve : refus (`LegacyRegistryError`) |
| Ancien registre restauré à sa place | Empreinte différente de la preuve : jamais utilisé ; jamais réimporté |
| Migration interrompue (avant la preuve) | Ni le fichier ni PostgreSQL ne s'ouvrent (`MigrationIncompleteError`) ; reprise sans doublon |
| PostgreSQL indisponible | `SourceOfTruthUnavailableError` : **aucun repli** vers un fichier, ancien ou vide |
| Retour d'un service à l'ancien registre | Refusé par le journal lui-même (`MigratedLogError`) ; les services n'ont plus de chemin de fichier |
| Base restaurée d'avant la migration, fichier présent | Fichier marqué migré sans preuve en base : refus |
| Base restaurée d'avant la migration, fichier disparu | Indétectable localement ; détecté par les points de contrôle signés (§5) : flux et migration attestés absents |
| Flux PostgreSQL privé de sa tête importée | `SourceOfTruthIntegrityError` |
| Budget de perte épuisé avant la migration | Verrou d'épuisement conservé après la migration ; l'ancien suivi ne peut plus repartir de zéro |

### 5. Points de contrôle : indépendance et fraîcheur (amendement du 2026-12-06)

**Une signature valide ne prouve pas la fraîcheur.** Un ancien point de contrôle authentique reste valide : celui qui
restaure la base, son journal local et un ancien dépôt local ensemble passe la vérification de signature. Ce qui fait
foi (`storage.checkpoints.assess_freshness`, `storage.db.backup.verify_database`) :

- un dépôt **indépendant** au moins (`offsite`) : hors du poste, ou sur un support que le poste ne peut ni réécrire ni
  restaurer ; il garde les points de contrôle les plus récents et refuse tout recul, même signé avec la clé du poste ;
- sa **fraîcheur** : son point de contrôle le plus récent a moins de `max_age_hours` (26 h,
  `config/storage/checkpoints.yaml`), selon l'horloge contrôlée ; un point de contrôle daté dans le futur ne compte
  pas ;
- la **non-régression** : aucun flux n'est plus court que son point de contrôle ; un flux ou une migration connus d'un
  dépôt mais absents de la base sont des anomalies (base restaurée d'avant leur création).

La fenêtre de vulnérabilité est bornée par `max_age_hours` et par la publication à chaque événement critique.

**Clé de signature** : clé `ckpt-` propre aux points de contrôle, domaine de signature `traderia.checkpoint.v1`,
privée dans le coffre du compte de service, publique dans `config/keys/checkpoint/` ; elle est refusée si ses octets
publics égalent ceux d'une clé du propriétaire ou de la porte statistique (`ensure_distinct_keys`), et le chargeur des
documents signés refuse toute clé `ckpt-`. Emplacements, fréquence, vérification au démarrage et à la restauration,
rotation et reprise après incident : `docs/runbook/points-de-controle.md`.

### 6. Anomalie d'intégrité : blocage des nouvelles prises de risque

`IntegrityReport.allows_new_risk` est faux au moindre problème : chaîne, contrat, preuve de migration, point de
contrôle, fraîcheur. Le Risk Engine (jalon 1.6) refuse toute intention qui ouvre ou augmente un risque tant que la
dernière vérification d'intégrité n'est pas propre et fraîche ; seules les réductions de risque et les fermetures
restent permises. La levée est une décision du propriétaire, après correction ; aucune anomalie n'est corrigée
automatiquement.

## Conséquences

- Au jalon 1.2, les modules `control.registry` et `control.global_budget` gardent leurs règles. Seul le stockage
  change : leur interface devient un port, mis en œuvre sur fichier (1.1) et sur PostgreSQL (1.2). Les mêmes tests
  sont rejoués sur les deux.
- La CLI d'import refuse un fichier dont la chaîne, l'ancre ou un point de contrôle fourni est invalide ; elle exige
  une clé de point de contrôle et un dépôt, et refuse une seconde migration du même flux.
- Les services (jalons 1.6 à 1.10) n'ont plus de chemin de registre fichier : `open_source_of_truth` seulement.
- Le schéma `0001` gagne `tia.chain_migrations` (avant la fusion du jalon 1.2 ; aucune base de service n'existait).

## Alternatives écartées

- **Double écriture fichier et PostgreSQL** : deux sources concurrentes, et des écarts sans arbitre.
- **Chaîne signée ligne par ligne** : la clé serait sur le même poste que le journal, donc sans gain contre un
  administrateur local. Seuls les points de contrôle sortis du poste sont signés.
