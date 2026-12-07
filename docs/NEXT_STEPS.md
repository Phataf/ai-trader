# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-07 (PR n°15 fusionnée, PR n°16 en revue, chantier 3 autorisé, chantier 4 préparé).
Les étapes propres à chaque chantier sont dans `docs/chantiers/etat-chantier-N.md`.

## Point d'arrêt en cours : PR n°19 (jalon 3.1), migration `0003`, plans des jalons 1.5, 2.3 et 3.2

- **Fait le 2026-12-07** : PR n°16, n°17 et n°18 fusionnées (`main` = `f0f460a`, CI verte). `0002` appliquée à
  `traderia_dev` : chaîne Alembic vérifiée (une tête, `0001` → `0002`), sauvegarde
  `D:\TraderIA-Sauvegardes\pg\traderia_dev-20261207T095456Z` restaurée dans `traderia_restore_20261207` et comparée
  (révision, 44 tables, 74 déclencheurs, contenu de `tia.queue_acl` identiques), puis contrôles : 16 tables `lab`,
  déclencheur `a0_recorded_at` en tête sur chacune, droits conformes à `roles.py` (`tia_agent` : 3 tables en lecture ;
  `tia_ops` : 2 en insertion), aucune ligne inattendue, mise à jour et suppression refusées. Déclarations FTMO
  (`--dry-run` puis application) : 3 équivalences, 2 expositions `DECLARED` ; relance sans effet.
  `traderia db verify` sur la base restaurée : fraîcheur non prouvée faute de dépôt indépendant (attendu tant que
  les points de contrôle du jalon 1.10 n'existent pas).
- **PR n°19 (chantier 3, jalon 3.1)** : revue transversale faite (`FROZEN_V1` 75, `DRAFT_V0` 16, sans
  intersection) ; la coordination vérifie les quatre contrôles sur le dernier commit ; **le propriétaire fusionne**.
- **Coordination** : migration `0003` (type d'environnement, déclencheurs de provenance, lecture de `data_origin` dans
  le contenu des 17 tables qui n'ont pas de colonne, lignes de coûts admises quel que soit le régime) ; puis
  vérification des statuts dans le noyau (`traderia.core.status_journal`, `StatusJournalPort`, drapeau d'intégrité
  dégradée, ADR 0036 point 9) avant le jalon 1.6.
- **Chantier 1** : plan du 1.5 (collecte) présenté au propriétaire ; `0004` écrite après `0003` selon le schéma revu ;
  correctif du magasin Parquet (conflits signalés) dans la PR du 1.5.
- **Chantier 2** : jalon 2.3 (moteur de backtest) validé ; règle PostgreSQL de visibilité après validation de la
  transaction et test de transaction concurrente, conception soumise à la coordination.
- **Chantier 3** : après la fusion du 3.1, cadrage du 3.2 (sources) présenté avant implémentation ; `0005` après
  `0004`, schéma soumis avant écriture ; aucun appel payant.
- **Chantier 4** : démarrage quand les ressources le permettent (`etat-chantier-4.md`).
- **Ressources** : une seule suite complète PostgreSQL à la fois, réservée auprès de la coordination. **Disque `D:`
  plein** (99 Mo libres) : à traiter par le propriétaire avant toute donnée de marché ou sauvegarde volumineuse.

## Actions du propriétaire, avec accompagnement (n'empêchent pas les développements indépendants)

### 1. S2 — diagnostic élevé, en lecture seule

Console PowerShell **élevée** (« Exécuter en tant qu'administrateur »), depuis le dépôt :

```powershell
$t = Get-ScheduledTask -TaskPath '\TraderIA\' -ErrorAction SilentlyContinue; if ($t) { $t | ForEach-Object { $i = $_ | Get-ScheduledTaskInfo; "{0} | {1} | {2} | {3} | dernier lancement {4} | résultat {5}" -f $_.TaskName, $_.State, $_.Principal.UserId, $_.Principal.LogonType, $i.LastRunTime, $i.LastTaskResult } } else { 'AUCUNE TACHE \TraderIA\' } | Out-File "$env:TEMP\s2-diag.txt" -Encoding utf8; Get-Content "$env:TEMP\s2-diag.txt"
```

Le résultat est écrit dans `%TEMP%\s2-diag.txt`, que la coordination lit. Suite :
- **tâche présente** (attendu, compte `traderia-s2`, connexion `Password`) : aucune ressource recréée ; reprendre à
  l'étape 2 du runbook, `.\ops\s2\s2.ps1 -Step OwnerPhase -Phase write -Apply` (console normale suffisante), puis
  `-Step Run -Phase write -Apply` (console élevée), et ainsi de suite (`docs/runbook/experiences-s1-s3.md`) ;
- **tâche absente** : `-Step Cleanup -Apply` puis `-Step Setup -Apply` (seul cas où les ressources sont recréées).

### 2. Clé `owner-2026` — vérification, sauvegarde, restauration

Empreinte attendue (clé publique du dépôt) :
`a824a95e0d96b1c816363e7cbce857f2759b8ee1dd14cce9dbc5f4f320064c13`.

1. Vérification (console normale ; la phrase de passe est demandée par la commande, saisie masquée) :
   `uv run traderia keys check --key C:\TraderIA-Secure\owner-2026.key.pem --public config\keys\owner-2026.pub`
   → « Correspondance vérifiée » et l'empreinte ci-dessus, à recopier sur papier.
2. Deux clés USB dédiées, chiffrées par BitLocker To Go (clic droit sur le lecteur, « Activer BitLocker », mot de
   passe différent de la phrase de passe), copie de `owner-2026.key.pem` sur chacune, rangement en deux lieux.
3. Restauration à blanc depuis chaque clé : copier le fichier dans un dossier temporaire **hors de tout dépôt**,
   relancer `keys check` sur cette copie, comparer l'empreinte au papier, puis effacer la copie temporaire.
4. Dites simplement « clé vérifiée et sauvegardée » à la coordination : aucune valeur à transmettre. La preuve
   attendue est la sortie de `keys check` (empreinte seulement), jamais la clé ni la phrase de passe.

### 3. MetaTrader 5, MetaEditor et compte de démo A

Procédure : `docs/runbook/install-poste-dev.md` §1. Rien n'est installé au 2026-12-07 (`C:\TraderIA` absent,
aucun dossier MetaTrader dans `Program Files`, `config/demo/accounts.yaml` absent).
1. Téléchargez l'installateur MT5 depuis le site officiel de XM (adresse tapée vous-même), dans `Téléchargements`.
2. La coordination vérifie sa signature (`Get-AuthenticodeSignature`, lecture seule) avant toute exécution.
3. Vous installez dans `C:\TraderIA\terminals\xm-demo-a`, lancez le terminal avec `/portable`, ouvrez le compte de
   **démo** A (USD si possible), vous connectez dans le terminal ; trading algorithmique désactivé.
4. La coordination fait la validation en lecture seule (§1.6) et consigne build, serveur, type de compte dans
   `xm-facts.md` ; le mot de passe va au coffre par vous (`traderia vault set`) au jalon 1.4.
5. Les caractéristiques réelles des instruments et du compte sont relevées ensuite par le chantier 1 (jalons 1.4 et
   1.5, V1 en lecture seule), jamais par une opération réelle.

### 4. Autres décisions en attente

- Mode dégradé de la chaîne d'ordres (base indisponible) : à étudier aux jalons 1.6 et 1.7, limité aux opérations
  dont la réduction du risque est démontrable ; d'ici là, budget indisponible = aucun appel.
- Base de restauration `traderia_restore_20261207` : à conserver ou à supprimer, sur votre décision.
- Disque `D:` plein : choix du support des sauvegardes et des données de marché.
- Stockage distant immuable du VPS : orientation validée ; fournisseur choisi après comparaison des tarifs, de la
  rétention, des garanties d'intégrité et des coûts d'exploitation, avant le jalon 1.10 ; aucun abonnement.
- Visibilité du dépôt : passage en privé après vérification de GitHub Pro.

## Coordination (session principale)

- Ne pas implémenter les jalons attribués aux chantiers ; tenir l'avancement, les interfaces, les migrations (registre
  `COORDINATION.md` §4), les dépendances (une PR de dépendance à la fois), les conflits et l'intégration.
- Après chaque fusion : CI de `main`, signal de rebase aux worktrees, report dans `PROGRESS`, `NEXT_STEPS`,
  `CHANGELOG`.
- Chantier 3 ouvert le 2026-12-07 ; arbitrages et dix points : `docs/chantiers/COORDINATION.md` §5 bis. Relire
  l'ADR de gel de `models` (3.1) et le contrat d'import de la passerelle.
- Migration `0003` (type d'environnement, déclencheurs) après la PR des contrats v2 ; application après `0002`.
- Avant tout mode réel : réévaluer le seuil de fraîcheur de 26 heures.

## Ensuite

Priorité aux preuves concrètes : connexion XM en démo, collecte, AI Research Lab, Market Intelligence Engine, AI
Trader autonome, interface. Le mode réel reste intégralement verrouillé.
