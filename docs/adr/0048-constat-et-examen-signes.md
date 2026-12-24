# ADR 0048 — Constat et examen signés par le propriétaire : une déclaration, jamais une preuve du courtier

Statut : **acceptée** le 2026-12-19, à la fusion de la n°137 par le propriétaire ; version 1.3, proposée le 2026-12-18
(chantier 1), documentation seule : la fusion valait adoption. Numéro attribué par la coordination le 2026-12-18 à
13:17Z. La v1.1 a changé la règle de délai (§ 1,
« Délai ») et ajouté ses tests. La v1.2 porte les décisions du propriétaire du 2026-12-18 à 16:52 : 0048-T (la
tolérance `SIGNED_ISSUE_TOLERANCE` vaut 5 minutes, § 1) et 0048-FIN (les entrées restent bloquées tant que l'issue
reste inconnue, « Conséquences »). La v1.3, du 2026-12-19, précise à la demande du propriétaire que le stop serveur
réduit la perte sans la garantir et que le gardien ne protège encore rien (« Conséquences »). **Aucun contrat, aucune
migration, aucun test exécutable et aucun code avant la fusion de cette ADR** ; ensuite le code, tests d'abord.

Applique la décision du propriétaire du 2026-12-18 à 11:40 : « 173-Q2/Q4 : OUI pour les documents signés, sans qu'un
constat humain puisse remplacer une preuve du courtier ou rouvrir prématurément les entrées ». Applique C11 (texte du
2026-12-18 à 07:10) : « une décision manuelle ne doit pas faire disparaître du calcul des risques une exposition dont
l'issue demeure inconnue ». C11 est décidé par ce texte de 07:10 ; celui de 11:40 le précise par la phrase citée
plus haut. Cette ADR ne le remet pas en question. Précise les ADR 0005, 0008, 0023 et 0036. À grouper avec l'ADR 0043
pour la montée de version de `SignedEnvelope` (§ 1). Répond aux questions n°2 et n°4 de la proposition 1.7.3 v3.

## Contexte

Deux situations demandent l'avis du propriétaire, parce que la lecture du courtier ne suffit pas à trancher.

1. **Issue inconnue (n°2).** Une commande est `UNKNOWN`, et la réconciliation conclut `PROBABLE` ou `AMBIGUOUS`, ou ne
   trouve aucune trace persistante. Le propriétaire consulte son terminal ou son relevé et dit ce qu'il constate.
2. **Exécution découverte après coup (n°4).** Le balayage du compte trouve chez le courtier une trace que la base nie
   (`FINAL_COMMAND`, `CLOSED_COMMAND`, `OTHER_ACCOUNT`, `UNKNOWN_TRACE`). Le compte bloque ses entrées. Le propriétaire
   examine la trace et dit ce qu'il en a fait.

Aujourd'hui, le constat passe par `OutstandingBook.resolve` (C11), en mémoire. L'examen n'existe pas encore : il est
prévu par le 1.7.3. Hors données simulées, rien ne dit qui a parlé : une commande locale ne prouve pas son auteur.

## Décision

### 1. Deux documents signés, une seule montée de version de l'enveloppe

| Contrat | Version | Changement |
| --- | --- | --- |
| `OutcomeFinding` | nouveau, v1 | Constat d'issue (§ 2) ; signé par une clé `owner-*` seulement |
| `ContradictionReview` | nouveau, v1 | Examen d'une contradiction (§ 3) ; signé par une clé `owner-*` seulement |
| `SignedEnvelope` | version suivante, la même que celle de l'ADR 0043 si les deux atterrissent ensemble ; sinon tête + 1 à l'atterrissage, attribuée par la coordination | La liste fermée des types admet les deux documents. `envelope_version` reste 1 : toute enveloppe existante reste valide telle quelle (précédent de l'ADR 0036) |

Les deux documents entrent dans `SIGNER_ROLE_BY_DOC_TYPE` (`owner`), `KNOWN_SIGNED_VERSIONS` et la liste des contrats
figés. Les schémas sont exportés dans le même changement.

Règles communes (mécanisme de l'ADR 0036 et de l'ADR 0043) :

- **Usage unique.** Chaque document a un identifiant consommé une seule fois. Rejoué, il est refusé.
- **Durée courte.** Il est valable 24 heures au plus, selon la règle exacte ci-dessous. Périmé, il est refusé et inscrit
  comme tel, pour toujours.
- **Démo seulement.** `scope` vaut `DEMO`. Le mode réel reste verrouillé (ADR 0006).
- **Aucun numéro de compte ni serveur dans le document.** Le document cite le compte par `account_ref` et se lie à ce que
  le propriétaire a vu par une empreinte calculée par le contrôle, qui couvre aussi le login et le serveur.
- **Sur données simulées**, la commande locale non signée reste permise, sur une base de type `SIMULATION` seulement
  (1.7.3). Toute autre base exige le document signé.

**Délai (v1.1).** Trois instants, et une seule horloge de référence :

- `issued_at` et `valid_until` sont déclarés par le poste du propriétaire. Ils sont signés, mais ne servent jamais seuls à
  compter le délai (ADR 0023) ;
- `R`, l'instant d'**enregistrement** : l'heure du VPS au moment où le service reçoit le document, écrite en même temps que
  l'empreinte de l'enveloppe, une seule fois ;
- `N`, l'heure du VPS au moment de la **consommation** (application du constat ou de l'examen).

L'heure du VPS est celle que l'ADR 0023 contrôle contre l'heure du serveur MT5 (`ServerClockSample`). Le document est
refusé dans chacun des cas suivants, vérifiés dans cet ordre :

1. **à la lecture du contrat** : `valid_until ≤ issued_at`, ou `valid_until − issued_at > 24 h` ;
2. **à l'enregistrement** : `issued_at > R + T`, où `T` est la tolérance d'avance du poste, constante nommée
   `SIGNED_ISSUE_TOLERANCE`, fixée à **5 minutes** (décision 0048-T du propriétaire, 2026-12-18 à 16:52 ; l'ADR 0023
   ne fixe aucun nombre) ; ou bien l'écart d'horloge du VPS dépasse le seuil de surveillance de l'ADR 0023 ;
3. **à la consommation** :
   - `N ≥ min(valid_until, R + 24 h)` : refus `EXPIRED`, inscrit pour toujours ;
   - `N < R` (horloge du VPS revenue en arrière) : refus, sans rien inscrire comme consommé ;
   - écart d'horloge du VPS au-delà du seuil de surveillance : refus.

Les bornes sont strictes : à `N = min(valid_until, R + 24 h)` exactement, le document est déjà périmé. Un document signé
longtemps avant d'être envoyé meurt par `valid_until` ; un document envoyé tôt meurt par `R + 24 h`. Un document inscrit
`EXPIRED` ne revit jamais, même si l'horloge recule ou après un redémarrage.

### 2. `OutcomeFinding` : le constat d'issue

| Champ | Type | Rôle |
| --- | --- | --- |
| `finding_id` | `UUID` | identifiant, consommé une seule fois |
| `issued_at`, `valid_until` | `UtcDatetime` | `valid_until − issued_at ≤ 24 h` |
| `scope` | `Literal["DEMO"]` | la démo seulement |
| `account_ref` | contrat existant | compte de la commande |
| `command_id` | `UUID` | la commande `UNKNOWN` visée |
| `reading_seq`, `reading_sha256` | entier, `Sha256Hex` | la dernière lecture enregistrée, celle que le propriétaire a vue, et son empreinte |
| `declared_outcome` | `FILLED`, `PARTIALLY_FILLED`, `PENDING`, `NOT_EXECUTED` ou `NOT_ESTABLISHED` | l'issue que le propriétaire déclare |
| `order_ticket` | entier ou rien | le ticket retenu parmi les candidats de la lecture ; rien pour `NOT_EXECUTED` et `NOT_ESTABLISHED` |
| `evidence` | `ShortText`, non vide | la preuve consultée, en clair, jamais un secret |

**Ce que le constat fait.**

- Il **consigne l'issue déclarée** : le document est archivé, le constat entre au journal avec son auteur et sa preuve.
- **Il n'écrit aucune transition.** La commande reste `UNKNOWN`. Seule une preuve du courtier fixe son issue (§ 4).
- Il ne s'applique qu'après une **lecture neuve** de la commande, faite après l'échéance plus 60 s (H-XM-HISTORY-LAG),
  identique à celle que cite le document. Une lecture qui établit l'issue l'emporte : elle est appliquée, le constat
  reste en trace, et une alerte signale tout écart. Une lecture différente écarte le constat, et le propriétaire signe
  de nouveau.
- La passerelle **continue de lire** une commande déclarée. Une preuve ultérieure du courtier l'emporte toujours,
  conforme ou contraire au constat ; l'écart est consigné et alerté.
- Un seul constat s'applique par commande ; un constat écarté avant d'être appliqué n'en compte pas. Ensuite, seule
  une preuve du courtier la règle.

**Ce que le constat ne fait pas : il ne rouvre pas les entrées.** Tant que le courtier n'a pas fixé l'issue :

| Commande déclarée | Ce qui continue de refuser les entrées du compte |
| --- | --- |
| Entrée (ordre au marché ou en attente) | `ENTRY_UNSETTLED` : l'entrée reste sans issue certaine, le Risk Engine refuse toute nouvelle entrée sur le compte (C11) |
| Fermeture ou réduction | La sortie reste due : aucune nouvelle entrée sur le compte (173-Q3, décidée le 2026-12-18 à 11:40) |
| Déplacement de stop | Le déplacement suivant reste retenu (C11). Les entrées ne dépendent que des faits lus : le stop de la position se relit chez le courtier, et une issue inconnue ne peut que le resserrer |
| Annulation d'un ordre en attente | L'ordre compte comme actif tant que le courtier ne montre pas sa fin (règle de couverture, ADR 0040, PR n°93) |

### 3. `ContradictionReview` : l'examen d'une exécution découverte après coup

| Champ | Type | Rôle |
| --- | --- | --- |
| `review_id` | `UUID` | identifiant, consommé une seule fois |
| `issued_at`, `valid_until` | `UtcDatetime` | `valid_until − issued_at ≤ 24 h` |
| `scope` | `Literal["DEMO"]` | la démo seulement |
| `account_ref` | contrat existant | compte du bail qui a vu la trace |
| `kind`, `order_ticket`, `seen_state` | contrats du 1.7.3 | la contradiction exacte (clé de `outcome_contradictions`, sans login ni serveur) |
| `contradiction_sha256` | `Sha256Hex` | empreinte de la ligne vue par le propriétaire, où l'identifiant au hasard du compte (ADR 0055) remplace le login et le serveur |
| `declared_action` | `CLOSED_BY_OWNER`, `ATTRIBUTED` ou `NO_EXPOSURE` | ce que le propriétaire a fait ou constaté : position fermée par lui, trace attribuée à une commande connue, trace sans exposition |
| `evidence` | `ShortText`, non vide | la preuve consultée |

**Ce que l'examen fait.** Il consigne la déclaration du propriétaire sur la contradiction. Il ne lève le blocage des
entrées du compte que si une **lecture neuve du courtier**, faite après son enregistrement, montre que la trace ne porte
plus d'exposition inconnue :

- l'ordre est fini et aucune position ne vient de lui (`ENDED`, ou position absente) ;
- ou l'exposition est rattachée au registre par une commande connue, avec son issue établie par le courtier.

Si la trace porte encore une exposition (position ouverte, ordre actif), l'examen est consigné et **le blocage reste**.
Le propriétaire peut fermer la position depuis son terminal ou la laisser à une sortie du système ; la lecture qui
suit prouve la fin. Une nouvelle exécution de la même trace (`EXECUTED` après `ACTIVE`) est un fait nouveau : nouvelle
ligne, nouvelle alerte, nouveau blocage, et un nouvel examen.

### 4. Ce qui compte comme preuve du courtier

Une issue est fixée par le courtier quand une lecture de l'historique, des positions et des ordres, faite par la
passerelle sous son bail, conclut un état sûr :

- `FILLED`, ou `PARTIALLY_FILLED` final (ADR 0045) ;
- `PENDING`, pour un ordre en attente encore actif ;
- `NOT_EXECUTED`, quand l'historique couvre la période de la commande et ne montre aucune trace (couverture du 1.7.3).

Un constat, un examen, une signature, une absence de réponse ou un délai écoulé ne sont jamais une preuve du courtier.

### 5. Invariants

1. Un document signé ne change jamais l'état d'une commande. Seule une lecture du courtier le change.
2. Aucune exposition dont l'issue reste inconnue ne sort du calcul des risques, quel que soit le document.
3. Aucune sortie n'est retenue par un constat, un examen, leur absence ou leur refus. Les fermetures, réductions, stops
   resserrés, annulations, l'arrêt d'urgence et le gardien ne les lisent jamais.
4. Le doute refuse les entrées : document illisible, signature fausse, empreinte qui ne correspond plus, lecture neuve
   impossible.
5. Rien ne signe, ne renouvelle ni ne redemande à la place du propriétaire. Sans document, l'état dure.

## Conséquences

- **Une issue que le courtier ne fixe jamais bloque les entrées du compte sans fin** (décision 0048-FIN du
  propriétaire, 2026-12-18 à 16:52 : les entrées restent bloquées tant que l'issue reste inconnue). C'est le cas d'une
  entrée dont l'historique reste ambigu. Les sorties restent libres : un document signé ne bloque jamais à lui seul
  une sortie. Le stop serveur réduit la perte sans la garantir : un écart de cours, une interruption du serveur ou la
  fermeture du marché peuvent le faire exécuter au-delà de son prix. Le gardien n'est ni chargé ni qualifié à la date
  de cette ADR : il ne protège encore rien. La mise en quarantaine d'un compte définitivement ambigu viendra par un
  texte distinct, soumis au propriétaire. **Cette ADR ne contient aucune règle de quarantaine**, ni aucune autre
  règle qui rouvrirait les entrées sans preuve du courtier.
- Le constat garde un rôle : il trace ce que le propriétaire a vu et dit, il arrête la répétition des alertes pour la
  même commande, et il sert de référence quand le courtier fixe plus tard l'issue (accord ou écart consigné).
- C11 reste juste. Seul change le support du constat hors données simulées : un document signé au lieu d'une commande
  locale.
- Code (après la fusion de cette ADR, tests d'abord) : contrats et schémas ; vérification à la consommation
  (signature, usage unique, délai, empreinte, lecture neuve) ; tables du 1.7.3 complétées de l'enveloppe signée ; commande locale qui calcule les
  empreintes et prépare le document, que le propriétaire signe lui-même.
- La migration reste celle du 1.7.3, après D11. Aucune autre migration.
- Ces documents doivent exister avant le premier ordre de démo.

### Tests exigés avant fusion

| Cas | Attendu |
| --- | --- |
| `valid_until − issued_at` à 24 h tout juste, puis à 24 h et 1 s ; `valid_until ≤ issued_at` | Accepté, puis refusé ; refusé |
| `issued_at` à `R + 5 min` tout juste, puis à `R + 5 min + 1 s` | Accepté, puis refusé à l'enregistrement |
| Consommation à `min(valid_until, R + 24 h) − 1 s`, puis à cette borne exacte, des deux côtés du minimum (`valid_until` avant `R + 24 h`, et l'inverse) | Consommé ; `EXPIRED` inscrit |
| Consommation avec `N < R` ; écart d'horloge du VPS au-delà du seuil | Refus, rien de consommé |
| `EXPIRED` inscrit, puis horloge reculée, puis redémarrage | Toujours refusé |
| Document rejoué, périmé, signé par une autre clé, d'un autre compte, d'une autre commande ou d'une autre contradiction | Refus avec son code ; rien de consigné comme appliqué |
| Empreinte de la lecture ou de la contradiction qui ne correspond plus | Refus ; nouveau document |
| Constat sur une entrée, quel que soit `declared_outcome` | Commande `UNKNOWN` ; `ENTRY_UNSETTLED` ; entrées refusées |
| Constat sur une fermeture | Sortie due ; entrées refusées ; aucune seconde fermeture à l'aveugle |
| Lecture neuve qui établit l'issue, conforme puis contraire au constat | Transition écrite ; constat en trace ; alerte sur l'écart |
| Preuve du courtier qui arrive après le constat, avant et après un redémarrage | Elle l'emporte |
| Examen d'une trace dont la position est encore ouverte | Consigné ; blocage maintenu |
| Examen, puis lecture qui montre la position fermée | Blocage levé |
| Même trace vue `ACTIVE`, examinée, puis `EXECUTED` | Nouvelle ligne, nouveau blocage |
| Document sur une base non `SIMULATION` sans signature | Refus |
| Fermeture, réduction, stop resserré, annulation, arrêt d'urgence pendant tout ce qui précède | Aucun refus dû aux constats ou examens |
| Login ou serveur dans un document, une sortie ou un journal | Jamais |

## Alternatives écartées

- **Commande locale qui nomme son auteur** : elle ne prouve pas qui a parlé ; recommandée seulement sur données
  simulées.
- **Le constat règle la commande** (état final `FAILED` ou `FILLED`) : c'était la v1 du 1.7.3 ; un ordre réellement
  exécuté pouvait passer inaperçu et rouvrir les entrées.
- **Compter le pire cas** (volume et stop de la commande) pour rouvrir les entrées malgré l'issue inconnue : c'est un
  changement de règle du Risk Engine, hors de cette ADR ; il demanderait une note et une décision du propriétaire.
- **Un seul document pour le constat et l'examen** : ils visent des objets différents (une commande, une trace sans
  commande) et des clés différentes.
- **Étendre `RearmDocument` ou `EntryResumeDecision`** (ADR 0043) : portées et journaux différents.
