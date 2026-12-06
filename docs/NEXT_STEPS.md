# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-06 (revue des premiers travaux des chantiers 1 et 2).
Les étapes propres à chaque chantier sont dans `docs/chantiers/etat-chantier-N.md`.

## Point d'arrêt en cours : intégration de 1.3 et des contrats du laboratoire

- PR n°9 fusionnée (`080f196`) ; CI de `main` verte.
- **Propriétaire** : accepter ou amender les ADR **0034** (provenance stricte, contrats v2, migration `0003`) et
  **0035** (gel des contrats `lab`), proposées dans la PR de coordination `coord/integration-1.3-lab` ; fusionner
  cette PR, puis les PR de jalon dans l'ordre ci-dessous.
- **Chantier 1** : PR 1.3 ouverte (n°11) ; `Timeframe` unique dans `core/contracts/market.py`, `operational_origin`
  dans `core/provenance.py`. Après fusion : jalon 1.4 sur `lot1/jalon-1.4`, arrêt avant toute connexion à un compte.
- **Chantier 2** : ajustements ADR 0035 (`RegimeState` : portée, `valid_until`, `model_trained_until`, confiance
  obligatoire, motif ; `KnowledgeEntry.evidence_data_until` ; provenance la plus faible), rebase après 1.3, PR 2.1.
- **Ordre d'intégration** : PR 1.3, puis PR 2.1 rebasée, puis contrats v2 et migration `0003` (coordination, après
  acceptation de l'ADR 0034 et fusion de `0002`). Après chaque fusion : CI de `main`, rebase des worktrees, contrôles
  intégrés ; les comptes de tests des chantiers ne valent couverture intégrée qu'une fois vérifiés sur `main`.
- **Ressources** : une seule suite complète PostgreSQL à la fois ; au moins 1,5 Go libres avant un travail lourd ;
  chantier 3 démarré seulement après vérification ; aucun processus utilisateur fermé sans accord.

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
4. Dites simplement « clé vérifiée et sauvegardée » à la coordination : aucune valeur à transmettre.

### 3. MetaTrader 5, MetaEditor et compte de démo A

Procédure : `docs/runbook/install-poste-dev.md` §1. Rien n'est installé aujourd'hui (`C:\TraderIA` absent).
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
- Ouverture du chantier 3 : quand 2.2 est fusionné ou que la mémoire libre en charge le permet ; chantier 4 ensuite.
  Interfaces du chantier 3 stabilisables dès maintenant : `docs/chantiers/COORDINATION.md` §5 bis.
- Après fusion des PR 1.3 et 2.1 : `docs/contracts/README.md` (section Laboratoire, comptes vérifiés sur `main`).
- Avant tout mode réel : réévaluer le seuil de fraîcheur de 26 heures.

## Ensuite

Priorité aux preuves concrètes : connexion XM en démo, collecte, AI Research Lab, Market Intelligence Engine, AI
Trader autonome, interface. Le mode réel reste intégralement verrouillé.
