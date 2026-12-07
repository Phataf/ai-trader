# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-07 en fin de journée (PR n°19 à n°21
fusionnées, `0003` appliquée en `OPERATIONAL`, MT5 et comptes de démo A, B et C).
Les étapes propres à chaque chantier sont dans `docs/chantiers/etat-chantier-N.md`.

## Point d'arrêt en cours : première connexion Python en lecture seule au compte A

Prérequis, dans l'ordre (aucune connexion avant le feu vert explicite de la coordination au chantier 1) :

1. **Propriétaire** : désactiver les serveurs MCP internes (§3 ci-dessous). La coordination vérifie qu'aucun
   processus n'écoute sur `127.0.0.1:22345` ni `22346` ; la garde du chantier 1 fait échouer tout test de démo sinon.
2. **Propriétaire** : mot de passe investisseur du compte A (de préférence) saisi au coffre sous `xm-demo-a.password`
   et `config/demo/accounts.yaml` rempli (§3). La coordination lance `traderia config check` sans afficher le numéro.
3. **Chantier 1** : exécution de `tests/demo/test_mt5_readonly.py` seul (compte, terminal, liste des symboles,
   50 caractéristiques, un dernier prix), sans `order_check` ni `order_send` ; puis, sur un second feu vert, le
   script de relevé (caractéristiques des symboles pilotes, tailles minimales et de contrat, écarts, swaps, modes
   d'exécution, marge et stop-out, profondeur des historiques par sondages d'une barre, horodatages) ; aucune
   collecte volumineuse. Les séances de cotation ne sont pas exposées par le paquet Python (H-SYM-01).
4. **Coordination** : résultats consignés dans `xm-facts.md` ; comparaison des comptes A, B et C (A Ultra Low
   Standard, B et C Standard : écarts, commissions, tailles de contrat, symboles et suffixes, levier compte par compte)
   puis proposition d'une configuration homogène avant toute campagne de comparaison contrôlée.

## En cours dans les chantiers

- **Chantier 1** : jalon 1.5 (collecte) sur `FakeBroker` et bases `SIMULATION` ; marqueur d'environnement des racines
  Parquet, garde d'espace disque, drapeau `portable`, garde des ports MCP ; `0004` en développement contre `0003`.
- **Chantier 2** : jalon 2.3 (backtest) ; `0006` (barrière de validation, preuve de visibilité effective, tests (a) à
  (l)) ; créneau PostgreSQL accordé.
- **Chantier 3** : jalon 3.2 (sources financières, ADR 0038) ; `0005` à écrire selon la revue de la coordination
  (plafonds en ajout seul, plafonds à 0 tant que les appels payants sont interdits, exemption explicite de
  `tia.model_calls`) ; `0007` (sources en quarantaine) demandée ; aucun appel payant.
- **Chantier 4** : jalon 4.1 ; captures de l'interface ; contrôle CI dédié à l'interface à préparer avec la
  coordination, sans retirer ni affaiblir les quatre contrôles requis.
- **Coordination** : vérification des statuts dans le noyau (`traderia.core.status_journal`, `StatusJournalPort`,
  intégrité dégradée, ADR 0036 point 9) avant le jalon 1.6 ; revue des PR 1.5, 2.3, 3.2 et 4.1 ; application des
  migrations suivantes à `traderia_dev` après fusion, dans l'ordre réel, avec la même procédure que `0003`.
- **Ressources** : une seule suite PostgreSQL complète à la fois, réservée auprès de la coordination ; D: 245 Go
  libres, C: 223 Go ; plancher d'espace avant toute écriture volumineuse et toute sauvegarde.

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

### 3. MetaTrader 5 : MCP, coffre-fort et configuration du compte A

État constaté le 2026-12-07 : installateur générique MetaQuotes dans `C:\Program Files\MetaTrader 5` (build 6380,
signature MetaQuotes valide), données dans `%APPDATA%` (pas en mode portable), compte A connecté sur
`XMGlobal-MT5 9` en couverture. Installation conservée jusqu'à la validation de l'instance portable dédiée.

1. **Serveurs MCP internes** (méthode officielle, aide MetaTrader 5 « MCP and AI → Configuration ») :
   - terminal : « Outils > Options », onglet « MCP », décocher « Enable internal server » ;
   - MetaEditor : même chemin, même case ;
   - onglet « AI Assistant » : « Trading » sur la valeur qui interdit toute opération, « Web » bloqué, opérations
     shell dangereuses désactivées ;
   - redémarrer le terminal, puis prévenir la coordination, qui vérifie les ports.
2. **Mot de passe investisseur** (lecture seule imposée par le serveur) : s'il n'existe pas, il se définit dans le
   terminal (« Outils > Options », onglet « Serveur », « Changer » le mot de passe, case « investisseur ») ; c'est
   un changement de paramètre du compte que vous faites vous-même.
3. **Coffre-fort** (saisie masquée, depuis le dépôt) :
   `uv run traderia vault set xm-demo-a.password`
4. **Configuration** : copier `config/demo/accounts.example.yaml` en `config/demo/accounts.yaml` (ignoré par git,
   jamais commité) et, pour `xm-demo-a` seulement : `login` (numéro du compte), `server: "XMGlobal-MT5 9"`,
   `terminal_path: 'C:\Program Files\MetaTrader 5\terminal64.exe'`, `portable: false`,
   `account_type: ULTRA_LOW_STANDARD`, `expected_currency: USD`, `expected_leverage` égal au levier affiché par le
   terminal pour ce compte (survoler le compte dans le « Navigateur » ; l'espace XM affiche 1:100). Un écart donne un
   refus sûr, corrigé ensuite.
5. Dites « MCP désactivé, coffre et configuration prêts » : aucune valeur à transmettre.

Plus tard (après la validation du compte A) : instance portable `C:\TraderIA\terminals\xm-demo-a` (puis `-b`, `-c`),
lancée avec `/portable`, un seul terminal à la fois sur le poste.

### 4. Autres décisions en attente

- Mode dégradé de la chaîne d'ordres (base indisponible) : à étudier aux jalons 1.6 et 1.7, limité aux opérations
  dont la réduction du risque est démontrable ; d'ici là, budget indisponible = aucun appel.
- Bases de restauration `traderia_restore_20261207` et `traderia_restore_pre0003` : conservées pour l'instant.
- `D:\Téléchargements\Telegram Desktop` (93 Go, grossit encore) : limiter le téléchargement automatique dans
  Telegram si vous le souhaitez ; archivage éventuel de `torrent` (153 Go) ou `FILMS EGNONTCHE` (315 Go) sur un
  support externe : votre décision, rien n'est touché.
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
- Migrations : règle de numérotation et ordre d'application au § 4 de `COORDINATION.md`.
- Avant tout mode réel : réévaluer le seuil de fraîcheur de 26 heures.

## Ensuite

Priorité aux preuves concrètes : connexion XM en démo, collecte, AI Research Lab, Market Intelligence Engine, AI
Trader autonome, interface. Le mode réel reste intégralement verrouillé.
