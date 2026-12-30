# Gardien MQL5 (lot 1, jalon 1.8)

Un Expert Advisor `Experts/TraderIA/Guardian.mq5`, à attacher à un graphique de chaque terminal, un seul par identité de
compte. Il protégera le compte même si les services Python sont arrêtés (ADR 0011, 0027). Il peut fermer ou réduire,
**jamais ouvrir**.

> **État : compilée le 2026-12-13 (MetaEditor 5.0.0.6410, 0 erreur, 0 avertissement), jamais chargée ni exécutée.** Une
> compilation ne prouve que la syntaxe. Aucune position n'a été fermée par ce code.
> Tant que la procédure de démo (AC1-25) n'est pas passée, l'arrêt d'urgence ne fait que poser un verrou : rien ne
> ferme les positions à la place du propriétaire.
> La source a changé depuis cette compilation (`EA_VERSION` 0.4.0 : part de requêtes P1 et exclusivité P2 de la
> décision E4, puis journal du quota de la variante S, puis protocole 2 de l'ADR 0051, puis règle du programme
> silencieux, puis refus d'agir hors du mode de couverture) : elle n'est ni compilée ni chargée. Ni la compilation du
> 2026-12-13, ni celle d'essai de la 0.3.0, le 2026-12-22, ne la couvre.

| Fichier | Rôle |
| --- | --- |
| `Include/TraderIA/Protocol.mqh` | JSON strict, instants UTC, SHA-256, fichiers du dossier commun |
| `Include/TraderIA/LockRule.mqh` | Règles du verrou et du programme silencieux, sans fichier ni horloge ni ordre |
| `Include/TraderIA/LeaseRule.mqh` | Règle du bail d'exclusivité, sans variable du terminal ni horloge ni ordre |
| `Include/TraderIA/QuotaRule.mqh` | Règle du quota de requêtes (variante S) : décision au départ et prise d'une requête, sans fichier ni horloge ni ordre |
| `Experts/TraderIA/Guardian.mq5` | L'Expert Advisor |
| `Scripts/TraderIA/GuardianSelfTest.mq5` | Auto-test du protocole et des règles du verrou, du bail et du quota dans MetaTrader ; aucun ordre, aucun fichier, aucune variable du terminal |

## Comportement

Passage toutes les secondes. Les règles viennent du mandat signé, par `traderia_<login>_config.json` (`GuardianRules`,
ADR 0027), jamais des paramètres du terminal.

| Fonction | Détail |
| --- | --- |
| Compte | Compte de démonstration seulement : refuse sinon, et s'arrête si le compte change (login ou serveur). Au démarrage du terminal, tant que le compte n'est pas lu ou que la connexion manque, il reste chargé et attend, sans rien écrire ni envoyer ; une lecture échouée vaut « inconnu », jamais « démo » (H-GUARD-06) |
| Changement de graphique | Un changement de symbole, d'unité de temps ou de paramètres relance `OnInit` sans effacer la mémoire de l'EA : les règles et leur empreinte sont relues, le verrou tenu, le dernier battement, le silence compté, le quota de requêtes et le bail d'exclusivité sont gardés |
| Exclusivité | Un seul gardien agit par identité de compte : voir « Exclusivité » ci-dessous. Sans le bail, il alerte et ne lit, n'écrit ni n'envoie rien |
| Configuration | Invalide, illisible, absente ou signée pour une autre version (`CONFIG_VERSION_REFUSED`) : garde la dernière valide ; sans aucune, il ne fait qu'alerter et obéir au verrou, et publie `config_sha256` nul (entrées refusées par le connecteur) |
| Battement de cœur | Lit `traderia_<login>_heartbeat.json` ; au-delà de `heartbeat_stale_seconds`, événement `HEARTBEAT_STALE`, puis selon `on_heartbeat_stale` : alerte seule, ou verrou `CLOSE_ALL_AND_LOCK` d'après le silence compté (voir « Programme silencieux »), pas d'après cet âge. L'âge retenu est le plus grand de l'âge écrit et du temps écoulé depuis le dernier nouveau battement. Tant qu'aucun battement n'a été lu depuis le démarrage, l'état publie au moins 601 s, au-delà de tout seuil permis, pour que le connecteur refuse les entrées ; le gardien compte son propre délai depuis son démarrage, sans verrou immédiat |
| Verrou | `CLOSE_ALL_AND_LOCK` : ferme toutes les positions, même étrangères au système, puis supprime les ordres en attente, et recommence tant que le verrou est tenu. Chaque envoi publie `CLOSE_SENT` ou `ORDER_DELETE_SENT` ; seul le constat publie `CLOSE_CONFIRMED` ou `ORDER_DELETE_CONFIRMED` (voir « Quota ») |
| Verrou illisible | Publie au moins `PAUSE_ENTRIES` ; ne ferme rien sur un fichier qu'il ne comprend pas |
| Positions sans stop | Compte et signale toutes ; ferme celles des numéros magiques gérés après `close_unprotected_after_seconds`. Un stop illisible compte aussi comme absent dans `positions_without_stop`, mais le délai repart : une position dont le stop reste illisible n'est **jamais** fermée par cette règle. Qui lit l'état doit alerter dès que ce compteur n'est pas nul |
| Marge | Sous `margin_level_emergency_pct`, s'il est fixé et qu'une position est ouverte : verrou `CLOSE_ALL_AND_LOCK`, d'origine `GUARDIAN-<instance>-<horloge monotone>` |
| Capacité de fermer | Lue à chaque passage, qu'il y ait ou non quelque chose à fermer : voir « Protocole 2 ». Fausse, rien ne part ; `TRADE_DISABLED` nomme les autorisations absentes |
| Mode du compte | Relu à chaque passage et avant chaque requête. Hors du mode de couverture (« Hedge »), ou mode illisible : rien ne part et l'état ne s'écrit pas (voir « Compte hors couverture ») |
| Requêtes | Part du gardien dans le compte (décision E4 du propriétaire, débits D4, amendement de l'ADR 0024) : 0,15 par seconde, sans rafale, 9 par minute, quota vide au démarrage, compté sur l'horloge monotone (`NowMs`) et écrit au journal du quota avant chaque envoi ; après un refus, pause croissante par position, jusqu'à 60 s |
| Numéro magique | Le paramètre `GuardianMagic`, obligatoire et distinct des numéros gérés, marque ses fermetures : le connecteur les classe `GUARDIAN` |
| État | Écrit `traderia_<login>_guardian.json` chaque seconde (contrat `GuardianStatus`), sauf hors du mode de couverture. L'événement de départ, qui porte la marque de source, y reste ; les autres sont les plus récents |
| Calendrier | **Pas encore écrit** : la règle de couverture et le format de l'export ne sont pas décidés |

À savoir sur ce quota :

- **Une fermeture totale prend du temps** : 0,15 par seconde, soit une requête toutes les 6,7 s environ, 9 par minute
  au plus ; le quota étant vide au démarrage, la première attend elle aussi. Dix positions demandent donc plus d'une
  minute (environ 70 s), sans compter les refus. Les stops serveur restent en place pendant ce temps.
- Partition des requêtes de trading du compte, **9 + 9** (décision E4) : 9 par minute pour le gardien, 9 pour le
  connecteur. Chacun tient sa part avec son propre compteur, sans voir l'autre ; la somme reste sous la part du compte
  (`per_account` de `config/compliance.yaml`). La configuration de cette partition (`sender_shares` de `config/compliance.yaml`,
  version 2, commit `b8d4d33`) est sur `main` : le test de la source vérifie les deux parts contre elle.
- Le compteur survit à un redémarrage du gardien ou du terminal par son journal : voir « Quota de la variante S ».

## Quota de la variante S : journal, décision au départ, constat (T4)

1. **Journal.** `tia_quota_<empreinte>.json`, dans le dossier commun, nommé par les 24 premiers caractères de
   l'empreinte du compte : ni login ni serveur, dans le nom comme dans le contenu. Champs : `ea_version`, `empreinte`,
   `alive_tick_ms` et `alive_utc_s` (battement), `intent_tick_ms` et `intent_utc_s` (requêtes de la dernière minute),
   `start_utc_s` et `start_tick_ms` (départs des 10 dernières minutes). Seul le détenteur du bail l'écrit : à chaque
   passage, à chaque décision, et **avant chaque requête**. Une requête n'est retenue qu'une fois écrite ; si
   l'écriture échoue, rien ne part (`QUOTA_JOURNAL_WRITE_FAILED`) jusqu'à la prochaine écriture réussie. Une requête
   écrite compte, même si son envoi échoue ensuite.
2. **Décision, à chaque prise de bail** (`LEASE_ACQUIRED`), jamais dans `Start` : un gardien qui succède à un autre lit
   ce que l'autre a envoyé. Reprise (`QUOTA_RESUMED`) si le journal est lisible, de cette version et de cette empreinte,
   écrit depuis le même démarrage du poste (à 2 s près) et sans recul de l'horloge monotone : ses requêtes sont
   reprises, rajeunies de 2 s. Sinon, blocage d'une minute monotone, **fermetures comprises**, par 9 requêtes fictives
   (`QUOTA_STATE_UNKNOWN`, motif fermé : `ABSENT`, `UNREADABLE`, `OTHER_ACCOUNT`, `VERSION`, `CLOCK_STEP`,
   `HOST_RESTART`). Le seau repart vide dans les deux cas. Des tableaux appariés de longueurs différentes, une valeur
   négative ou une requête postérieure au battement rendent le journal illisible, jamais tronqué.
3. **Saut d'horloge en marche.** Un écart de plus de 2 s entre l'horloge murale et l'horloge monotone, d'un passage à
   l'autre, publie `CLOCK_STEP` (signal pour D3) ; le quota reste compté sur l'horloge monotone, sans remise à zéro ni
   blocage.
4. **Boucle de redémarrages.** Plus de 3 départs en 10 minutes : `GUARDIAN_RESTART_LOOP`. Un changement de graphique
   n'est pas un départ.
5. **Envoi, puis constat.** `CLOSE_SENT`, `UNPROTECTED_CLOSE_SENT` et `ORDER_DELETE_SENT` disent qu'une requête est
   partie, rien de plus. `CLOSE_CONFIRMED` veut dire « position absente après envoi », quelle qu'en soit la cause, le
   stop serveur compris ; `ORDER_DELETE_CONFIRMED`, « ordre absent après envoi, supprimé ou exécuté ». Le constat se
   fait à chaque passage, après la lecture des positions et des ordres, par `PositionSelectByTicket` ou `OrderSelect`
   qui échoue. Dans un passage où une lecture a échoué, aucun ticket n'est constaté ni oublié. Positions et ordres sont
   suivis à part. Une position encore présente, même après une fermeture partielle, reste due et est retentée dans le
   quota, jamais hors quota.

Limites :

- Le journal appartient au dossier commun **d'un** poste. Un gardien d'un autre poste sur le même compte ne le voit
  pas ; la règle d'exploitation (un compte par terminal) l'évite, le gardien ne le prouve pas.
- Le blocage d'une minute retarde aussi une fermeture d'urgence. Les stops serveur restent en place pendant ce temps.
- Sous le testeur de stratégies, `NowMs` lit le temps simulé (hypothèse H-TESTER-NOWMS) ; hors testeur, l'horloge
  monotone du poste (H-GUARD-TICK). Le journal suppose l'écriture atomique du dossier commun (H-GUARD-QUOTA-FILE,
  H-GUARD-04).

`tests/guardian_quota_support.py` donne cette règle sous forme exécutable, avec deux instances, le bail, le terminal et
des traces aléatoires ; `QuotaRule.mqh` la transcrit, et les cas de `GuardianSelfTest` sont vérifiés contre elle
(`tests/unit/test_mql5_guardian_quota_source.py`). Rien de cela ne prouve le comportement dans MetaTrader.

## Protocole 2 (ADR 0051)

Numéro par fichier : 2 pour l'état, le battement et la configuration ; **1 pour le verrou**, dont la forme ne change pas,
afin qu'un verrou posé avant la mise à jour soit encore lu après. Aucune double lecture : le gardien refuse un battement
ou une configuration de protocole 1, et le connecteur refuse un état de protocole 1. **Le gardien et le connecteur se
mettent donc à jour ensemble** ; entre les deux, aucune entrée n'est possible, et les verrous restent appliqués.

| Champ | Règle |
| --- | --- |
| `can_close`, `trade_flags` | `can_close` est le ET de cinq autorisations lues à chaque passage : terminal connecté, trading algorithmique du terminal, case du programme, trading du compte, trading des experts. Chaque changement est publié (`TRADE_ENABLED`, `TRADE_DISABLED`), même deux fois dans la minute. Vrai ne promet pas qu'une fermeture sera exécutée : marché fermé, prix absent, quota épuisé (H-GUARD-TRADE-FLAGS) |
| `guardian_magic` | La valeur de `GuardianMagic` en vigueur. Le gardien ne se charge pas si elle est nulle |
| `lock_seen` (battement) | Le verrou que le connecteur a lu et inscrit à son journal : `origin` et `since_utc`, ou nul. Voir la règle du verrou |
| `qualified_ea_version` (configuration) | Une autre version que `EA_VERSION` : configuration refusée, la dernière valide et son empreinte restent. Nulle : règles appliquées, et le connecteur refuse toute entrée |

## Preuve de l'artefact

`EA_VERSION` seule ne prouve rien : deux sources différentes peuvent la porter.

1. **Marque de source.** `SOURCE_MARK` est l'empreinte des cinq fichiers de l'Expert, calculée en LF, sa propre valeur
   remplacée par des zéros. Elle est compilée dans le binaire et publiée par `GUARDIAN_STARTED`. Après toute modification
   d'un de ces fichiers : `python -m scripts.guardian_artifact mark`, puis recopier la valeur ; un test échoue tant
   qu'elle est périmée.
2. **Manifeste.** Après une compilation sans erreur ni avertissement, `scripts/guardian_artifact.py manifest` lie
   l'empreinte du binaire à celles des sources, du compilateur et du journal. `verify` relit cette preuve : le binaire
   qualifié est celui du manifeste, octet pour octet.

La marque est déclarée par le binaire lui-même : seule l'empreinte du fichier, comparée au manifeste, dit lequel est
installé.

## Règle du verrou : le gardien ne le baisse jamais seul

Le gardien et le connecteur écrivent le même fichier sans verrou commun. Côté Python, aucun verrou n'est écrasé ni
oublié (`traderia.mt5.guardian_bridge`, `traderia.control.kill_switch`). Côté gardien :

1. Il garde en mémoire le verrou le plus fort qu'il a lu ou posé, et l'applique même si le fichier disparaît, faiblit
   ou devient illisible. Il ne pose lui-même que `CLOSE_ALL_AND_LOCK`.
2. Un verrou est **reconnu** quand un battement de cœur, écrit après sa prise par le gardien, publie un `kill_level` au
   moins égal **et le désigne** par `lock_seen` : même `origin` et même `since_utc`, texte pour texte, fraction comprise.
   C'est la preuve que le connecteur connaît ce verrou, et non un autre de même niveau. Un battement qui en désigne un
   autre, ou aucun, ne reconnaît rien. Tenir un autre verrou (nouvel événement, autre contenu) demande une nouvelle
   reconnaissance.
3. Si le fichier est absent ou plus faible que la mémoire :
   - verrou **non reconnu** : le gardien le réécrit au passage suivant, sans attendre. Des battements qui disent `NONE`
     sont alors exacts mais ne prouvent pas une levée : le connecteur n'a pas vu ce verrou ;
   - verrou **reconnu** : il ne suit la baisse qu'après **deux battements distincts**, écrits **après** qu'il l'a
     constatée, dont `kill_level` ne dépasse pas le niveau du fichier. C'est le cas normal d'un réarmement signé ; le
     gardien ne vérifie pas lui-même la signature Ed25519, le connecteur l'a fait. Sans cette confirmation au bout de
     **15 s** (hypothèse `H-GUARD-03`), il réécrit son verrou.
4. Toute réécriture est **à l'identique** (`since_utc`, `origin` et `reason` inchangés) : le connecteur reconnaît un
   verrou déjà levé, le publie au battement suivant, puis le lève de nouveau. Un nouvel événement (marge, par exemple)
   porte toujours un nouveau `since_utc` et sa propre `origin` (`GUARDIAN-<instance>-<horloge monotone>`) : ni un
   redémarrage ni un recul de l'horloge murale ne font revenir le même couple.
5. Un fichier illisible, d'un autre compte ou au niveau `NONE` ne fait jamais baisser la mémoire.
6. Tant que sa mémoire tient un verrou, il le publie dans `GuardianStatus.lock_state` ; le connecteur refuse donc les
   entrées jusqu'à ce que le gardien ait suivi le réarmement.

Limites :

- La mémoire du gardien ne survit pas à un redémarrage du terminal ; il repart alors du fichier, que le connecteur
  repose tant qu'un arrêt est actif. Un verrou du gardien effacé **et** jamais vu du connecteur avant ce redémarrage
  serait perdu.
- Un connecteur qui ne peut pas désigner un verrou (journal illisible, ou deux verrous au même couple) laisse `lock_seen`
  nul : le verrou reste tenu et les entrées restent refusées. C'est le sens sûr.

`tests/guardian_lock_support.py` donne cette règle sous forme exécutable ; `LockRule.mqh` la transcrit, et les cas de
`GuardianSelfTest` sont joués par ce modèle (`tests/unit/test_mql5_guardian_protocol_2.py`). La date d'écriture du
battement y est comparée à la seconde, arrondie vers le bas : un battement de la même seconde que la prise du verrou ne le
reconnaît pas. Cela ne prouve rien du comportement dans MetaTrader, à éprouver dans le testeur de stratégies puis en démo (AC1-25).

## Programme silencieux : fermer sans fermer à tort

Avec `on_heartbeat_stale: CLOSE_ALL`, le gardien pose `CLOSE_ALL_AND_LOCK` (`LOCK_SET_STALE`) après
`heartbeat_stale_seconds` de silence. Les exemples de mandat restent en `ALERT_ONLY` : alors, cette règle ne pose rien.

1. **Seulement s'il y a quelque chose à fermer** : une position ou un ordre en attente. Si l'un apparaît alors que la
   durée est déjà dépassée, le gardien agit au même passage.
2. **Le temps où le gardien tourne**, sur l'horloge monotone : chaque passage ajoute le temps écoulé depuis le précédent,
   5 s au plus (`SILENCE_STEP_MAX_MS`). L'heure écrite dans le battement ne compte pas : ni une veille du poste, ni un
   recul de l'horloge, ni un vieux fichier trouvé au démarrage ne ferment quoi que ce soit. Le compte part de zéro dans
   `Start` ; un changement de graphique ou de paramètres le garde.
3. **Marché fermé, le compte garde sa valeur**, si les horaires du courtier (`SymbolInfoSessionTrade`) disent fermé pour
   toutes les positions et tous les ordres. Un prix nouveau depuis le passage précédent vaut « ouvert ». Horaires, prix ou
   ticket illisibles : il compte.
4. **Seul un programme en état d'agir remet le compte à zéro** : un battement nouveau, `CONNECTED` ou `DEGRADED`.
   `STARTING`, `STOPPING` et `PAUSED` ne le font pas. Un battement daté du futur ne confirme aucun verrou, mais il prouve
   que le programme écrit : il remet le compte à zéro.

L'alerte `HEARTBEAT_STALE` et l'âge publié suivent toujours l'âge du battement. Le verrou posé ne se lève qu'avec un
document signé, comme les autres.

`tests/guardian_silence_support.py` donne cette règle sous forme exécutable ; `LockRule.mqh` la transcrit, et les cas de
`GuardianSelfTest` sont joués par ce modèle (`tests/unit/test_mql5_guardian_silence_source.py`). Restent à vérifier en
démo : le minuteur du terminal après une veille (**H-GUARD-08**) et les horaires du courtier (**H-GUARD-09**).

## Compte hors couverture : ne rien envoyer, et se taire

Une fermeture désigne sa position par son ticket. Cela suppose le mode de couverture
(`ACCOUNT_MARGIN_MODE_RETAIL_HEDGING`, « Hedge »), comme dans le connecteur, qui refuse la session entière hors de ce
mode.

1. Le mode se lit à chaque passage (`WatchHedging`), puis **juste avant chaque requête** (`SendOnce`, seul endroit d'où
   une requête part). La seconde lecture ne prend ni jeton ni place dans le quota.
2. Un autre mode, ou un mode illisible : aucune fermeture, aucun retrait d'ordre, et aucun état. Une lecture échouée rend
   zéro, soit « compensation », parfois sans erreur : le mode ne compte donc qu'entre deux lectures du même login. Sinon,
   il est dit illisible, et non « pas en couverture ».
3. L'état vieillit alors, et le connecteur refuse toute entrée au bout de 10 s (H-GUARD-02).
4. **Rien n'est définitif.** Le verrou, le battement et le quota restent suivis. Dès qu'une lecture montre de nouveau la
   couverture, une fermeture due part au même passage. Un gardien qui se retirerait sur une lecture fausse ne reviendrait
   pas seul : `OnInit` ne refuse donc pas de le charger pour cette raison.
5. Le journal du terminal dit `ACCOUNT_HEDGING` au premier passage après le chargement et au retour. Hors couverture, il
   dit `ACCOUNT_NOT_HEDGING`, ou `ACCOUNT_MODE_UNREADABLE` si le mode ne se lit pas, dès le premier passage puis tant que
   cela dure. Un même mot ne s'écrit qu'une fois par minute : un retour rapide peut donc ne pas s'y lire, et la dernière
   ligne nommer un état fini. Le terminal ouvre aussi une fenêtre à chaque passage vers l'un de ces deux derniers états.

**Ce que cela ne protège pas** : tant que la couverture n'est pas lue, **le gardien ne protège
rien**. Ni le connecteur ni le gardien ne ferment quoi que ce soit. Seul le stop chez le courtier limite la perte ; une
position sans stop n'est protégée par rien.

`tests/guardian_hedge_support.py` donne cette règle sous forme exécutable. Reste à vérifier en démo que le mode se lit
juste (**H-GUARD-10**).

## Exclusivité : un gardien par identité de compte (décision E4, P2)

L'identité effective du compte est le login **et** le serveur, lus à chaque passage (`AccountInfoInteger`,
`AccountInfoString`). Elle n'est jamais écrite ni journalisée : le gardien n'en garde qu'une empreinte SHA-256, dont les
24 premiers caractères nomment ses variables globales du terminal (`tia_guardian_<empreinte>`).

1. **Bail.** Une variable globale **temporaire** du terminal (`GlobalVariableTemp` : elle disparaît à l'arrêt du
   terminal) porte le bail : `jeton × 2^32 + échéance`, l'échéance en secondes depuis le démarrage du poste
   (`NowMs`, sur `GetTickCount64`, insensible aux changements d'heure), 0 quand le bail est libre. La valeur reste sous 2^52, donc
   exacte dans un double. Durée : **10 s**, renouvelée à chaque passage.
2. **Jeton.** Chaque instance tire une fois son jeton d'un compteur du même compte (`tia_guardian_<empreinte>_n`) ; deux
   instances d'une même session du terminal n'ont jamais le même.
3. **Comparaison-échange seulement.** Le bail ne change que par `GlobalVariableSetOnCondition` : prise d'un bail libre
   ou échu, renouvellement de son propre mot, libération. Une reprise et un renouvellement ne peuvent donc pas réussir
   tous les deux. Aucune écriture inconditionnelle, aucune suppression.
4. **Avant chaque passage, chaque requête et chaque écriture de fichier** (verrou, état), le gardien revendique le bail
   (`ClaimLease`). Sans lui : aucune requête, aucun fichier écrit ; un stop n'est jamais touché, de toute façon.
5. **Second gardien.** Il trouve un bail valide d'un autre jeton : alerte (`Alert`, événement
   `GUARDIAN_NOT_EXCLUSIVE`), n'envoie rien, et attend. Il ne prend le bail que s'il est libre ou échu.
6. **Ancienne instance.** Un titulaire dont le mot a été remplacé (reprise après échéance, valeur inconnue) a perdu
   l'exclusivité **pour de bon** : alerte (`GUARDIAN_EXCLUSIVITY_LOST`), plus aucune requête ni écriture, et il ne touche
   plus à la variable, même libre. Il ne se bat jamais ; le propriétaire le retire.
7. **Redémarrages.** Un changement de graphique ou de paramètres garde l'instance, son jeton et son bail. Un titulaire en
   retard dont le mot est intact le renouvelle : le jeton est le sien. Une instance retirée normalement libère son bail
   (comparaison-échange depuis son propre mot) ; une instance rechargée sans `OnDeinit` laisse un bail que la suivante
   ne prend qu'à l'échéance. Un redémarrage du terminal efface les variables temporaires : tout repart libre.
8. **Changement de compte.** Un autre login ou un autre serveur sous un gardien en marche : il perd l'exclusivité, puis
   se retire, sans toucher au bail de l'ancien compte.
9. Une valeur que la règle n'écrit pas (négative, fractionnaire, jeton nul ou hors limite) n'est jamais reprise.

Hypothèse **H-GUARD-07** (`docs/runbook/xm-facts.md`) : variables globales communes à tous les programmes d'un terminal,
`GlobalVariableSetOnCondition` atomique entre eux, variable temporaire créée à zéro, `GetTickCount64` commun.

Limites :

- Les variables globales appartiennent à **un** terminal (son dossier de données). Deux terminaux connectés au même
  compte ne se voient pas : chacun aurait son gardien. La règle d'exploitation (un compte par terminal, démos A, B et C
  distinctes, `config/compliance.yaml`) l'évite ; le gardien ne le prouve pas.
- Entre la revendication et l'envoi, le bail renouvelé reste valide 10 s : une requête qui part plus de 10 s après sa
  revendication (terminal figé) pourrait croiser un successeur. La revendication est donc refaite juste avant chaque
  envoi.

`tests/guardian_lease_support.py` donne cette règle sous forme exécutable ; `LeaseRule.mqh` la transcrit, et les cas du
script `GuardianSelfTest` sont vérifiés contre elle (`tests/unit/test_mql5_guardian_p1_p2.py`). Cela ne prouve rien du
comportement dans MetaTrader : essai du second gardien à l'étape 5 du protocole de qualification.

## Règles de fabrication

- Source en ASCII, fins de ligne CRLF ; versionnée dans le dépôt ; le `.ex5` compilé n'est pas versionné.
- Écritures de fichiers atomiques : fichier temporaire, puis renommage.
- Aucun secret, aucune requête réseau depuis l'EA.
- Paramètres d'entrée documentés en tête de fichier ; version `ea_version` écrite dans l'état.

## Tests

- `tests/unit/test_mql5_guardian_source.py` relit la source : ni réseau, ni DLL, ni ouverture, ni déplacement de stop,
  noms de champs conformes aux contrats. Il ne compile rien.
- `tests/unit/test_mql5_guardian_p1_p2.py` relit la part de requêtes (9 + 9) et l'exclusivité ;
  `tests/unit/test_guardian_lease_model.py` éprouve le modèle du bail : course à la prise, second gardien refusé, reprise
  à l'échéance, redémarrage avec son propre jeton, ancienne instance bloquée avant chaque envoi, changement de compte.
- `tests/unit/test_guardian_quota_model.py` éprouve le modèle du quota (Q1 à Q17, Q12-bis, Q15-S, Q17-S, Q25-S) :
  jamais plus de 9 requêtes sur 60 s glissantes, à travers les redémarrages et les successions de gardiens ;
  `tests/unit/test_mql5_guardian_quota_source.py` relit `QuotaRule.mqh`, son auto-test et l'Expert : journal écrit
  avant l'unique envoi, décision à chaque prise de bail, horloge unique, constat.
- `tests/unit/test_guardian_lock_model.py` éprouve le modèle du verrou au protocole 2, dont un verrou effacé sans avoir
  été vu pendant un autre arrêt de même niveau ; `tests/unit/test_mql5_guardian_protocol_2.py` relit la source contre les
  exemples de `tests/fixtures/guardian_protocol_2/` ; `tests/unit/test_guardian_artifact.py` éprouve la preuve de
  l'artefact.
- `tests/unit/test_guardian_silence_model.py` éprouve le modèle du programme silencieux : terminal démarré le premier,
  veille, marché fermé, démarrages répétés, rien à fermer ; `tests/unit/test_mql5_guardian_silence_source.py` relit sa
  transcription, son câblage dans l'Expert et son auto-test.
- `tests/unit/test_guardian_hedge_model.py` éprouve le modèle du mode du compte : aucune requête hors couverture, mode qui
  change juste avant l'envoi, reprise au retour ; `tests/unit/test_mql5_guardian_hedge_source.py` relit son câblage.
- Compilation dans MetaEditor, puis script `GuardianSelfTest` : **à faire, avec l'accord du propriétaire** (le terminal de
  ce poste est le sien).
- Testeur de stratégies : compilation, absence d'erreurs, comportement du verrou sur données historiques, dont verrou
  effacé avant et après reconnaissance, affaibli, illisible, levé après confirmation, battements absents ou anciens.
- Procédure manuelle en démo (AC1-25) : battement de cœur interrompu, verrou posé, position ouverte pendant le verrou,
  export du calendrier ; résultats consignés dans le rapport de porte 1.
