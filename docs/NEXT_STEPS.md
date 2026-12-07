# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-07 (PR n°15 fusionnée, PR n°16 en revue, chantier 3 autorisé, chantier 4 préparé).
Les étapes propres à chaque chantier sont dans `docs/chantiers/etat-chantier-N.md`.

## Point d'arrêt en cours : PR n°16 (jalon 2.2), application de `0002`, jalons 1.4 B et 3.1

- PR n°15 fusionnée (`db2154f`) : contrats v2, ADR 0036, type d'environnement dans le noyau. `main` vérifiée par la
  coordination : 1057 réussis, 1 ignoré. Worktree du chantier 4 réaligné ; ceux des chantiers 1 à 3 sont
  synchronisés par leurs sessions (travail local en cours).
- **Chantier 2, PR n°16** : rebase sur `main` ; correction du format (bloc Python de `docs/lab/interface-lot3.md`) ;
  une seule ligne ajoutée au garde `XM_DEMO` (`unit/test_lab_exposures.py`) ; chemin d'écriture `tia_ops` qui
  vérifie la signature (`open_envelope`) avant écriture, lecteur vérifié des statuts et tests d'enveloppe mal signée
  (ADR 0036 point 6), dans la PR ou dans une PR de suite fusionnée avant tout enregistrement d'une décision et avant
  le jalon 1.6. La coordination vérifie le diff du garde et la nouvelle CI ; **le propriétaire fusionne**.
- **Après la fusion de la PR n°16 (coordination)** :
  1. chaîne Alembic : une tête, `0001` → `0002`, base en `0001` ;
  2. sauvegarde vérifiée de `traderia_dev` (`traderia db backup` puis vérification de restauration) ;
  3. `alembic upgrade 0002` ;
  4. contrôles : tables, déclencheurs, droits par rôle, contraintes, aucune ligne inattendue ;
  5. `traderia lab declare research/declarations/cadrage-ftmo.yaml` (`--dry-run` d'abord), contrôle des
     équivalences et des expositions `DECLARED`.
- **Chantier 1** : partie B du 1.4 débloquée (traductions v2, provenance tirée du port, garde d'environnement,
  proposition de reçu de provenance relue par la coordination). Aucune connexion au compte de démo A avant
  l'installation de MT5 et votre accord. Aucun service opérationnel avant la `0003` et le reçu.
- **Chantier 3** : jalon 3.1 autorisé ; ADR 0037 ; revue indépendante des changements transversaux par la
  coordination avant la PR.
- **Chantier 4** : lancement préparé (`etat-chantier-4.md`, « Conditions de lancement ») ; vous ouvrez la session
  quand vous le souhaitez ; elle présente d'abord son plan du 4.1.
- **Coordination ensuite** : migration `0003` (après `0002` appliquée) ; contrôle d'interface dans la CI quand le
  squelette du chantier 4 existe.
- **Ressources** : une seule suite complète PostgreSQL à la fois, réservée auprès de la coordination ; au moins
  1,5 Go libres (8,5 Go libres le 2026-12-07) ; serveur Vite du chantier 4 hors des suites lourdes si la mémoire
  baisse.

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

- Passerelle de modèles (chantier 3) : appels des API REST officielles par `httpx` injecté, sans les SDK des
  fournisseurs (aucune lecture implicite des clés dans l'environnement, aucune reprise cachée qui fausserait budgets
  et compteurs ; `httpx` déjà épinglé). Recommandé par la coordination ; à valider. Aucun appel payant d'ici là.
- Réserve locale de budget de requêtes pour les seules commandes réduisant le risque quand la base est
  indisponible (chantier 1) : règle de contrôle ; décision recommandée au jalon 1.6, avec le mode dégradé de la
  chaîne d'ordres. D'ici là, budget indisponible = aucun appel.
- Précision de l'ADR 0034 § 4 (avec le plan du jalon 2.3) : la règle « une entrée `SIMULATED` ne conclut pas » vise
  les données de marché simulées, pas l'exécution simulée propre à tout backtest ; les intentions d'un backtest
  sont `SIMULATED` et n'entrent jamais dans les provenances d'un résultat.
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
