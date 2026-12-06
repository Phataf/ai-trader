# Points de contrôle signés : conservation, clé, fréquence, vérification, rotation, reprise

Référence : ADR 0033 (§2, §4, §5, §6). Code : `traderia.storage.checkpoints`, `traderia.storage.db.backup`,
`traderia.storage.db.truth`. Commandes : `traderia db ckpt-keygen | checkpoint | verify | import-chain`.

Ce qu'un point de contrôle prouve : « tel flux avait au moins tant d'enregistrements, et le dernier avait cette
empreinte, à telle date ». Ce qu'il ne prouve pas seul : qu'il est **récent**. Une signature valide n'est jamais une
preuve de fraîcheur ; la fraîcheur vient d'un dépôt indépendant récent (§4).

## 1. Où sont conservés les points de contrôle

| Dépôt | Option | Rôle | Exigence |
| --- | --- | --- | --- |
| Dépôt local | `--sink <dossier>` | Rapide, consulté à chaque vérification | Hors de tout dépôt git ; ne recouvre jamais un répertoire contrôlé (base, données, coffre) ; autre volume de préférence |
| **Dépôt indépendant (référence)** | `--offsite-sink <dossier>` | Fait foi pour la fraîcheur et contre une restauration complète du poste | Hors de portée du poste qui écrit la base : support amovible conservé à part, partage d'un autre ordinateur sans droit de suppression, stockage distant en ajout seul. Au moins un (`min_offsite_sinks`) |

Chaque dépôt est un journal chaîné par flux (`<flux>.checkpoints.jsonl`) qui **refuse tout recul**, même signé avec
la bonne clé. Flux publiés : `pg:<table>:<flux>` (registres, budget, audit, journal des points de contrôle),
`ledger:<compte>:<mandat>` (registres comptables), `migration:<table>:<flux>` (preuves de migration du 1.1).

Sur le poste de développement : un dossier sur une clé USB ou un disque externe, branché pour la publication puis
rangé, déclaré `--offsite-sink`. Sur le VPS (jalon 1.10) : un stockage hors du VPS, en ajout seul ; le point de
contrôle du jour figure aussi dans le rapport quotidien au propriétaire (Telegram ou courriel), copie qu'aucun
attaquant du VPS ne peut retirer.

## 2. Protection de la clé de signature

- Clé Ed25519 `ckpt-AAAA-MM` propre aux points de contrôle, domaine `traderia.checkpoint.v1`.
- Privée : coffre-fort du compte de service (`ckpt.<key_id>`, DPAPI ou Gestionnaire d'identification), jamais
  affichée, jamais dans git, les journaux, la base ou un dépôt de points de contrôle.
- Publique : `config/keys/checkpoint/<key_id>.pub`.
- **Distincte** de la clé du propriétaire (`owner-*`) et de la clé de la porte statistique (`gate-*`) : refusée si
  ses octets publics égalent l'une d'elles (`ckpt-keygen`, `checkpoint`, `verify`, `import-chain`) ; le chargeur des
  documents signés refuse toute clé `ckpt-`, et le chargeur des points de contrôle toute autre clé.
- Limite assumée : la clé est sur le poste du service ; celui qui la détient peut signer de **nouveaux** points de
  contrôle, jamais faire reculer un dépôt indépendant ni modifier ce qui en est sorti.

Création, une fois (le propriétaire lance la commande ; rien n'est affiché) :

```powershell
uv run traderia db ckpt-keygen --key-id ckpt-2026-12
```

## 3. Fréquence de création

- **Chaque jour** (tâche planifiée au jalon 1.10) ;
- **à chaque événement critique** : enregistrement d'un mandat ou d'un budget global, verrou d'épuisement du budget,
  arrêt d'urgence, réarmement, migration d'un registre (automatique dans `import-chain`), avant et après une
  sauvegarde ou une restauration ;
- avant un arrêt prolongé du poste.

```powershell
uv run traderia db checkpoint --key-id ckpt-2026-12 --sink D:\TraderIA-Points --offsite-sink E:\TraderIA-Points
```

## 4. Détection d'un point de contrôle ancien ou absent

`traderia db verify` (et, au jalon 1.9, chaque service au démarrage) applique `config/storage/checkpoints.yaml` :

| Constat | Message | Effet |
| --- | --- | --- |
| Aucun dépôt indépendant consulté | « dépôt(s) indépendant(s) … fraîcheur non prouvée » | Échec (code 2) |
| Dépôt indépendant vide ou absent | « aucun point de contrôle » | Échec |
| Dernier point de contrôle de plus de `max_age_hours` (26 h) | « dépôt ancien ou restauré » | Échec |
| Point de contrôle daté dans le futur (au-delà de 5 min) | « daté dans le futur » | Échec |
| Signature invalide ou clé inconnue | « signature invalide » | Échec, le point de contrôle ne compte pas |
| Flux plus court que son point de contrôle, ou réécrit | « plus court », « empreinte » | Échec : base restaurée ou altérée |
| Flux ou migration connus d'un dépôt, absents de la base | « absente de PostgreSQL » | Échec : base d'avant leur création |

Tout échec interdit les nouvelles prises de risque (`IntegrityReport.allows_new_risk`, règle du Risk Engine au jalon
1.6) ; les réductions et fermetures restent permises.

## 5. Vérification au démarrage et à la restauration

Démarrage d'un service (jalon 1.9) : vérification complète, fraîcheur comprise, avant d'accepter la moindre
intention ; registres ouverts par `open_source_of_truth` (aucun repli vers un fichier, PostgreSQL indisponible =
pas de démarrage).

Restauration (`docs/runbook/postgresql.md` §7) : la base restaurée est vérifiée **contre les dépôts, indépendant
compris** :

```powershell
uv run traderia db verify --database traderia_restore_20261207 --manifest <manifeste> --sink D:\TraderIA-Points --offsite-sink E:\TraderIA-Points
```

Si un dépôt connaît un état plus récent que la base restaurée, la sauvegarde est antérieure : ne pas basculer.

## 6. Rotation de la clé

1. Créer la nouvelle clé : `uv run traderia db ckpt-keygen --key-id ckpt-2027-06`.
2. Valider `config/keys/checkpoint/ckpt-2027-06.pub` par une PR (le propriétaire fusionne).
3. Publier immédiatement avec la nouvelle clé (`checkpoint --key-id ckpt-2027-06 …`) : les dépôts gardent leur
   chaîne, seule la signature des nouveaux points de contrôle change.
4. Garder l'ancienne clé publique tant que des points de contrôle signés par elle restent les derniers d'un dépôt
   (la vérification les reconnaît par `key_id`).
5. Clé compromise : publier aussitôt avec une nouvelle clé, retirer l'ancienne clé publique par une PR, vérifier ;
   tout point de contrôle signé par l'ancienne clé après la date de compromission est suspect.
6. La clé privée retirée est supprimée du coffre par le propriétaire (`traderia vault`), jamais copiée.

## 7. Reprise après incident

| Incident | Conduite |
| --- | --- |
| `verify` échoue sur la fraîcheur seule | Brancher le dépôt indépendant, publier, revérifier ; ne rien reprendre avant |
| Flux plus court qu'un dépôt (base restaurée ou ramenée en arrière) | Arrêt des entrées ; chercher une sauvegarde au moins aussi récente que le dépôt (`restore` dans une base neuve, `verify`) ; sinon reconstituer et décider avec le propriétaire. Jamais de remise à zéro d'un budget ou d'un registre |
| Migration attestée absente de PostgreSQL | Base d'avant la migration : restaurer une sauvegarde postérieure à la migration ; ne jamais réimporter un fichier différent de celui attesté |
| Ancien registre fichier réapparu | Ne rien faire du fichier (il n'est jamais lu) ; chercher l'origine ; le conserver pour l'audit |
| Dépôt indépendant perdu | Créer un nouveau dépôt, publier, documenter la perte ; la protection ne vaut qu'à partir de cette date |
| Dépôt altéré (chaîne cassée) | Le dépôt est refusé ; utiliser les autres, en créer un nouveau, conserver l'ancien pour l'audit |

Toute levée de blocage est une décision du propriétaire, consignée dans l'audit.
