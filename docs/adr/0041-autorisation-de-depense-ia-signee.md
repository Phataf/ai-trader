# ADR 0041 (numéro provisoire) — Autorisation de dépense d'IA signée par le propriétaire

Statut : **proposée** le 2026-12-08 par le chantier 3, **amendée le 2026-12-13** (texte seul) d'après les préférences
du propriétaire du 2026-12-12, puis ses cinq orientations du 2026-12-13. Texte final soumis à sa validation, avec les
écarts et la faisabilité en fin de document. Le 2026-12-13, le propriétaire a **accepté
l'orientation**, avec la publication quotidienne et l'arrêt à 26 heures comme premier mode seulement, et demandé une
solution continue indépendante (ajoutée le 2026-12-14). Les contrats, la migration et le texte définitif restent soumis à
un accord coordonné : aucun code, contrat, clé ni migration n'en dépend d'ici là. Le numéro est fixé à l'acceptation.

Complète les ADR 0019 (frugalité), 0023 (documents signés), 0033 (points de contrôle), 0036 (décisions de statut
signées) et 0037 (contrats des modèles).

**Le budget payant reste à zéro**, même si des crédits existent chez un fournisseur : un crédit est un moyen de
paiement, jamais une autorisation. Accepter cette ADR n'autoriserait aucune dépense.

## Contexte

L'autorisation de dépense d'IA payante (`config/models/authorization.yaml`) vaut 0, par décision du propriétaire du
2026-12-07. Chaque plafond effectif vaut `min(politique, autorisation)`. La phase 1, en place, refuse toute
autorisation absente, illisible, datée dans le futur ou **positive**, et vérifie avant toute écriture.

Une empreinte acceptée localement rend un changement détectable, sans l'empêcher. Il faut un lien vérifiable entre la
décision du propriétaire, la configuration déployée et l'installation qui dépense.

Préférences du propriétaire (2026-12-12) : une clé réservée à la dépense d'IA, tenue hors du poste et distincte de
`owner-2026` ; 30 jours au plus ; une révocation monotone ; un lien avec l'installation ; l'anti-rejeu ; aucune clé
créée sans lui.

Orientations du propriétaire (2026-12-13) :
1. une clé dédiée, hors du poste **et du VPS**, sur un appareil qu'il désigne avant toute création ;
2. un support indépendant pour la révocation, amovible au départ, sans promettre une révocation à distance quand il est
   débranché ;
3. 7 jours pour la première autorisation éventuelle, 30 au plus, jamais de renouvellement automatique ;
4. un plafond chez le fournisseur qui bloque réellement, préalable obligatoire ;
5. `owner-2026` coupe seulement.

Il demande aussi une révocation monotone hors de la base et liée à l'installation, le contrôle du zéro avant chaque
appel, et un cache de 15 minutes au plus, sous conditions.

Trois constats faits dans le code et les runbooks le 2026-12-13 motivent l'amendement :
- `owner-2026` est conservée, chiffrée, sur le poste (`C:\TraderIA-Secure`, `docs/runbook/cle-proprietaire.md`). La
  première version de cette ADR, qui acceptait toute clé `owner-*`, ne tenait donc pas la clé hors du poste ;
- le journal d'audit des services est dans PostgreSQL (ADR 0033, §3). Il recule avec la base lors d'une restauration
  et ne peut pas servir de second témoin ;
- un point de contrôle signé ne contient qu'une séquence et une empreinte : il prouve qu'une révocation manque, sans
  permettre de la retrouver.

## Décision proposée

Principe : **refus par défaut**. Une vérification qui échoue, ne peut pas être faite ou porte sur un état incomplet
rend l'IA payante refusée. Couper est toujours plus facile qu'autoriser. Tous les instants sont en UTC.

### 1. Une clé et un rôle réservés à la dépense

| Document | Rôle du signataire | Effet possible |
| --- | --- | --- |
| `ModelSpendAuthorization` (nouveau) | `aispend` (nouveau) | Autoriser un montant, ou l'annuler (montant nul) |
| `ModelSpendRevocation` (nouveau) | `owner` | Révoquer seulement : aucun champ de montant |
| Tous les types existants | inchangé (`owner` ou `gate`) | inchangé |

- **Table modifiée** : `SIGNER_ROLE_BY_DOC_TYPE` (`src/traderia/core/contracts/documents.py`), avec une ligne par
  nouveau type. L'enveloppe refuse déjà une clé dont l'identifiant ne commence pas par le rôle du type. Une clé
  `owner-*` ne peut donc pas signer une autorisation de dépense, ni une clé `aispend-*` signer autre chose.
- **Nom `aispend-AAAA-MM`, sans tiret interne** : le chargeur des clés et `traderia keys generate` lisent le rôle
  avant le premier tiret. `ai-spend-2027-01` y serait lu comme un rôle `ai`, inconnu, donc refusé. Le nom sans tiret
  évite de modifier cette règle de sécurité.
- **Octets distincts** : la clé publique `aispend-*` est refusée si ses octets égalent ceux d'une clé `owner-*`,
  `gate-*` ou `ckpt-*`. Sans ce contrôle, copier `owner-2026.pub` sous un autre nom suffirait à réunir les rôles.
  C'est la règle déjà appliquée aux clés `ckpt-*` (`ensure_distinct_keys`).
- La clé privée `aispend-*` n'est jamais présente sur le poste de travail, le VPS ou toute machine qui dépense, même
  chiffrée. Le propriétaire **désigne l'appareil par écrit avant** de créer la clé ; sans cette désignation, pas de clé.

### 2. Contenu signé de l'autorisation

- `document_id` (`uuid7`), `issued_at`, `valid_from`, `valid_until` ;
- `daily_usd` : `Decimal`, positif ou nul ;
- `deployment_id` : l'installation visée (§4) ;
- `policy_sha256` : l'empreinte de `config/models/budget.yaml` ;
- `gateway_ref` et le rôle de base autorisé à dépenser ;
- `sequence` : entier strictement croissant **pour une clé et une installation** (§5) ;
- `provider_cap_usd`, sa période, la date où le propriétaire l'a constaté, et `provider_cap_blocking`, qui doit être vrai.
  Le contrat refuse une autorisation positive sans ces champs, ou avec une simple alerte à la place d'un blocage.

Le plafond du fournisseur est une **attestation signée** : le système ne peut pas le vérifier lui-même. À la signature,
l'outil affiche la perte maximale par période, c'est-à-dire ce plafond, qui tient même si le poste est compromis.

Le type et la version du document sont déjà dans les octets signés par l'enveloppe : une signature faite pour un autre
type ou une autre version est refusée.

### 3. Durée : 30 jours, maximum dur

- Le contrat fixe `MAX_MODEL_SPEND_VALIDITY = 30 jours` (30 × 24 h) et refuse tout document où
  `valid_until - issued_at` la dépasse, ou où `valid_from` précède `issued_at`. La durée part de `issued_at`, et non
  de `valid_from` : une autorisation signée pour un mois lointain est donc refusée elle aussi.
- La configuration porte `max_validity_calendar_days`, de 1 à 30 : elle ne peut que **réduire** la durée. Une valeur
  supérieure est refusée au chargement, jamais ramenée à 30 en silence.
- `issued_at` est déclarée par le signataire. L'inscription exige donc aussi que l'échéance soit à 30 jours au plus de
  l'instant de réception.
- **Première autorisation : 7 jours au plus.** L'inscription refuse une durée plus longue si aucune autorisation n'est encore
  inscrite pour cette clé et cette installation. Une nouvelle clé ou une base restaurée repart donc à 7 jours.
- Aucun renouvellement automatique : à l'échéance, l'autorisation vaut 0.
- **Horloge reculée** : si l'heure du poste précède le dernier instant inscrit en base ou chez le témoin, l'IA payante
  est refusée. Sinon, reculer l'horloge ferait revivre une autorisation échue.

### 4. Identifiant d'installation

**Création.** Un `uuid7` créé une seule fois par installation, par une commande d'administration explicite, jamais par
la passerelle ni au démarrage d'un service. Il n'est pas secret.

**Emplacement.** Il n'est pas dans la configuration versionnée, que deux installations du même dépôt partageraient. Il
est inscrit à deux endroits, qui doivent concorder :
- dans la base : table `tia.deployment_identity`, en ajout seul, avec l'empreinte de la base au moment de la création
  (identifiant du serveur PostgreSQL et numéro interne de la base) ;
- sur l'hôte, hors de la base : dans le coffre du compte de service, lié à cette machine par DPAPI.

Une ligne n'est jamais réécrite ni supprimée.

| Situation | Ce qui ne concorde plus | Effet |
| --- | --- | --- |
| Sauvegarde restaurée dans une autre base du même serveur | Numéro interne de la base | Refus |
| Sauvegarde restaurée sur un autre serveur | Identifiant du serveur | Refus |
| Copie physique de la base sur une autre machine | Coffre de l'hôte absent ou différent | Refus |
| Retour en arrière de la même base, sur place | Rien ici : c'est le témoin qui le voit (§5) | Refus |
| Clone complet de la machine, coffre compris | Rien localement | Refus au premier écart de registre chez le témoin ; **non détecté avant** |

**Reprise.** Une base restaurée ou déplacée reçoit un **nouvel** identifiant, ajouté après l'ancien. Les anciennes
autorisations visent l'ancien et ne valent plus rien : il faut une nouvelle autorisation signée. Les révocations, elles,
restent valables partout (§6), et le nouvel identifiant n'est créé que si le registre des révocations est complet.

**Migration.** L'identité demande sa propre migration, séparée de celle du registre (§5), avec un numéro fixé à
l'arrivée sur `main`.

Hypothèse à vérifier sur une base jetable : l'identifiant du serveur (`pg_control_system()`) est lisible par un rôle
sans privilège, et change bien lors d'une restauration logique sur un autre serveur.

### 5. Anti-rejeu et second témoin hors de la base

**Registre en base**, en ajout seul et chaîné (ADR 0033). Deux flux y conservent l'enveloppe signée complète : les
autorisations, par installation, et les révocations, communes à toutes. Une fonction `SECURITY DEFINER` refuse une
séquence inférieure ou égale à la dernière inscrite pour la même clé et la même installation. L'autorisation en vigueur
est la dernière inscrite, si elle est encore valide et non révoquée.

**Second témoin**, hors de la base et hors du poste : le dépôt indépendant de l'ADR 0033 (`--offsite-sink`), qui refuse
déjà tout recul. Il reçoit à chaque inscription :
- le point de contrôle signé de chaque flux (`ckpt-*`) ;
- **une copie des enregistrements eux-mêmes**, sans secret. Le point de contrôle seul prouverait qu'une révocation
  manque sans permettre de la rétablir. C'est un ajout à l'ADR 0033, à valider avec celle-ci.

| Base et témoin | IA payante |
| --- | --- |
| Égaux, témoin récent | Admise, si tout le reste est valide |
| Base plus courte que le témoin, ou différente | Refusée : base restaurée ou altérée |
| Base en avance sur le témoin (publication interrompue) | Refusée jusqu'à la publication, qui peut être relancée sans risque |
| Témoin absent, illisible ou plus vieux que `max_age_hours` (26 h aujourd'hui) | Refusée |

Le registre du témoin porte l'identifiant de l'installation : le support d'une autre installation est refusé.

**Avec un support amovible, au départ.** Il est branché par le propriétaire pour une période d'essai, puis débranché.
- Débranché, il ne répond plus : l'IA payante s'arrête au contrôle complet suivant, en 15 minutes au plus. Le retirer est
  donc aussi un moyen de couper.
- **Aucune révocation à distance n'est promise** : une révocation signée ailleurs n'a d'effet qu'une fois apportée. Dans
  l'intervalle, ce sont le fichier nul, l'échéance et le plafond du fournisseur qui protègent.
- Branché et inscriptible, il n'est plus indépendant du poste. Un support à **interrupteur de protection en écriture** est
  donc exigé : inscriptible le temps d'une publication, en lecture seule ensuite.
- **Une publication manuelle par jour est nécessaire.** L'âge du témoin se compte depuis la dernière publication, pas depuis
  le branchement : 26 h après elle, l'IA payante s'arrête, même si le support est resté branché. Un essai de 7 jours
  demande donc au propriétaire, chaque jour, de déverrouiller l'écriture, publier, puis reverrouiller. Un oubli coupe, il
  n'ouvre rien.
- Une IA payante en continu demande un dépôt distant en ajout seul : voir « Fonctionnement continu ». Décision distincte.

Une autorisation exige l'accord **des deux** témoins. Une révocation connue **d'un seul** suffit à couper. Le registre
n'est jamais raccourci pour rétablir l'accord : on rétablit la base à partir d'une sauvegarde au moins aussi récente
que le témoin, ou à partir des enregistrements copiés.

### 6. Couper et révoquer

| Moyen | Qui | Effet |
| --- | --- | --- |
| Fichier d'autorisation nul, **sans signature** | Tout administrateur du poste | Coupe dès l'appel payant suivant, sans délai (§7) |
| Plafonds nuls inscrits en base | `tia_ops` | Coupe dès la réservation suivante, même si la passerelle est ancienne |
| Autorisation de montant nul, signée | `aispend-*` | Annule durablement les autorisations antérieures de cette clé pour cette installation |
| `ModelSpendRevocation`, signée | `owner-*` | Révoque une autorisation précise, ou **une clé `aispend-*` entière** |

**Clé `aispend-*` perdue ou volée :**
1. couper tout de suite, par le fichier nul et les plafonds nuls ;
2. signer avec `owner-*` une révocation de la clé entière. Elle vaut pour toutes les installations, sans séquence à
   comparer : un voleur qui signerait une séquence plus élevée n'y gagnerait rien ;
3. retirer la clé publique de `config/keys/` par une PR ;
4. créer une nouvelle clé plus tard, si le propriétaire le décide. Un identifiant ou des octets révoqués ne sont jamais
   acceptés de nouveau.

Une révocation est **définitive** : aucun document ne l'annule. Comme `owner-2026` est sur le poste, celui qui la
volerait pourrait couper la dépense d'IA, jamais l'autoriser.

### 7. Chaîne de vérification

L'IA payante est refusée si un seul de ces points échoue :
1. signature, rôle et clé : `aispend-*`, connue, distincte des autres, non révoquée ;
2. période en cours, 30 jours au plus, horloge non reculée ;
3. installation : base, coffre de l'hôte et document concordants ;
4. politique, passerelle et rôle de base égaux à ceux signés ;
5. séquence, registre et témoin concordants, témoin récent.

**Avant chaque appel payant, sans délai ni mémoire d'un résultat précédent**, la passerelle lit :
- le fichier d'autorisation : nul, absent ou illisible, il coupe ;
- les plafonds inscrits en base, dans la réservation elle-même : nuls, ils coupent ;
- les révocations inscrites en base, y compris celle de la clé ;
- l'échéance de l'autorisation et l'heure, qui ne doit pas avoir reculé.

**Le contrôle complet** (signature, installation, chaîne des registres, témoin hors du poste) est plus coûteux. Il a
lieu à l'inscription, au démarrage de la passerelle, puis avant un appel payant dès que le dernier contrôle réussi a
plus de `full_check_max_age_minutes`. Maximum dur proposé : **15 minutes**, que la configuration peut seulement réduire.
Un contrôle complet qui échoue coupe aussitôt ; le résultat précédent ne sert plus.

Le résultat n'est réutilisé que si **toutes** ces conditions tiennent ; sinon le contrôle complet est refait avant l'appel :
- même processus : rien n'est écrit sur disque ni partagé, et un redémarrage repart de zéro ;
- mêmes empreintes du fichier d'autorisation, de la politique et des clés publiques ;
- même tête des deux registres en base, même installation, même rôle de base ;
- échéance non atteinte, témoin encore assez récent, horloge non reculée ;
- le montant réservé tient dans l'autorisation vérifiée.

Ce délai ne concerne donc jamais une coupure faite sur le poste. Il ne joue que pour une révocation connue du seul
témoin, qui est vue en 15 minutes au plus. Un appel déjà parti n'est pas interrompu : sa dépense est bornée par sa
réservation.

La passerelle revérifie la signature elle-même à partir de l'enveloppe conservée :
la base ne sait pas vérifier Ed25519, et une ligne écrite directement par `tia_ops` ne vaut pas autorisation.
`record_model_budget_caps` consigne le `document_id` et l'empreinte du document signé, et refuse un plafond payant
positif sans autorisation inscrite.

### 8. Création de la clé : procédure pour plus tard

**Rien n'est exécuté maintenant.** Le propriétaire seul la lance, après l'acceptation de l'ADR, la fusion du code et sa
décision de créer la clé :
1. prendre un autre appareil que le poste qui dépense, à jour, chiffré, et déconnecté du réseau pendant l'opération ;
2. avoir désigné cet appareil par écrit au préalable (§ 1) ; y installer la version publiée du dépôt, puis créer la clé avec `traderia keys generate`, sous l'identifiant
   `aispend-AAAA-MM`. Le propriétaire saisit lui-même la phrase de passe, différente de celle de `owner-2026`, et ne la
   donne à personne, ni à une IA ;
3. noter sur papier l'empreinte de la clé publique, et faire deux sauvegardes chiffrées hors ligne ;
4. ne sortir de l'appareil **que** la clé publique. L'ajouter à `config/keys/` par une PR et comparer l'empreinte au
   papier ;
5. signer sur cet appareil, et ne transporter que le document signé vers le poste.

Une répétition avec des clés éphémères, sur une base jetable et avec un montant nul, précède tout usage réel.

## Fonctionnement continu, 24 heures sur 24

**Statut : proposition demandée par le propriétaire le 2026-12-13, non acceptée.** Aucun service n'est choisi, ouvert ni
contacté. La publication manuelle quotidienne avec arrêt à 26 heures (§ 5) est un **premier mode seulement** : aucun usage
continu n'est permis tant que ce qui suit n'est pas accepté, construit et prouvé.

### Le problème

Le support amovible est indépendant parce que le propriétaire le débranche. En continu, il faudrait le laisser branché :
le poste pourrait alors le réécrire, et il ne prouverait plus rien. Allonger les 26 heures ne résout rien non plus : cela
retarderait seulement la découverte d'une révocation.

### La solution proposée : un dépôt distant qui n'efface jamais

Un stockage d'objets **avec verrou de conservation non contournable** (« WORM »), dans un compte du propriétaire, **chez
un autre fournisseur que celui du VPS**. Une version écrite ne doit pouvoir être ni modifiée ni supprimée avant son
échéance, même par l'administrateur du compte. Ce verrou protège une **version**, pas forcément le nom de l'objet ni le compte
lui-même : voir « Ce qui reste à vérifier ».

Trois accès séparés :

| Accès | Où il vit | Peut | Ne peut pas |
| --- | --- | --- | --- |
| `witness-writer` | Coffre du compte de service, sur la machine qui dépense | Créer un objet dans `registry/`, lire tout le dépôt | Écraser, supprimer, écrire dans `revocations/`, changer le verrou |
| `witness-revoker` | Appareil du propriétaire, jamais sur la machine qui dépense | Créer un objet dans `revocations/` | Lire ou modifier `registry/`, supprimer |
| Administration | Propriétaire seul, double authentification | Créer le dépôt et les deux accès | Raccourcir ou lever le verrou |

**Ce qui est déposé :** points de contrôle signés, copies des autorisations et des révocations signées. Ni secret, ni
contenu de source, ni donnée de trading.

### Fonctionnement

1. **Publication automatique.** À chaque inscription, et toutes les 10 minutes, la machine dépose un objet numéroté par sa
   séquence. La création est refusée si ce numéro existe déjà. Chaque objet porte un numéro d'exécution tiré au hasard au
   démarrage ; il est écrit sur disque avant l'envoi, pour qu'une reprise renvoie exactement les mêmes octets.
2. **Contrôle complet** (§ 7, 15 minutes au plus). La machine liste **toutes les versions de tous les objets**, y compris
   `revocations/` et `registry/conflicts/`, vérifie chaque signature et compare la chaîne la plus longue à sa base. Deux
   versions sous un même nom, ou une marque de suppression, valent refus.
3. **Révocation à distance.** Le propriétaire dépose une révocation signée depuis son appareil. Elle est vue au contrôle
   suivant, donc **en 15 minutes au plus**. Rien à brancher, rien à débrancher.
4. **Heure indépendante.** L'heure donnée par le dépôt sert de seconde horloge. Un écart de plus de 2 minutes avec celle de
   la machine vaut refus.

### Deux exemplaires de la même installation

Une création refusée n'arrête que l'exemplaire refusé : celui qui a réussi n'en sait rien. Il faut donc un message.

1. Un exemplaire constate un conflit dans deux cas : le numéro qu'il veut créer existe avec d'autres octets, ou le dépôt
   contient une publication **postérieure à son démarrage** qu'il n'a pas faite.
2. Il arrête aussitôt l'IA payante, puis dépose un **objet de conflit** signé (`ckpt-*`) dans `registry/conflicts/`. En cas
   d'échec, il recommence, et reste arrêté.
3. L'autre exemplaire lit cet objet à son contrôle complet suivant et s'arrête à son tour.
4. Le conflit est définitif pour cet identifiant d'installation. Reprendre demande un nouvel identifiant (§ 4) et une
   nouvelle autorisation signée.

Une base plus courte que le dépôt **au démarrage** donne un simple refus, sans objet de conflit : ce peut être une
restauration.

**Délais.** Le premier arrêt vient au plus tard 30 minutes après la dernière publication réussie de cet exemplaire, puisque,
sans publication, il s'arrête de toute façon. Le second vient au contrôle complet suivant le dépôt du conflit : **15 minutes
de plus, donc 45 au total**.

**Dépense maximale.** Chaque exemplaire a sa propre base, donc son propre compteur. Avec `D`, le montant autorisé par jour :

| Cas | Dépense possible à deux | Dont en trop |
| --- | --- | --- |
| Période de conflit dans un seul jour UTC | 2 × D | D |
| Période de conflit qui passe minuit UTC | 4 × D sur deux jours | 2 × D |

Avec `N` exemplaires, la dépense peut atteindre `N × D` par jour. Les appels déjà partis sont compris : leur réservation est
comptée avant l'envoi. Le plafond bloquant du fournisseur reste la seule limite commune à tous.

**Réduction proposée, à décider :** exiger aussi une publication réussie avant d'engager plus d'un montant `S` depuis la
précédente. L'exemplaire refusé n'aurait alors engagé que `S` au plus : l'excédent à deux passerait de `D` à `S`.

**Cas non couvert.** Si l'exemplaire refusé ne parvient jamais à déposer l'objet, ou s'il est malveillant et se tait, l'autre
continue, dans la limite de `D` par jour. Un exemplaire malveillant relève du premier point de « Ce que cela ne protège pas ».

### Pourquoi ce n'est pas un assouplissement

| Situation | Premier mode | Mode continu |
| --- | --- | --- |
| Témoin muet ou injoignable | Refus en 15 minutes au plus | Refus en 15 minutes au plus |
| Âge maximal de la dernière publication | 26 heures | **30 minutes** |
| Révocation signée ailleurs | Vue quand le support est apporté | Vue en 15 minutes au plus |
| Base ramenée en arrière | Vue au contrôle complet | Vue au contrôle complet |
| Machine clonée, coffre compris | Vue au premier écart | Le refusé s'arrête en 30 minutes au plus, l'autre en 45, grâce à un objet de conflit (voir ci-dessus) |
| Machine qui tente d'effacer une révocation | Possible si le support est inscriptible | Refusée par les droits et par le verrou, **sous réserve** des points non vérifiés |
| Geste quotidien du propriétaire | Oui | Non |

Les contrôles sans délai ne changent pas : fichier nul, plafonds nuls, révocation en base et échéance sont relus avant
**chaque** appel. L'autorisation dure toujours 30 jours au plus, sans renouvellement automatique : le propriétaire garde
donc un geste au moins mensuel. Une panne du dépôt ou du réseau arrête l'IA payante ; elle n'arrête jamais la protection
des positions, qui ne dépend d'aucun modèle.

### Ce que cela ne protège pas

- Un administrateur malveillant de la machine peut toujours remplacer le programme et utiliser la clé d'accès du
  fournisseur d'IA. Seul le **plafond bloquant chez ce fournisseur** borne alors la perte. Il reste un préalable.
- Un voleur de `witness-writer` peut ajouter des objets faux. Leur signature échoue : l'IA payante s'arrête, elle ne
  s'ouvre pas.
- Le verrou a une échéance. Une révocation de clé doit survivre à toute signature possible : la clé publique révoquée est
  donc retirée de `config/keys/`, et le verrou prolongé, **avant** cette échéance. Durée initiale proposée : 400 jours.

### Solutions écartées

- **Support laissé branché** : réinscriptible par le poste, donc pas indépendant.
- **Dépôt Git distant** : la machine qui écrit peut aussi réécrire l'historique si les protections sont mal réglées, et un
  administrateur du dépôt peut les lever.
- **Deuxième machine du propriétaire comme témoin** : ajoute une machine à entretenir, et s'arrête avec elle. Elle reste une
  bonne solution de repli si aucun stockage ne convient.
- **Horodatage public** (registre de transparence ou chaîne de blocs) : prouve une date, mais pas l'absence d'une
  révocation.

### Preuves exigées avant toute activation

Contre un dépôt factice local, puis contre le dépôt réel **avec une autorisation nulle** :
- écrasement, suppression et levée du verrou refusés avec chacun des trois accès ;
- écriture de `witness-writer` dans `revocations/` refusée ;
- révocation déposée à distance : appel suivant refusé en 15 minutes au plus ;
- dépôt injoignable, lent, incomplet, ou dont la liste est tronquée : refus ;
- publication vieille de 30 minutes exactement, puis une seconde de plus ;
- deux exemplaires de la même installation : arrêt du refusé, dépôt de l'objet de conflit, puis arrêt de l'autre, dans les
  délais annoncés ; même essai avec un dépôt de conflit qui échoue, et avec un passage de minuit UTC ;
- reprise après une coupure entre l'écriture sur disque et l'envoi : mêmes octets, aucun faux conflit ;
- seconde version sous un nom existant, et marque de suppression : refus ;
- écart d'horloge de 2 minutes exactement, puis une seconde de plus ;
- 14 jours de fonctionnement à blanc, budget nul, avec le relevé des arrêts à tort.

### Ce qui reste à vérifier et à décider

- **Non vérifié :** quel fournisseur offre à la fois le verrou non contournable, la création conditionnelle et des accès
  limités à un préfixe. Son prix non plus. Ces points se lisent dans sa documentation officielle, sans compte ni appel.
- **Non vérifié : la fermeture du compte.** Le verrou n'empêche peut-être pas le titulaire, ou le fournisseur, de fermer le
  compte et de perdre tout son contenu. Le dépôt muet vaut alors refus. Mais un dépôt neuf n'aurait plus les révocations :
  changer de dépôt exige de les y recopier toutes et de retirer les clés révoquées de `config/keys/`.
- **Non vérifié : une seconde version sous le même nom.** Le verrou peut laisser ajouter une version ou une marque de
  suppression par-dessus un objet. Il faut savoir si l'accès `witness-writer` peut être obligé à la création conditionnelle.
  Dans tous les cas, le contrôle lit toutes les versions.
- Décisions du propriétaire, plus tard : le fournisseur, l'abonnement, la création des deux accès. Il les crée lui-même.
- Le dépôt distant ajoute un mode à l'ADR 0033 (`--offsite-sink`). À valider avec la coordination.

## Invariants

1. Budget payant à zéro tant qu'aucune autorisation valide n'est inscrite. Des crédits n'y changent rien.
2. Une clé `owner-*` n'autorise jamais une dépense d'IA ; une clé `aispend-*` ne signe rien d'autre.
3. Aucune autorisation ne dure plus de 30 jours ; la configuration ne peut que réduire cette durée.
4. Une autorisation vaut pour une seule installation ; une base restaurée ou copiée n'autorise rien.
5. Une révocation ne s'annule pas et ne disparaît pas avec une sauvegarde ancienne.
6. Deux témoins en désaccord, ou un témoin absent, valent refus.
7. Couper ne demande aucune signature et prend effet dès l'appel payant suivant ; autoriser demande toute la chaîne.
8. Aucune clé n'est créée, ni aucun document signé, sans le propriétaire.

## Contrats, versions et données modifiés après acceptation

| Élément | Changement |
| --- | --- |
| `SignedDocumentType`, `SIGNER_ROLE_BY_DOC_TYPE`, `KNOWN_SIGNED_VERSIONS` | Deux types ajoutés, en version 1 ; un rôle ajouté, `aispend` |
| `SignedEnvelope` | Version suivante, attribuée par la coordination à l'intégration (liste fermée des types, partagée avec d'autres projets) ; format signé inchangé, `envelope_version` 1 |
| `ModelSpendAuthorization`, `ModelSpendRevocation` | Nouveaux contrats v1, gelés à l'acceptation ; schémas exportés |
| Migration « identité de l'installation » | Nouvelle table ; numéro à l'arrivée |
| Migration « registre de la dépense » | Registre, fonctions, complément de `record_model_budget_caps` ; numéro à l'arrivée |
| ADR 0033 et dépôts de points de contrôle | Copie des enregistrements de ces deux flux dans le dépôt indépendant |
| Runbooks | Création, signature, révocation, restauration |

## Ce que l'ADR ne change pas

- Le budget (zéro), la politique de budgets et le refus de la phase 1 jusqu'à la mise en service de la phase 2.
- Les documents, clés et signatures existants : ils restent valables et vérifiables tels quels.
- Les mandats, le Risk Engine, le Compliance Engine, les commandes d'ordre et le verrou du mode réel.
- Les modèles gratuits ou locaux, déjà admis à prix nul.

## Tests exigés

Clés éphémères seulement, jamais celle du propriétaire ni une clé privée dans le dépôt. Cas obligatoires :
- rôles croisés dans les deux sens, et mêmes octets publiés sous deux rôles ;
- 30 jours exactement, puis une seconde de plus ; borne configurée à 31 ; document signé en avance ; horloge reculée ;
- base restaurée dans une autre base, sur un autre serveur, et ramenée en arrière sur place ;
- révocation suivie du retour d'un fichier ancien, puis d'une sauvegarde ancienne ;
- clé révoquée qui signe une séquence plus élevée, y compris pour une nouvelle installation ;
- témoin absent, ancien, en retard, en avance ; arrêt entre l'inscription et la publication ;
- coupure par fichier nul sans aucune clé disponible ;
- **fichier mis à zéro entre deux appels**, juste après un contrôle complet réussi : le second appel est refusé sans
  réservation ni contact avec le fournisseur ; même cas pour des plafonds nuls et pour une révocation inscrite ;
- contrôle complet à 15 minutes exactement, puis une seconde de plus ; borne configurée au-dessus de 15 refusée ;
- révocation connue du seul témoin : refus au contrôle complet suivant ;
- chaque condition de réutilisation rompue, une par une : contrôle complet refait avant l'appel ;
- première autorisation de 7 jours exactement, puis une seconde de plus ; même cas après une nouvelle clé et après une
  restauration ;
- autorisation positive sans plafond du fournisseur, ou avec un plafond non bloquant : refusée ;
- support débranché en cours d'usage, support d'une autre installation : refus ;
- support resté branché sans nouvelle publication : admis à 26 h exactement, refusé une seconde plus tard.

## Limites

- Un administrateur du poste peut remplacer le code, les clés publiques ou appeler le fournisseur directement avec la
  clé d'accès. Aucune mesure logicielle locale ne l'empêche. **La barrière indépendante est le plafond réglé chez le
  fournisseur** : le propriétaire le fixe lui-même, dans son propre compte.
- La détection d'un retour en arrière vaut jusqu'à la dernière publication hors du poste, pas au-delà. Un support
  amovible laissé branché, ou réinscriptible par le poste, n'est pas un témoin indépendant.
- Une IA payante en continu exige un témoin joignable au moins toutes les 26 heures.
- Le plafond du fournisseur est attesté, pas mesuré. S'il est retiré après la signature, le système ne le voit pas.

## Faisabilité, vérifiée dans le code le 2026-12-13

| Point | Constat | Conséquence |
| --- | --- | --- |
| Rôle `aispend` | `traderia keys generate` et le chargeur refusent un rôle inconnu ; le rôle vient de la liste fermée | Faisable, par le nouveau type de document seulement |
| Clés distinctes | `ensure_distinct_keys` compare les clés `ckpt-*` aux clés de signature, pas les clés de signature entre elles | Contrôle à étendre |
| Dépôt hors du poste | `DirectoryCheckpointSink` refuse déjà un recul ; « indépendant » est **déclaré** à la commande, jamais prouvé | Procédure et interrupteur d'écriture ; copie des enregistrements à ajouter |
| Nom `ModelSpendAuthorization` | Il est **déjà pris** par la classe qui lit le fichier de la phase 1 (`models_gateway/caps.py`) | Renommer cette classe lors de la mise en œuvre, sans changer le fichier |
| Plafond du fournisseur | Ni son existence ni son caractère bloquant ne sont vérifiés ici : aucun contact avec le fournisseur | Le propriétaire le constate dans son compte. Sans plafond bloquant, **aucune autorisation positive** |
| Identifiant du serveur PostgreSQL | Lecture par un rôle sans privilège non vérifiée | À prouver sur base jetable ; sinon, fonction `SECURITY DEFINER` dédiée |
| IA payante en continu | Impossible avec un support amovible débranché | Essais surveillés d'abord ; dépôt distant avant tout usage continu |

Aucun obstacle de principe. Les trois points qui demandent un geste du propriétaire sont l'appareil, le support et le
plafond du fournisseur.

## Alternatives écartées

- **Clé `owner-*` pour autoriser** : elle est sur le poste, et une seule compromission donnerait mandats et dépenses.
- **Révocation par la seule clé `aispend-*`** : une clé perdue ou volée ne pourrait plus être révoquée sûrement.
- **Durée fixée par la configuration seule** : un administrateur du poste pourrait l'allonger.
- **Identifiant dans la configuration versionnée** : toutes les installations du dépôt auraient le même.
- **Journal d'audit comme second témoin** : il est dans la même base et reculerait avec elle.
- **Séquence unique pour toutes les clés** : une clé volée pourrait signer une séquence énorme et bloquer la suivante.
- **Empreinte acceptée en ligne de commande, clé de service sur le poste, plafond inscrit dans une migration** :
  aucune n'apporte une preuve d'origine indépendante du poste.

## Orientations du propriétaire et écarts du texte

| Orientation | Dans le texte | Écart avec la version précédente (`ea7ff3a`) |
| --- | --- | --- |
| Clé dédiée, hors du poste et du VPS | § 1, § 8 | VPS ajouté ; appareil désigné par écrit avant création |
| Support indépendant, amovible au départ | § 5 | Nouveau : effet du débranchement, protection en écriture, aucune promesse à distance |
| 7 jours d'abord, 30 au plus | § 3 | Nouveau : règle imposée à l'inscription, pas seulement conseillée |
| Plafond du fournisseur préalable | § 2 | Nouveau : champs signés obligatoires ; absent ou non bloquant, refus |
| `owner-2026` coupe seulement | § 1, § 6 | Aucun |
| Révocation monotone, hors de la base, liée à l'installation | § 5, § 6 | Support lié à l'installation. **Différence voulue** : révoquer une clé entière vaut pour toutes les installations, ce qui est plus strict |
| Contrôle du zéro avant chaque appel | § 7 | Aucun |
| Cache de 15 minutes sous conditions | § 7 | Nouveau : liste fermée des conditions |

## À valider par le propriétaire

1. Le texte ci-dessus, y compris la différence voulue sur la révocation d'une clé entière.
2. La solution continue, avant tout usage 24 heures sur 24. Le premier mode est accepté dans son principe seulement.
3. Le passage à la mise en œuvre des contrats, qui serait un accord distinct.

Restent à désigner, **plus tard et seulement si une dépense est envisagée** : l'appareil de signature, le support, et le
plafond constaté chez le fournisseur. Aucune clé, aucun crédit et aucun appel ne sont demandés ici.
