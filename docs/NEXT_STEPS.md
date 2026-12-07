# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-07 (PR n°12 à 14 fusionnées, contrats v2, lancement du chantier 3).
Les étapes propres à chaque chantier sont dans `docs/chantiers/etat-chantier-N.md`.

## Point d'arrêt en cours : PR des contrats v2, jalon 1.4 partie B, jalon 2.2, jalon 3.1

- PR n°12, n°13 et n°14 fusionnées par le propriétaire le 2026-12-07. Sur `main` (`b9027c5`) : CI verte, contrôles
  intégrés vérifiés par la coordination (980 réussis, 1 ignoré). Les quatre worktrees sont sur `b9027c5`.
- **Coordination** : PR `coord/contrats-v2`. Elle contient :
  - les sept contrats en v2, avec `SIMULATED` admis en démo (ADR 0034) ;
  - `StrategyStatusDecision` et `status_change_refusals` (ADR 0036) ;
  - la vérification en lecture seule des documents archivés (`verify_archived_envelope`) ;
  - le garde des étiquettes `XM_DEMO` dans les tests et les fabriques passées en `SIMULATED` ;
  - la table de compatibilité (`docs/contracts/README.md`) ;
  - l'ADR 0035 amendée (§ 2.7) ;
  - l'ordre des migrations et les arbitrages du chantier 3 (`COORDINATION.md` § 4 et § 5 bis).

  Ensuite : migration `0003` (écrite dès maintenant sur bases jetables, `down_revision = "0002"`).
- **Propriétaire** : fusionner la PR des contrats v2 quand ses quatre contrôles sont verts. Elle débloque la partie B
  du jalon 1.4.
- **Chantier 1** : partie B du 1.4 (traductions vers les contrats, provenance tirée du port) après la fusion des
  contrats v2. Arrêt avant la première connexion au compte de démo A (accord du propriétaire, terminal installé).
- **Chantier 2** : jalon 2.2 sur `lot2/jalon-2.2`.
  - Journal global des expositions et équivalences d'instruments, revus par la coordination : clé de nom retirée des
    correspondances automatiques.
  - Registre des statuts avec décisions signées (ADR 0036).
  - Avis « source abandonnée » dans `research/sim_v2` et `sim_v3`.
  - Migration `0002`, sans ligne de données.
- **Chantier 3** : jalon 3.1 (contrats `models` et `CostEntry` gelés par ADR, passerelle avec fournisseurs factices,
  budgets, contrat d'import de la passerelle et des sources). Arbitrages : `COORDINATION.md` § 5 bis. Aucun
  abonnement ni service payant sans accord du propriétaire.
- **Chantier 4** : engagé progressivement ; prompt avec les trois outils de conception (§1 bis).
- **Après la fusion de la PR 2.2** : sauvegarde vérifiée de `traderia_dev`, `alembic upgrade 0002`, contrôle, puis
  expositions `DECLARED` des études de cadrage par l'outil du registre (coordination). `0003` ensuite seulement.
- **Ressources** :
  - développement : tests ciblés et `pytest -m "not demo and not integration"` ;
  - une seule suite complète PostgreSQL à la fois, avec au moins 1,5 Go libres (2026-12-07 : 3,2 Go libres) ;
  - aucun processus utilisateur fermé sans accord.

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
