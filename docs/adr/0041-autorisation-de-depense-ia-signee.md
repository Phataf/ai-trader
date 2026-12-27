# ADR 0041 (numéro provisoire) — Autorisation de dépense d'IA signée par le propriétaire

Statut : **approuvée** par le propriétaire le 2026-12-15, pour le premier mode seulement. Texte du 2026-12-08, amendé le
2026-12-13, **révisé le 2026-12-14** à la demande du propriétaire, qui s'est dit favorable au premier mode et défavorable
au fonctionnement 24 heures sur 24. Le texte approuvé a l'empreinte SHA-256 `bc376f60…c632` ; seul ce paragraphe a changé
depuis. Les contrats, la migration et le code demandent un accord distinct. Le numéro est provisoire.

**Le fonctionnement continu n'est pas dans cette ADR.** Il est décrit à part, dans `projet-temoin-continu-ia.md`.
Accepter le présent texte n'accepte rien de cet autre document.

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
- `provider_caps` : exactement deux constats, l'un pour l'**organisation**, l'autre pour l'**espace de travail** de la clé
  d'accès (détail ci-dessous) ;
- `auto_reload_disabled`, qui doit être vrai, et la date où le propriétaire l'a constaté.

Le contrat refuse une autorisation positive si l'un de ces champs manque.

**Plafond du fournisseur : réglé ne veut pas dire bloquant.** Pour chacun des deux niveaux, le document porte :

| Champ | Contenu |
| --- | --- |
| `amount_usd` | Montant réglé, relevé dans la console du fournisseur |
| `period` | Mois civil UTC |
| `seen_on` | Date du relevé : même mois civil que la période autorisée, et 7 jours au plus avant la signature |
| `refusal_seen_on` | Date où un appel a **réellement été refusé** parce que ce plafond était atteint : 90 jours au plus, et après tout changement de type de plafond |

- Une page de documentation, une alerte par courriel ou un réglage affiché ne valent pas un refus constaté.
- Le propriétaire fait ce constat lui-même, dans son compte et hors du système, avec un plafond très bas. Si le plafond ne
  bloque pas, l'appel d'essai est facturé à son prix. C'est un appel réel : il demande donc sa décision, séparément.
- Un refus constaté avec un plafond bas prouve le mécanisme, pas que le montant remis ensuite est le bon : d'où `seen_on`.
- Sans les deux refus constatés, **aucune autorisation positive**.

Cela reste une **attestation signée** : le système ne peut pas vérifier la console. À la signature, l'outil affiche la perte
maximale restante (§ 9) et demande de la confirmer.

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
- **Jamais deux mois civils.** Toute autorisation, la première comme les suivantes, tient dans un seul mois civil UTC :
  `valid_until` ne dépasse pas le premier du mois suivant à 00:00 UTC, borne exclue de la période. Le contrat, l'inscription
  et chaque appel le contrôlent. Le plafond du fournisseur se remet à zéro à cet instant : une autorisation à cheval
  laisserait dépenser deux fois ce plafond.
- Conséquences, voulues : une autorisation signée le 27 s'arrête au plus tard à la fin du mois, et elle se signe dans le mois
  qu'elle couvre, après le relevé des plafonds de ce mois (§ 2).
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
- Un usage continu demanderait un autre témoin. Il n'est pas autorisé par cette ADR.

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
3. inscrire son état « révoquée » par une PR, selon le projet sur les clés ;
4. créer une nouvelle clé plus tard, si le propriétaire le décide. Un identifiant ou des octets révoqués ne sont jamais
   acceptés de nouveau.

**Retirée n'est pas révoquée.** Une clé `aispend-*` saine et remplacée ne signe plus rien de nouveau, mais les autorisations
passées restent vérifiables. Une clé révoquée rend nulles toutes ses autorisations, dates comprises. Les états des clés
sont définis par le projet sur les clés retirées et révoquées : la présente ADR en dépend et ne les redéfinit pas.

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
- les plafonds inscrits en base, dans la réservation elle-même : nuls, ils coupent. Lire le plafond, additionner les dépenses
  et les réservations en attente, puis réserver forment **une seule opération** sous verrou : deux appels simultanés ne
  peuvent pas prendre la même somme. Sans réservation écrite, aucun appel ne part ;
- les révocations inscrites en base, y compris celle de la clé ;
- l'échéance de l'autorisation, le mois civil et l'heure, qui ne doit pas avoir reculé.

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

### 9. Perte maximale restante

Deux rythmes différents, à ne jamais confondre :

| | Quand | Effet |
| --- | --- | --- |
| Crédit inclus dans l'abonnement Max | Le reste **expire** à la fin de chaque cycle de facturation, dont la date n'est pas le premier du mois | Un nouveau crédit peut arriver au milieu d'une autorisation. Il ne change aucun plafond |
| Crédit acheté | Expire un an après l'achat, non remboursable | Dépensé **dès que le crédit inclus est épuisé ou expiré, sans arrêt entre les deux** |
| Plafond du fournisseur | **Remis à zéro** le premier du mois à 00:00 UTC | Une clé volée peut dépenser un nouveau plafond entier |
| Autorisation signée | Échéance propre, jamais à cheval sur deux mois | Ne suit ni le crédit, ni le plafond |

Le système ne connaît aucun solde et ne protège pas le crédit acheté. Seuls les deux plafonds et la recharge coupée le font.

Notations : `D` le montant autorisé par jour ; `J` le nombre de jours UTC touchés, **8 pour 7 jours** et 31 pour 30 ; `T` le
plafond de l'espace de travail, `O` celui de l'organisation, avec `T` au plus égal à `O` ; `K` le nombre d'appels simultanés ;
`R` le coût maximal d'un appel ; `M` le nombre de mois civils commencés avant que le propriétaire coupe la clé d'accès ; `x` le
dépassement du plafond chez le fournisseur. Exemple non adopté : `D` = 1, `T` = 8, `O` = 10, `K` = 1, `R` = 0,10 USD.

| Situation | Perte maximale | Exemple |
| --- | --- | --- |
| Fonctionnement normal, autorisation de 7 jours | `J × D`, ou `T` s'il est plus bas | 8 USD |
| Appels en vol au moment d'une coupure | `K × R`, **déjà compris** dans la ligne précédente : réservés avant l'envoi | 0,10 USD |
| `N` copies de la machine, chacune avec son compteur | `N × J × D`, ou `T + x` s'il est plus bas | 8 USD + `x` |
| Clé d'accès volée, coupée dans le même mois | `T + x`, quels que soient nos plafonds et notre échéance | 8 USD + `x` |
| Clé d'accès volée, découverte après un changement de mois | `M × (T + x)` | 16 USD + 2`x` sur deux mois |
| Autre clé de l'organisation, ou compte du fournisseur volé | `M × (O + x)` pour une clé ; **non borné** par ces plafonds pour le compte, dont le voleur peut les changer | 10 USD + `x` par mois |
| Dans tous les cas où la recharge reste coupée | Le solde disponible, crédit inclus renouvelé à chaque cycle compris | Selon le solde |

- **`x` est inconnu.** Le fournisseur ne documente ni le dépassement possible, ni le délai de décompte. Il n'est donc pas
  supposé nul. Le propriétaire note ce qu'il observe lors du constat.
- L'échéance de notre autorisation n'arrête pas une clé d'accès volée. **À chaque échéance, et avant le premier du mois, le
  propriétaire désactive la clé d'accès chez le fournisseur** si aucune nouvelle autorisation n'est prévue.
- Des copies de la même machine sont un **risque reconnu** du premier mode, détecté seulement au premier écart chez le témoin.

## Invariants

1. Budget payant à zéro tant qu'aucune autorisation valide n'est inscrite. Des crédits n'y changent rien.
2. Une clé `owner-*` n'autorise jamais une dépense d'IA ; une clé `aispend-*` ne signe rien d'autre.
3. Aucune autorisation ne dure plus de 30 jours, ni ne passe d'un mois civil UTC à l'autre ; la configuration ne peut que
   réduire cette durée.
4. Une autorisation vaut pour une seule installation ; une base restaurée ou copiée n'autorise rien.
5. Une révocation ne s'annule pas et ne disparaît pas avec une sauvegarde ancienne.
6. Deux témoins en désaccord, ou un témoin absent, valent refus.
7. Couper ne demande aucune signature et prend effet dès l'appel payant suivant ; autoriser demande toute la chaîne.
8. Aucune clé n'est créée, ni aucun document signé, sans le propriétaire.
9. Aucune autorisation positive sans blocage constaté sur l'organisation **et** sur l'espace de travail, recharge coupée.
10. Le système ne recharge, n'achète, ne renouvelle et ne relève aucun plafond.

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
- autorisation positive refusée : un seul des deux niveaux constaté, refus jamais constaté ou vieux de plus de 90 jours, relevé
  d'un autre mois, plafond de l'espace supérieur à celui de l'organisation, recharge non coupée ;
- autorisation qui finit le premier du mois à 00:00 UTC : admise ; une seconde plus tard : refusée. Même cas en février, au
  changement d'année, et pour une autorisation qui n'est pas la première ;
- appel demandé à 23:59:59 puis à 00:00:00 UTC le dernier jour du mois : admis, puis refusé ;
- deux réservations simultanées pour la dernière somme disponible : une seule passe ;
- support débranché en cours d'usage, support d'une autre installation : refus ;
- support resté branché sans nouvelle publication : admis à 26 h exactement, refusé une seconde plus tard.

## Limites

- Un administrateur du poste peut remplacer le code, les clés publiques ou appeler le fournisseur directement avec la
  clé d'accès. Aucune mesure logicielle locale ne l'empêche. **La barrière indépendante est le plafond réglé chez le
  fournisseur** : le propriétaire le fixe lui-même, dans son propre compte.
- La détection d'un retour en arrière vaut jusqu'à la dernière publication hors du poste, pas au-delà. Un support
  amovible laissé branché, ou réinscriptible par le poste, n'est pas un témoin indépendant.
- Les plafonds du fournisseur sont attestés, pas mesurés. S'ils sont relevés ou retirés après la signature, le système ne le
  voit pas. La perte maximale restante est au § 9.

## Faisabilité, vérifiée dans le code le 2026-12-13

| Point | Constat | Conséquence |
| --- | --- | --- |
| Rôle `aispend` | `traderia keys generate` et le chargeur refusent un rôle inconnu ; le rôle vient de la liste fermée | Faisable, par le nouveau type de document seulement |
| Clés distinctes | `ensure_distinct_keys` compare les clés `ckpt-*` aux clés de signature, pas les clés de signature entre elles | Contrôle à étendre |
| Dépôt hors du poste | `DirectoryCheckpointSink` refuse déjà un recul ; « indépendant » est **déclaré** à la commande, jamais prouvé | Procédure et interrupteur d'écriture ; copie des enregistrements à ajouter |
| Nom `ModelSpendAuthorization` | Il est **déjà pris** par la classe qui lit le fichier de la phase 1 (`models_gateway/caps.py`) | Renommer cette classe lors de la mise en œuvre, sans changer le fichier |
| Plafond du fournisseur | Ni son existence ni son caractère bloquant ne sont vérifiés ici : aucun contact avec le fournisseur | Le propriétaire le constate dans son compte. Sans plafond bloquant, **aucune autorisation positive** |
| Identifiant du serveur PostgreSQL | Lecture par un rôle sans privilège non vérifiée | À prouver sur base jetable ; sinon, fonction `SECURITY DEFINER` dédiée |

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
| Plafond du fournisseur préalable | § 2, § 9 | Nouveau : champs signés obligatoires ; absent ou non bloquant, refus |
| `owner-2026` coupe seulement | § 1, § 6 | Aucun |
| Révocation monotone, hors de la base, liée à l'installation | § 5, § 6 | Support lié à l'installation. **Différence voulue** : révoquer une clé entière vaut pour toutes les installations, ce qui est plus strict |
| Contrôle du zéro avant chaque appel | § 7 | Aucun |
| Cache de 15 minutes sous conditions | § 7 | Nouveau : liste fermée des conditions |

## Révision du 2026-12-14 : ce qui était déjà écrit, ce qui change

| Point demandé | Avant (`e169a40`) | Maintenant |
| --- | --- | --- |
| Aucune autorisation sur deux mois civils | Absent | **Nouveau** : § 3, pour toute autorisation |
| Expiration du crédit et remise à zéro du plafond distinguées | Absent | **Nouveau** : § 9 |
| Plafond réellement bloquant | Simple attestation d'un plafond « bloquant » | **Changé** : refus constaté sur les deux niveaux, § 2 |
| Perte maximale chiffrée | « Ce plafond », sans détail | **Changé** : § 9, appels en vol, copies et clé volée compris |
| Recharge automatique coupée | Absent | **Nouveau** : champ obligatoire, § 2 |
| Clé `aispend` hors du poste et du VPS, `owner` coupe seulement | Présent | Inchangé, § 1 et 6 |
| 7 jours d'abord, 30 ensuite, sans renouvellement | Présent | Inchangé, § 3 ; borné en plus par la fin du mois |
| Témoin indépendant protégé en écriture, publication quotidienne, arrêt à 26 h | Présent | Inchangé, § 5 |
| Zéro avant chaque appel, contrôle complet en 15 minutes au plus, révocation globale | Présent | Inchangé, § 6 et 7 ; réservation en une seule opération précisée |
| Clé retirée ou révoquée | Retrait du fichier de clé | **Changé** : renvoi au projet sur les clés |
| Fonctionnement 24 heures sur 24 | Dans ce texte | **Sorti** : `projet-temoin-continu-ia.md` |

## À valider par le propriétaire

1. Le texte ci-dessus, premier mode seulement, y compris la révocation d'une clé entière pour toutes les installations.
2. Les deux durées proposées pour les constats : 7 jours pour le relevé, 90 jours pour le refus.
3. Le passage à la mise en œuvre des contrats, qui serait un accord distinct.

Restent à faire par le propriétaire, **plus tard et seulement si une dépense est envisagée** : désigner l'appareil de
signature et le support, régler les deux plafonds, couper la recharge, constater les deux refus. Aucune clé, aucun crédit et
aucun appel ne sont demandés ici.
