# Projet — Témoin distant pour une IA payante 24 heures sur 24

Statut : **étude séparée, non soumise à validation, non autorisée.** Le propriétaire s'est dit défavorable à ce mode le
2026-12-14. Le texte est conservé pour ne pas refaire l'étude. Il a été retiré de l'ADR 0041 sans changement de fond : accepter
l'ADR 0041 n'accepte rien d'ici. Aucun service n'est choisi, ouvert ni contacté.

Les « § » renvoient à l'ADR 0041, dont toutes les règles resteraient en vigueur : une autorisation ne passe jamais d'un mois
civil à l'autre, et les deux plafonds du fournisseur doivent avoir été constatés bloquants.

## Le problème

Le support amovible est indépendant parce que le propriétaire le débranche. En continu, il faudrait le laisser branché :
le poste pourrait alors le réécrire, et il ne prouverait plus rien. Allonger les 26 heures ne résout rien non plus : cela
retarderait seulement la découverte d'une révocation.

## La solution proposée : un dépôt distant qui n'efface jamais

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

## Fonctionnement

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

## Deux exemplaires de la même installation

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

## Pourquoi ce n'est pas un assouplissement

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

## Ce que cela ne protège pas

- Un administrateur malveillant de la machine peut toujours remplacer le programme et utiliser la clé d'accès du
  fournisseur d'IA. Seul le **plafond bloquant chez ce fournisseur** borne alors la perte. Il reste un préalable.
- Un voleur de `witness-writer` peut ajouter des objets faux. Leur signature échoue : l'IA payante s'arrête, elle ne
  s'ouvre pas.
- Le verrou a une échéance. Une révocation de clé doit survivre à toute signature possible : la clé publique révoquée est
  donc retirée de `config/keys/`, et le verrou prolongé, **avant** cette échéance. Durée initiale proposée : 400 jours.

## Solutions écartées

- **Support laissé branché** : réinscriptible par le poste, donc pas indépendant.
- **Dépôt Git distant** : la machine qui écrit peut aussi réécrire l'historique si les protections sont mal réglées, et un
  administrateur du dépôt peut les lever.
- **Deuxième machine du propriétaire comme témoin** : ajoute une machine à entretenir, et s'arrête avec elle. Elle reste une
  bonne solution de repli si aucun stockage ne convient.
- **Horodatage public** (registre de transparence ou chaîne de blocs) : prouve une date, mais pas l'absence d'une
  révocation.

## Preuves exigées avant toute activation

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

## Ce qui reste à vérifier et à décider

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
