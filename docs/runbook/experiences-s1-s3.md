# Expériences S1 à S3 sur MetaTrader 5 (démo) : procédures et critères de validation

**Statut : aucune expérience exécutée.** Le terminal MT5 et MetaEditor ne sont pas installés (état au 2026-12-06).

Une expérience n'est **réussie** qu'avec une preuve d'exécution réelle consignée ici : date, machine, version de
Windows, build du terminal, commandes lancées et leur sortie (sans aucun secret). Sans cette preuve, elle reste **non
exécutée** ou **échouée**. Aucun résultat ne se suppose, ni sur le poste ni sur le VPS. Chaque expérience est faite
d'abord sur le poste de développement du propriétaire, puis refaite à l'identique sur le VPS avant la recette
(ADR 0029).

**Définitions.** Elles sont fixées par le propriétaire (2026-12-06) et remplacent la version reconstituée
précédente :

- **S1** : terminal MT5 et appel Python `initialize` en session 0, sous un compte de service Windows, notamment après
  la déconnexion de la session RDP ;
- **S2** : `keyring` et DPAPI sous un compte de service Windows ;
- **S3** : plusieurs processus connectés au même terminal MT5.

Les vérifications de lecture seule, de cycle de vie des ordres et de robustesse de la version précédente ne
disparaissent pas : elles deviennent les vérifications complémentaires V1 à V3, en fin de document.

## Règles communes

- Compte de **démo** XM uniquement (`xm-demo-*`). Aucun compte réel, aucune configuration réelle (règle absolue 7) ;
  `REAL_TRADING_AVAILABLE = False` reste en place.
- Le propriétaire saisit lui-même les identifiants dans le terminal et le mot de passe des comptes Windows. Aucun
  identifiant n'apparaît dans un script, un fichier, un journal, une preuve ou la conversation. Les tests du coffre
  emploient une valeur factice sans valeur (`traderia-s2-canary`), jamais un vrai secret.
- **Accord explicite du propriétaire avant chaque étape** qui modifie le système ou touche le courtier :
  - création d'un compte Windows, d'une tâche planifiée ou d'un service ;
  - installation du terminal ;
  - connexion au compte de démo ;
  - premier ordre et toute série d'ordres.

  Aucun redémarrage de Windows, de WSL2 ou de Docker sans accord.
- Les scripts d'expérience vivent dans `traderia.mt5`, le seul paquet qui importe `MetaTrader5`, ou dans des tests
  marqués `demo` (`--demo-account xm-demo-...`). Ils ne tournent jamais en CI.
- Les preuves vont dans `docs/reports/experiences/<date>-<S>-<machine>.md`. Chaque réponse va dans
  `docs/runbook/xm-facts.md`, et chaque écart devient un scénario du `FakeBroker`.

## Prérequis (sur accord du propriétaire)

1. Terminal MT5 de XM **portable**, installé dans `C:\TraderIA\terminals\xm-demo-a\`. Les droits NTFS sont limités au
   compte d'exécution et aux administrateurs.
2. Compte local Windows dédié, sans droits d'administrateur, par exemple `svc-traderia-mt5-a` (ADR 0002 : un compte
   par service). Il a le droit « Ouvrir une session en tant que tâche » ou « en tant que service » selon le mode de
   lancement retenu, et aucun droit d'ouverture de session à distance.
3. Python et l'environnement du projet accessibles à ce compte en lecture et exécution seulement.
4. Outils de preuve : `query session`, `Get-Process -IncludeUserName`, `Get-CimInstance Win32_Process` (identifiant
   de session de chaque processus) et le journal du terminal (`logs\`).

## S1 — `initialize` en session 0 sous un compte de service, y compris après déconnexion RDP

**But.** Savoir si le connecteur peut tourner sans session interactive : en session 0, sous le compte dédié, et rester
opérationnel quand le propriétaire ferme ou déconnecte sa session RDP. Jalon associé : 1.4 (ADR 0002 et 0003).

**Modes de lancement essayés, dans cet ordre :**

- **(a)** tâche planifiée sous le compte dédié, « exécuter même si l'utilisateur n'est pas connecté », sans stocker
  de mot de passe si Windows le permet pour ce compte, sinon saisi par le propriétaire. La tâche s'exécute en
  session 0, sans bureau ;
- **(b)** service Windows sous le compte dédié. Il faut un hôte de service : un module Python ou un outil tiers est
  une nouvelle dépendance, à justifier et à faire valider avant usage.

| Étape | Action | Preuve attendue |
| --- | --- | --- |
| 1 | Le script lance `initialize(path=..., portable=True)` avec un délai, puis `terminal_info()`, `account_info()` (numéro de compte et mode seulement) et `last_error()` | Valeur de retour, code d'erreur, durée ; session 0 confirmée (`SessionId = 0` pour `python.exe` et `terminal64.exe`) |
| 2 | Lecture répétée (une par minute pendant 30 minutes) : `terminal_info().connected`, heure serveur, dernier tick d'un symbole | Série horodatée sans trou ni reconnexion inexpliquée |
| 3 | Le propriétaire ouvre une session RDP, la **déconnecte** (fermeture de la fenêtre), puis la rouvre | Lecture continue pendant et après ; aucun arrêt du processus |
| 4 | Le propriétaire **ferme** sa session (déconnexion complète), puis verrouille l'écran local | Même vérification |
| 5 | Arrêt et relance de la tâche ou du service ; arrêt brutal du processus Python | Le terminal est réutilisé ou relancé ; aucun processus orphelin ; `shutdown()` propre |
| 6 | Redémarrage de la machine, sur accord explicite | Relance automatique sans session ouverte ; heure de la première lecture valide |
| 7 | Trading algorithmique : `terminal_info().trade_allowed` et `account_info().trade_expert` en session 0 | Valeurs consignées ; aucun ordre envoyé dans S1 |

**Critères de réussite.**

- `initialize` réussit en session 0 sous le compte dédié.
- Les lectures continuent après la déconnexion RDP, la fermeture de session et le redémarrage.
- Les deux modes (a) et (b) sont documentés, ou le mode écarté est justifié.

**Critère d'échec.** `initialize` échoue ou bloque en session 0 (par exemple : terminal qui attend une interaction ou
un bureau), ou la connexion tombe à la déconnexion RDP.

### Repli S1 : compte d'exécution dédié et tâche planifiée dans une session utilisateur

Si S1 échoue, le repli envisagé est un compte d'exécution dédié, ouvrant une session utilisateur adaptée, dans
laquelle une tâche planifiée lance le terminal et le connecteur. **Ce repli n'est adopté qu'après une analyse de
sécurité validée par le propriétaire.** Elle doit au minimum traiter les points suivants :

| Sujet | Question à trancher |
| --- | --- |
| Ouverture de session | Ouverture automatique (le mot de passe est alors stocké comme secret LSA) ou session ouverte à la main après chaque redémarrage ? Conséquence sur la reprise après une coupure |
| Déconnexion RDP | Garder la session vivante (`tscon` vers la console ou session déconnectée) sans la laisser déverrouillée ni accessible à un tiers |
| Privilèges | Compte sans droits d'administrateur ni accès RDP pour d'autres usages ; aucune navigation, messagerie ou installation dans cette session |
| Isolement | Droits NTFS du terminal et du coffre limités au compte ; DPAPI par compte (S2) ; séparation des autres services (ADR 0002) |
| Exposition | Bureau visible depuis la console du VPS ; capture d'écran ; presse-papiers RDP désactivé |
| Surveillance | Journal des ouvertures de session et des lancements de tâche ; alerte si la session ou le terminal disparaît (chien de garde) |
| Mises à jour | Redémarrages imposés par Windows Update : fenêtre de maintenance, reprise, réconciliation avant toute commande |

## S2 — `keyring` et DPAPI sous un compte de service

**But.** Valider le coffre-fort (ADR 0007, hypothèse H-VAULT-01). On vérifie que le Gestionnaire d'identification
Windows, à travers `keyring`, fonctionne sous le compte dédié sans session interactive, sinon que le repli DPAPI
direct fonctionne. Jalon associé : 1.1 (coffre), sur le poste puis sur le VPS.

| Étape | Action | Preuve attendue |
| --- | --- | --- |
| 1 | Sous le compte dédié, en session 0 (même mode de lancement que S1) : `keyring.get_keyring()` | Nom du système de stockage retenu (attendu : `WinVaultKeyring`) |
| 2 | Écriture puis relecture de la valeur factice `traderia-s2-canary` sous un nom de test | Relecture identique ; aucune valeur dans les journaux |
| 3 | Même essai avec DPAPI direct, portée utilisateur (`CryptProtectData`), fichier aux droits NTFS limités au compte | Relecture identique ; droits du fichier consignés |
| 4 | Lecture tentée depuis un autre compte, puis depuis le compte du propriétaire | Refus constaté dans les deux cas |
| 5 | Redémarrage (sur accord), puis relecture en session 0 | Relecture identique |
| 6 | Changement du mot de passe du compte **par lui-même**, puis **réinitialisation par un administrateur** (sur un compte de test jetable) | Le premier conserve les clés DPAPI ; le second les perd en principe : comportement constaté et procédure de ressaisie consignés |
| 7 | Effacement de la valeur factice | Absence constatée |

**Critères de réussite.**

- Les étapes 1 à 5 réussissent avec `keyring`, ou avec le repli DPAPI direct, qui devient alors l'implémentation
  retenue par l'ADR 0007.
- L'isolement entre comptes est constaté.
- La conséquence d'une réinitialisation du mot de passe est connue et documentée dans le runbook de rotation.

**Critère d'échec.** Aucun des deux mécanismes ne fonctionne sans session interactive. Dans ce cas, arrêt et
nouvelle ADR.

### S2 complète sur le poste du propriétaire : outillage et ordre d'exécution

Accord de principe du propriétaire (2026-12-06) : compte local dédié et tâche planifiée temporaire, identifiants
fictifs, commandes présentées avant exécution. **Chaque commande ci-dessous attend un accord explicite** ; sans
`-Apply`, `ops\s2\s2.ps1` affiche seulement ce qu'il ferait. Console PowerShell **élevée** (« Exécuter en tant
qu'administrateur ») : la console habituelle du propriétaire ne l'est pas (constat de la sonde : `is_admin` faux).

- `scripts/s2_full_probe.py` : sonde lancée sous chaque compte (phases `write`, `read`, `rotate`, `failures`,
  `cross-read`, `self-change`, `cleanup`). Chaque preuve contient le contexte : compte, RID, administrateur ou non,
  numéro de session, groupes du jeton (`INTERACTIVE`, `BATCH`, `SERVICE`, `REMOTE INTERACTIVE`), profil chargé
  (`USERPROFILE`, `HKCU`), heure de démarrage de Windows, système `keyring` retenu. Aucune valeur : des empreintes de
  valeurs factices jetables, et un refus d'écrire toute preuve qui contiendrait une valeur ou un mot de passe.
- `scripts/s2_lsa_rights.py` : droits d'utilisateur du compte (lecture ; retrait au nettoyage) ; refuse tout compte
  intégré ou groupe.
- `ops/s2/s2.ps1` : orchestration (création, phases, mots de passe, contrôle, collecte, nettoyage).

| N° | Commande (console élevée, depuis le dépôt) | Démontre |
| --- | --- | --- |
| 1 | `.\ops\s2\s2.ps1 -Step Setup -Apply` | Création du compte `traderia-s2` (Utilisateurs seulement), de `C:\TraderIA-S2` et de la tâche |
| 2 | `.\ops\s2\s2.ps1 -Step OwnerPhase -Phase write -Apply` | Matériel de comparaison côté propriétaire |
| 3 | `.\ops\s2\s2.ps1 -Step Run -Phase write -Apply` | Étapes 1 à 3 : `keyring` et DPAPI sous le compte dédié, session 0, sans session interactive, profil chargé, droits du coffre |
| 4 | `.\ops\s2\s2.ps1 -Step Run -Phase read -Apply` | Persistance d'un processus à l'autre |
| 5 | `.\ops\s2\s2.ps1 -Step Run -Phase rotate -Apply` | Rotation : seule la nouvelle valeur est lue |
| 6 | `.\ops\s2\s2.ps1 -Step Run -Phase failures -Apply` | Défaillances : secret absent, blob altéré ou tronqué, mauvaise entropie, répertoire ouvert à d'autres : erreurs typées, sans valeur |
| 7 | `.\ops\s2\s2.ps1 -Step Run -Phase cross-read -Apply` puis `-Step OwnerPhase -Phase cross-read -Apply` | Étape 4 : isolement dans les deux sens (droits NTFS, `keyring` par compte, blob DPAPI indéchiffrable par l'autre compte) |
| 8 | **Redémarrage par le propriétaire** (sur sa décision), puis `-Step Run -Phase read -Apply` | Étape 5 : relecture après redémarrage (heure de démarrage différente dans la preuve) |
| 9 | `-Step SelfChange -Apply` puis `-Step Run -Phase read -Apply` | Étape 6a : changement de mot de passe par le compte lui-même |
| 10 | `-Step AdminReset -Apply`, `-Step Run -Phase read -Expect lost -Apply`, `-Step Run -Phase write -Apply`, `-Step Run -Phase read -Apply` | Étape 6b : réinitialisation par un administrateur, perte constatée, puis ressaisie |
| 11 | `-Step Rights -Apply` | Privilèges : attendu `SeBatchLogonRight` seul |
| 12 | `-Step Run -Phase cleanup -Apply`, `-Step OwnerPhase -Phase cleanup -Apply` | Étape 7 : effacement constaté |
| 13 | `-Step Scan -Apply`, puis `-Step Collect -Apply` | Aucune valeur ni mot de passe dans les preuves, la tâche ou les rapports ; copie des preuves dans `docs/reports/experiences/s2-complete/` |
| 14 | Après validation du propriétaire : `-Step Cleanup -Apply` | Suppression des droits accordés, de la tâche, du profil, du compte et de `C:\TraderIA-S2` |

S2 n'est déclarée **intégralement réussie** que si les étapes 1 à 7 du protocole sont démontrées par les preuves :
`keyring` (ou le repli DPAPI) relu en session 0 sans session interactive, persistant après redémarrage, isolé dans les
deux sens ; conséquence d'une réinitialisation du mot de passe constatée et consignée.

## S3 — Plusieurs processus connectés au même terminal MT5

**But.** Établir ce qui se passe quand deux processus Python se connectent au même terminal, et donc si l'exclusivité
de l'ADR 0003 (un connecteur seul détenteur par terminal) doit être imposée par un verrou. Jalons associés : 1.4 et
1.7.

| Étape | Action | Preuve attendue |
| --- | --- | --- |
| 1 | Processus P1 : `initialize(path)` puis lectures en boucle. Processus P2 : `initialize(path)` sur le même chemin | P2 se rattache-t-il au terminal existant ou en lance-t-il un second ? Identifiants de processus et de session |
| 2 | Lectures simultanées de P1 et P2 (`symbol_info_tick`, `positions_get`) pendant 10 minutes | Erreurs, latences, valeurs incohérentes |
| 3 | P2 appelle `shutdown()` | P1 reste-t-il connecté ? Le terminal s'arrête-t-il ? |
| 4 | Arrêt brutal de P1 pendant une lecture de P2 | Comportement de P2 et du terminal |
| 5 | P1 et P2 sous deux comptes Windows différents (en lien avec S1) | Rattachement possible ou refusé |
| 6 | Sur accord explicite, au volume minimal : un ordre par P1 pendant que P2 lit les positions ; **jamais deux ordres concurrents** | P2 voit-il la position ? Commentaire `tia:<12>` intact ; aucun doublon |
| 7 | Gardien MQL5 attaché au terminal pendant les étapes 1 à 4 | Le gardien continue ; pas d'interférence |

**Critères de réussite.**

- Le comportement est connu et consigné pour chaque étape.
- La décision est prise sous forme de verrou d'exclusivité dans `traderia.mt5` (fichier de verrou par terminal)
  ou de lecture partagée autorisée.
- Elle est reportée dans l'ADR 0003 et dans `xm-facts.md`.

## Vérifications complémentaires (ancienne version reconstituée)

Ces vérifications ne sont pas S1 à S3. Elles restent nécessaires aux jalons indiqués et suivent les mêmes règles
(démo, accord du propriétaire, preuve).

### V1 — Lecture seule (aucun ordre), jalons 1.4 et 1.5

| Étape | Vérification | Hypothèse ou contrat |
| --- | --- | --- |
| 1 | `account_info()` | `AccountSnapshot` |
| 2 | `ACCOUNT_TRADE_MODE` = démo, `ACCOUNT_MARGIN_MODE` = couverture, devise du compte | H-ACC-01, H-ACC-02 |
| 3 | `symbols_get` : noms, suffixes, visibilité. Pour 5 symboles : volumes, pas, distance minimale des stops, gel, modes d'exécution, de remplissage et d'expiration, mode de calcul, triple swap | C4, H-SYM-02 |
| 4 | Séances de cotation et de négociation (script MQL5 minimal) | H-SYM-01 |
| 5 | Heure serveur : décalage, comparaison à l'horloge du poste | `ServerClockSample` |
| 6 | Niveaux d'appel de marge et de stop-out | `xm-facts.md` |

### V2 — Cycle de vie des ordres au volume minimal (sur accord explicite), jalon 1.7

| Étape | Vérification |
| --- | --- |
| 1 | `order_check` puis ordre au marché avec stop serveur ; commentaire `tia:<12>` relu sur l'ordre, la transaction et la position |
| 2 | Rapprochement du stop ; refus côté contrôle d'un stop élargi (aucun envoi) |
| 3 | Fermeture partielle puis totale ; commissions, swaps, frais relus dans l'historique |
| 4 | Ordre limite avec expiration serveur si le symbole l'accepte, sinon annulation par le système |
| 5 | Codes de retour : remplissage refusé, trading algorithmique désactivé |
| 6 | Délais de réponse d'`order_send` (au moins 20 mesures) |
| 7 | Réconciliation par commentaire et numéro magique, sans renvoi |

### V3 — Robustesse (sur accord explicite), jalons 1.7 et 1.8

| Étape | Vérification |
| --- | --- |
| 1 | Coupure réseau pendant `order_send` : `UNKNOWN`, réconciliation, aucun renvoi |
| 2 | Redémarrage du terminal avec une position ouverte : stop serveur en place, réconciliation avant toute commande |
| 3 | Gardien MQL5 : battement périmé, `CLOSE_ALL_AND_LOCK`, position sans stop fermée au délai du mandat, empreinte de configuration (ADR 0027) |

## Suivi

| Expérience | Poste de développement | VPS | Preuve |
| --- | --- | --- | --- |
| S1 (session 0, compte de service, RDP) | Non exécutée | Non exécutée | — |
| S1 repli (analyse de sécurité) | Non rédigée | — | — |
| S2 (`keyring` et DPAPI, compte de service) | Partielle : étapes 1, 2, 3, 7 sous le compte interactif (2026-12-06) ; compte de service, étapes 4 à 6 en attente d'accord | Non exécutée | `docs/reports/experiences/2026-12-06-S2-poste-proprietaire.md` |
| S3 (plusieurs processus, un terminal) | Non exécutée | Non exécutée | — |
| V1 à V3 | Non exécutées | Non exécutées | — |
