# Prochaines étapes

Lu après `docs/PROGRESS.md` en début de session. Mis à jour le 2026-12-08 vers 12:50 UTC (PR n°30
à n°33 et n°35 fusionnées, `0008` appliquée ; compte A toujours bloqué).
Les étapes propres à chaque chantier sont dans `docs/chantiers/etat-chantier-N.md`.

## Point d'arrêt en cours : première lecture bornée du compte A (priorité absolue)

Constat du 2026-12-08 à 12:45 UTC : serveur MCP du terminal à l'écoute sur `127.0.0.1:22346` ; `assistant.ini`
avec `Enable=1` pour le terminal et MetaEditor ; `config/demo/accounts.yaml` absent ; entrée `xm-demo-a.password`
présente au coffre (nature et validité non prouvées) ; `traderia config check` valide (sans fichier de comptes).

### Procédure du propriétaire (sur le poste, sans transmettre aucune valeur)

1. **MetaTrader 5** (`C:\Program Files\MetaTrader 5\terminal64.exe`) :
   - « Outils > Options », onglet « MCP » : décocher « Enable internal server » ; valider ;
   - même fenêtre, onglet « AI Assistant » : « Trading » sur la valeur qui interdit toute opération, « Web » bloqué,
     opérations shell désactivées ; valider ;
   - barre d'outils : bouton « Algo Trading » désactivé (icône sans le triangle vert) ;
   - « Fichier > Quitter », puis relancer le terminal et vérifier qu'il est relié au serveur `XMGlobal-MT5 9`.
2. **MetaEditor** (bouton « IDE » du terminal ou `metaeditor64.exe`) : « Outils > Options », onglet « MCP »,
   décocher « Enable internal server » ; valider ; fermer MetaEditor.
3. **Levier** : dans le terminal, « Navigateur > Comptes », survoler le compte A ; relever le levier affiché (l'espace
   XM indique 1:100). Ne rien modifier.
4. **Mot de passe investisseur** : si XM vous l'a fourni à l'ouverture, l'utiliser ; sinon, dans le terminal,
   « Outils > Options », onglet « Serveur », « Changer », cocher le mot de passe investisseur (lecture seule) et le
   définir. Puis, depuis le dépôt, ressaisir l'entrée du coffre (saisie masquée, deux fois) :
   `uv run traderia vault set xm-demo-a.password`
5. **Configuration** : `Copy-Item config\demo\accounts.example.yaml config\demo\accounts.yaml`, puis dans le bloc
   `xm-demo-a` seulement : `login` (numéro du compte A), `server: "XMGlobal-MT5 9"`,
   `terminal_path: 'C:\Program Files\MetaTrader 5\terminal64.exe'`, `portable: false`,
   `account_type: ULTRA_LOW_STANDARD`, `expected_currency: USD`, `expected_leverage` = levier relevé au point 3 (100 si
   le terminal affiche 1:100). Les autres blocs restent à `login: 0`.
6. Dire à la coordination « MCP, Algo Trading et configuration prêts » : aucune valeur à transmettre.

### Vérifications de la coordination avant le feu vert

- aucun processus à l'écoute sur `127.0.0.1:22345` ni `22346` ; `assistant.ini` avec `Enable=0` pour les deux ;
- `git check-ignore config/demo/accounts.yaml` positif, fichier non suivi ; `traderia config check` valide ; numéro
  jamais affiché ;
- `traderia vault check xm-demo-a.password` : présence seulement, jamais la valeur ;
- terminal relié, compte de démo (vérifié aussi par le test : `trade_mode` démo, serveur et levier égaux à la
  configuration, Algo Trading inactif, droits de négociation inactifs = preuve du mot de passe investisseur).

### Feu vert limité (premier)

Chantier 1, une seule exécution : `tests/demo/test_mt5_readonly.py` puis le test borné des horodatages. Aucun ordre,
aucun `order_check`, aucun historique massif, aucune sélection de symbole. Le relevé des trois symboles pilotes
(`tests/demo/test_mt5_facts.py`) exige un **second feu vert** distinct. Résultats consignés dans `xm-facts.md`.

### Ensuite : parcours vertical avant toute demande d'ordre

1. Lecture réelle du compte A (ci-dessus), puis collecte bornée des pilotes (second feu vert).
2. Chaîne complète sur FakeBroker : intention → Risk Engine → Compliance Engine → commande signée → passerelle
   simulée (1.7) → réconciliation ; puis gestion (ADR 0039) et arrêt d'urgence (1.8).
3. Seulement après : demande d'autorisation du premier ordre en démo (point d'arrêt du jalon 1.7).

## En cours dans les chantiers

- **Chantier 1** : 1.6 partie 2 (commandes signées, anti-rejeu, frontières A/B/C) prête, PR après rebase et suite
  complète ; ADR 0039 à finaliser selon les conditions du propriétaire (lien signé, photographie, réévaluation à
  l'exécution, durée de vie 60 s, usage unique, documents v1 lisibles, sorties d'urgence indépendantes) ; ADR 0040
  (couverture interne refusée par défaut) et `config/compliance.yaml` versionnée ; proposition de calendrier ;
  arrêt « droits de négociation actifs » dans le test du compte A ; incrément 4 (cycles v1).
- **Chantier 2** : rebase de la PR n°34 sur `main` (conflits) ; entrée `XM_DEMO` autorisée pour
  `test_lab_validation_decision.py` (permission locale accordée par le propriétaire) ; `0010` après la n°34.
- **Chantier 3** : rebase de 3.2-b, suite applicable, publication autorisée ; schéma `0011` (quarantaine) à soumettre.
- **Chantier 4** : `0009` rebasée sur `0008`, essai d'intégration sur créneau, puis PR du 4.2.
- **Coordination** : `0009`, `0010`, `0011`, `0012` appliquées à `traderia_dev` dans leur ordre réel de fusion, même
  procédure ; numéros provisoires jusqu'à la fusion, jamais de renumérotation d'une migration fusionnée ou appliquée.

## État des jalons et dépendances du premier trader A en démo

| Bloc | État | Bloque le trader A ? |
| --- | --- | --- |
| 1.5 collecte | Fusionné ; lecture bornée de A préparée, non lancée | Oui : prérequis MCP et configuration (propriétaire) |
| 1.6 contrôle | Partie 1 fusionnée ; partie 2 prête ; gestion selon ADR 0039 ; cycles v1 à faire | Oui |
| 1.7 passerelle | À faire (machine à états, `order_check` puis `order_send`, réconciliation) ; point d'arrêt avant le premier ordre | Oui |
| 1.8 gardien et arrêt d'urgence | À faire | Oui |
| 1.9 notifications, API minimale, chien de garde | À faire (API de lecture du 4.2 en cours) | Oui |
| 1.10 exploitation | À faire (services, sauvegardes hors poste, points de contrôle extérieurs) | Oui |
| 1.11 recette (porte 1) | À faire ; campagne AC1-29 sur votre validation | Oui |
| 1.12 XAU-ORB au mandat M1 | Après la porte 1 | — |
| Lot 2 (laboratoire) | 2.1 à 2.3 fusionnés ; 2.4 en PR (n°34) ; aucune qualification déclarée | Non (branché après la porte) |
| Lot 3 (intelligence) | 3.1, 3.2 partie 1 et budgets d'IA fusionnés ; 3.2-b prêt ; appels payants à 0 | Non |
| Lot 4 (interface) | 4.1 et ajustements fusionnés ; 4.2 en cours | Non (lecture seule) |

Aucune stratégie n'est qualifiée : aucune preuve prospective XM n'existe encore.

## Actions du propriétaire, avec accompagnement (n'empêchent pas les développements indépendants)

### 1. S2 — diagnostic élevé, en lecture seule

Relevé non élevé du 2026-12-08 : compte `traderia-s2` activé (Utilisateurs seulement, origine documentée :
`ops/s2/s2.ps1 -Step Setup`, 2026-12-06), aucun profil, lecture et exécution sur `C:\TraderIA-S2` seulement,
dossiers de preuve vides ; tâche invisible sans élévation. Le compte reste en place jusqu'à la fin de S2 ; sa
suppression (`-Step Cleanup`) n'a lieu que sur votre accord, après le rapport.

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

Décisions apparues le 2026-12-08 après-midi (rien n'est implémenté avant votre réponse ; lecture prudente appliquée en
attendant, isolée pour pouvoir changer) :

- **Rôle PostgreSQL `tia_sources`** (migration 0011, chantier 3) : nouveau rôle d'écriture des sources externes,
  séparé de `tia_exec` ; sans connexion par défaut, `INSERT` sur `source_items` seulement. Bloque l'écriture de 0011.
- **Liste fermée `XM_DEMO`** (PR #34) : confirmer que la permission locale accordée dans la session du chantier 2
  vient de vous.
- **Publication** : PR #39 (proposition de calendrier) et #41 (preuve du mot de passe investisseur du compte A)
  ouvertes sur le seul accord de la coordination ; les garder ou les fermer. Branches locales en attente de votre
  feu vert : `lot3/integrite-autorisation`, `lot3/sources-lecture`, `lot1/jalon-1.6-cycles`.
- **Plan du jalon 2.5** (`docs/lab/jalon-2.5-plan.md`, branche `lot2/jalon-2.5-plan`) : budget de 24 variantes par
  famille, deux familles (cassure de tendance, retour à la moyenne intrajournalier), incréments 1 à 3 d'abord.
- **Calendrier** (PR #39) : fenêtres d'annonces, seuils, fuseaux, critères de fiabilité et couverture déclarée de
  l'export MT5 (une capture vide sans couverture = calendrier non fiable).
- **Cycles** (chantier 1, local) :
  - règle `risk.cycle.entries_suspended` (refus des entrées pendant une suspension de cycle, sorties jamais
    touchées) : nouvelle règle de contrôle ;
  - « cycle suivant » (`NEXT_CYCLE`, `WAIT_NEXT_PERIOD`) = prochaine fenêtre calendaire (lecture appliquée), jamais
    un successeur numéroté après une fin anticipée ;
  - budget global épuisé : seul un nouveau `mandate_id` rouvre les entrées (lecture appliquée) ; reprise après
    limite de perte `OWNER` : nouvelle version du mandat (lecture appliquée) ou décision signée dédiée ;
  - ADR 0042 (projet) : clôture d'un cycle sans écriture, `CycleClosure` v2, migration provisoire 0013.
- **Plan des jalons 1.7 et 1.8** (`docs/reports/2026-12-08-plan-jalons-1.7-1.8.md`, branche locale
  `lot1/plan-1.7-1.8`) : conditions cumulatives du premier ordre en démo (#40 fusionnée, lecture A faite, `FakeBroker`
  de bout en bout vert, fraîcheur d'intégrité prouvée au 1.10, gardien chargé à l'empreinte conforme, votre feu vert
  pour cet ordre précis) ; ordre recommandé : arrêt d'urgence et pont du gardien avant la passerelle ; avancer le
  dépôt extérieur des points de contrôle (1.10), sans abonnement sans votre accord. Aucun code 1.7/1.8 avant votre
  décision.
- **ADR provisoires** : 0039 (décision de risque de gestion, acceptée en principe), 0040 (couverture dans le même
  compte), 0041 (autorisation de dépense IA signée, chantier 3 ; modifie un contrat figé), 0042 (ci-dessus).

- Mode dégradé de la chaîne d'ordres (base indisponible) : à étudier aux jalons 1.6 et 1.7, limité aux opérations
  dont la réduction du risque est démontrable ; d'ici là, budget indisponible = aucun appel.
- Bases de restauration `traderia_restore_20261207`, `traderia_restore_pre0003` et `traderia_restore_pre0006` :
  conservées pour l'instant.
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
