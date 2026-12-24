# ADR 0056, amendement 1 — Plusieurs comptes de démo XM ouvrent pendant la même période, un départ à la fois

**Ce que cette règle changerait pour le propriétaire.** Les comptes A, B et C pourraient tenir des positions en même
temps. Leurs ordres d'ouverture partiraient toujours un par un. Chaque compte prendrait un tour de quelques secondes :
il lit ce que les autres tiennent, décide, envoie, puis rend le tour. Aucune fermeture n'attendrait ce tour, ni un autre
compte.

> **Une règle déjà approuvée changerait.** Le texte des expositions par instrument, approuvé le 2026-12-22, dit au § 3 :
> quand les positions d'un autre compte de démo manquent, **avertir**. Cet amendement dit : **refuser les entrées de
> tous les comptes** jusqu'à ce qu'elles soient connues. Raison : sans état connu, la base n'a rien à comparer, et le
> risque total est faux. Les fermetures restent libres.

Statut : **Approuvé** le 2026-12-24, décision du propriétaire du même jour, **sans effet avant un document signé par
lui** (§ 7). D'ici là, l'ADR 0056 s'applique en entier.
Documentation seule : aucun code, aucune migration.

- **Remplacerait**, dans l'ADR 0056 : l'invariant 5 du § 1, la condition de remise du § 4, le mutex du § 5, le § 7 et la
  réponse « non » à la question 1. **Compléterait** l'invariant 6, le repère du poste du § 2 et la preuve « à plat » du
  § 4. Le reste demeure : la ligne unique du droit, `SKIP LOCKED`, la génération, le battement, la restauration.
- **Remplacerait**, dans le texte des expositions par instrument, § 3, la ligne « Positions d'un autre compte », en
  démo : le refus remplace l'avertissement. Ses autres lignes demeurent.
- **S'appuie sur** l'ADR 0055 (un nom, un seul compte) et sur les autres réponses du propriétaire du 2026-12-22 :
  positions opposées entre comptes de démo, avertir ; montrer le risque total sans plafond commun ; garder les plafonds
  de chaque compte.
- **Ne change pas** l'ADR 0030 : ni capital, ni budget, ni perte en commun.

## Contexte

1. La comparaison de A, B et C demande la même période de mesure (ADR 0030). Avec la garde actuelle, un compte n'ouvre
   pas tant qu'un autre tient une position : la comparaison est impossible.
2. Les règles entre comptes existent (positions opposées, moyenne à la baisse), mais aucun service ne lit deux comptes.
3. **Lire les autres ne suffit pas.** Deux comptes jugés au même instant se lisent tous les deux avant que l'un parte.
   Chacun croit être seul, et les deux partent.
4. Les trois stratégies décident souvent à la même clôture de bougie. Des demandes au même instant seront donc le cas
   normal, pas une exception.

## Décision

### 1. Le droit d'ouvrir devient un tour court

- C'est la même ligne que dans l'ADR 0056. **Un seul compte la tient à la fois.** Ce qui change : il la rend après
  chaque décision, sans avoir à être à plat. Chaque tour a une génération neuve.
- **Un service demande le tour seulement s'il a une intention à juger**, et après les sorties du passage. Sans le tour,
  il ne prend aucune intention : elle attend dans sa file, jusqu'à son échéance.
- **Le premier qui demande est le premier servi.** Chaque compte écrit sa demande sur sa propre ligne, avec un numéro
  donné par la base, et la confirme à chaque passage. La base donne le tour à la plus ancienne demande confirmée depuis
  moins de 10 s (valeur proposée). Après son tour, un compte repasse derrière. Une demande confirmée trop tard est
  passée, mais **garde son numéro** : un compte lent ne finit pas toujours dernier.
- **Un compte qui a une commande sans issue (`SENDING` ou `UNKNOWN`) ne demande pas le tour.** Seule exception : une
  commande `UNKNOWN` qui a sa levée écrite en base, selon les amendements adoptés de l'ADR 0048. Aujourd'hui, un
  déplacement de stop seulement.
- Avec le tour, dans cet ordre : lire l'état des autres (§ 3), juger **une** intention, signer, envoyer, écrire l'issue,
  relire son propre compte, publier son nouvel état (§ 2), rendre le tour. Une intention refusée au jugement rend le
  tour aussitôt.
- **Le tour ne se rend que si l'état publié contient tout ce que le compte a ouvert.** La base vérifie trois choses :
  1. aucune commande du compte n'est sans issue, avec la même exception ;
  2. la lecture publiée a commencé après la dernière issue ;
  3. **chaque entrée acceptée du compte, quel que soit son tour, est citée dans l'état publié**, par son `command_id`,
     ou a déjà sa preuve de fin (§ 2). Après un redémarrage, le service a tout oublié et la liste du courtier peut être
     vide : la base seule s'en souvient.
- « Acceptée » veut dire `SENT`, `FILLED` ou `PARTIALLY_FILLED`, même après un passage par `UNKNOWN`.
- **Entrées d'avant la migration** : elles n'ont ni état publié, ni preuve de fin. Chaque compte fait donc une preuve
  « à plat » avant son premier tour, et l'historique du courtier y donne la fin de chacune. Cette preuve les règle
  toutes. Sans elle, le compte n'ouvre pas : ce cas revient à la règle des comptes bloqués.
- **Aucune preuve « à plat » tant qu'une entrée acceptée et jamais vue comme position n'a pas sa preuve de fin (§ 2)**,
  arrêt et passage de main compris. Sinon, deux listes vides régleraient par ce chemin ce que le § 2 refuse. C'est une
  condition de plus à l'ADR 0056, § 4. **Elle vaut dès un seul compte**, sans document d'ouverture simultanée : un
  erratum de l'ADR 0056 la porte à part. L'erratum 1 de l'ADR 0056 est plus strict ; pour la preuve à plat, il
  l'emporte.
- La remise prend ses verrous dans l'ordre de l'ADR 0056, § 4, sans attendre : entrées du compte, bail, droit.
- **Une commande n'appartient qu'à un tour.** L'émetteur l'écrit en base avec la génération du tour qui l'a jugée, à
  côté du document signé. Cette génération vient de la décision, jamais d'une lecture au moment d'écrire. Au départ, la
  base exige que ce soit le tour en cours ; absente, elle refuse. Une commande refusée dans un tour ne peut donc jamais
  partir dans le suivant, même si elle est encore valable. Encore `PENDING`, elle n'empêche pas de rendre le tour ; pour
  prouver un compte à plat, la règle de l'ADR 0056 reste entière.
- **Service arrêté ou figé pendant son tour** : comme dans l'ADR 0056, seul le même compte peut le reprendre. Les
  entrées des autres attendent ; leurs sorties partent.

### 2. Ce que chaque compte publie

Chaque compte écrit son **état partagé** à chaque passage, après ses sorties, sous son bail :

| Contenu | Détail |
| --- | --- |
| Ses expositions, une par une | une identité stable, l'instrument canonique, le sens, le volume, la distance entre le prix d'ouverture et le stop, et si elle perd. Sont comptés : les positions, les ordres en attente, et toute entrée pas encore réglée |
| Le risque de chacune | la perte si le stop est touché, coûts compris, calculée comme aujourd'hui |
| Un numéro d'état | il augmente quand une exposition **apparaît, grandit ou devient inconnue** |
| L'heure de la base, lue juste **avant** la lecture du courtier | c'est elle qui donne l'âge de l'état : un service figé entre sa lecture et sa publication ne fait pas passer un vieil état pour neuf |
| La provenance | `data_origin`, comme toute donnée du projet |

- **Jamais** : numéro de compte, serveur, solde, équité, ni prix. Lecture réservée au contrôle, à l'exécution et à
  l'écran : jamais à l'agent, au laboratoire ni à `PUBLIC`.
- **L'identité** est la commande qui a ouvert la position, sinon l'identifiant de position du courtier. Le sens en fait
  partie. La base compare **exposition par exposition**, jamais un total : une position fermée et une autre ouverte
  entre deux lectures, au même volume, font monter le numéro.
- **Une entrée acceptée mais pas encore visible compte quand même**, pour son volume entier et au pire prix signé,
  d'après la commande, jusqu'à ce qu'une lecture montre sa position ou son ordre. Le lien se fait par le numéro d'ordre
  que le courtier a rendu, pas par le commentaire seul : on ne sait pas encore ce que XM en garde.
- **Une exposition ne disparaît que sur preuve, et la base refuse un état qui la retire sans la citer** :

| Exposition | Preuve de sa fin |
| --- | --- |
| déjà vue comme position | une transaction de fermeture, ou son absence de deux lectures complètes espacées de 10 s au moins, la règle déjà codée |
| jamais vue comme position | une transaction de fermeture, ou son ordre lu dans l'historique comme annulé, expiré ou refusé, sans aucune exécution. **Deux absences ne suffisent pas** : la liste peut tarder plus de 10 s |

- Un ordre vu, puis absent, suit la seconde ligne du tableau : sa position apparaît, ou l'historique dit sa fin.
- **Une baisse prouvée s'écrit sans changer le numéro** : position fermée, réduite, stop resserré. Un prix qui bouge ne
  le change pas non plus. Sinon, un stop suiveur sur A ferait refuser sans fin les entrées de B.
- La base juge elle-même si une exposition a grandi : volume, distance au stop, taille du contrat ou valeur du point.
  Jamais un montant en USD, qui bouge avec le cours.
- Une position sans stop, un instrument non déclaré ou un coût absent donnent un risque **inconnu**, jamais nul. L'état
  reste lisible : le total devient « inconnu » et la décision avertit, comme le veut déjà le texte des expositions. Cela
  seul ne refuse pas les entrées des autres comptes.
- Chaque état différent est gardé, en ajout seul : on peut relire plus tard ce qu'une décision a vu.

### 3. Ce que chaque compte lit des autres

**La liste des autres comptes vient de la base**, jamais de la configuration du service : tous les noms rattachés et non
retirés. Un compte oublié dans un fichier se voit donc. La lecture se fait **après** la prise du tour, sans verrouiller
aucune ligne.

| L'autre compte | Ce qui est compté | Les entrées |
| --- | --- | --- |
| en marche, état lu depuis moins de 30 s | son dernier état | permises |
| arrêté après avoir prouvé qu'il est à plat (ADR 0056, § 4) | zéro | permises |
| tout autre cas : arrêté avec une position, figé, coupé du courtier, illisible, ou **jamais prouvé à plat** | rien de sûr | **refusées sur tous les comptes** |

- **Un compte jamais ouvert n'est pas supposé vide** : une position a pu y être ouverte à la main. Il fait la même
  preuve que les autres. Conséquence : ne rattacher que les comptes destinés à trader.
- La preuve « à plat » a 60 minutes au plus quand un service prend son **premier** tour. Ensuite, elle tient tant que ce
  service tourne. L'écran et chaque décision disent alors « B : à plat depuis HH:MM, non revérifié ». Conséquence : si A
  redémarre plus de 60 minutes après la preuve de B, les entrées de A attendent une nouvelle preuve de B. Choix fait
  pour la démo, à revoir avant le réel.
- **Le démarrage d'un compte annule sa preuve en base, avant sa première lecture.** Relancé puis tué aussitôt, il ne
  compte plus pour zéro.
- Un état daté du futur vaut inconnu.
- La dernière ligne du tableau est le défaut prudent. La règle des comptes bloqués, un texte à part, dira si et comment
  l'assouplir.

### 4. La base refuse un départ si cet état a changé

1. À la prise du tour, la base note sur la ligne du droit, pour chaque autre compte, son numéro d'état ou sa preuve « à
   plat ». Le jugement les écrit dans sa décision.
2. Au passage à `SENDING`, `tia.move_command` compare en une seule requête, sans verrouiller les lignes des autres. Sa
   place est celle du contrôle du droit (ADR 0056, § 3) : après la recherche du passage déjà écrit, après « commande
   échue » et « horloge », avant les conditions de la preuve d'audit.
   - la génération écrite avec la commande est celle du tour en cours ;
   - pour chaque autre compte, l'un ou l'autre : **le numéro d'état noté et un état de moins de 30 s**, à l'heure de la
     base ; ou **la preuve « à plat » notée, toujours valable**. Un compte arrêté ne publie plus rien, et son
     redémarrage annule sa preuve sans changer son numéro ;
   - aucun compte n'est apparu depuis ;
   - le document du § 7 est encore valable à cet instant.
3. Un seul écart : refus `OTHERS_CHANGED`. **Rien n'est écrit**, et la commande n'est jamais renvoyée : elle expire. Ce
   refus rejoint la liste fermée des refus certains, donc la passerelle garde les sorties ouvertes.

**Précision au texte adopté.** Le § 7 de l'ADR 0056 dit « si cet état a changé ». Ici, une **baisse** ne refuse pas : le
jugement a alors compté plus de risque qu'il n'en reste.

**Pourquoi c'est suffisant.** Pendant un tour, aucun autre compte ne peut ouvrir. Un état ne peut donc grandir que de
l'extérieur : une position ouverte à la main, ou une lecture qui découvre quelque chose. Ces refus seront rares.

### 5. Le risque total

À chaque décision, le contrôle calcule et écrit, l'entrée demandée comprise :
- le risque ouvert de chaque compte ;
- le risque ouvert par instrument et par sens, tous comptes confondus ;
- le risque ouvert total.

Règles :
- **Une seule part inconnue rend le total « inconnu »**, jamais partiel.
- **En démo, le total est montré, sans plafond commun.** C'est la réponse du propriétaire du 2026-12-22, gardée ici :
  les plafonds de chaque compte ne changent pas. Un plafond commun ferait dépendre les entrées de A des positions de B,
  et fausserait la comparaison.
- **Positions opposées et moyenne à la baisse entre comptes : un avertissement en démo**, selon la même réponse. Avec
  trois comptes ouverts ensemble, elles arriveront pour de bon, chez le courtier. La politique du projet les refuse en
  réel (clause 67.4 de XM). L'avertissement ne les empêche pas en démo.
- **Ordre de grandeur**, avec les mandats d'exemple, non signés : 3 USD de risque ouvert au plus par compte, donc 9 USD
  pour trois comptes, et 300 USD de budgets de perte au total. Un stop peut être exécuté au-delà de son prix : ce total
  n'est pas une garantie.
- Trois achats du même instrument au même moment sont trois fois le même pari. Chaque compte peut être dans ses limites
  alors que le total est concentré : c'est ce que l'écran doit montrer.

### 6. Aucune fermeture n'attend un autre compte

**Ce que la règle interdit.** Une fermeture, une réduction, un stop resserré, une annulation et le gardien ne demandent
pas le tour, ne lisent aucun état partagé et n'attendent aucune ligne commune. La baisse qu'ils produisent est publiée
après, par la lecture suivante. D'ici là, les autres comptent un risque déjà parti : c'est prudent.

**Cinq attentes communes existent déjà dans le code.** Le programme d'un compte n'a qu'un fil : tout ce qui le fait
attendre retarde aussi ses fermetures. Elles ne gênent pas aujourd'hui, car un seul service tourne à la fois. Elles
devront disparaître **avant** toute ouverture simultanée :

| Où | Ce qui est commun à tous les comptes | Effet sur B si A est figé à cet endroit | Remède proposé |
| --- | --- | --- | --- |
| Quotas de demandes, `tia.reserve_broker_budget` (0007) | des verrous « système » et « poste », par catégorie de demande, fermetures comprises | la fermeture ne part pas à ce passage. L'attente garde aussi le bail de B : son battement attend, et peut périmer | la base valide seule à la fin de l'appel : un programme figé ne retient plus rien. Aucun plafond ne change |
| Carnet des sorties, `tia.exit_journal_head` (0017) | une seule ligne de numérotation | retard, 2 s au plus par écriture avec le réglage par défaut | le même, avec ses délais posés sur la connexion |
| Journal d'audit, `services.audit` | une seule chaîne | retard, borné seulement si la connexion porte un délai | une chaîne par compte |
| Battement, `tia.service_states` | une ligne par rôle, pas par compte | le battement de B attend. **En plus, le battement de A cache un arrêt de B** | une ligne par compte et par rôle |
| File des intentions, `control.intents` | une seule file | la prise d'une intention peut attendre. **En plus, le service de A peut prendre l'intention de B : elle est refusée, puis perdue** | une file par compte |

- **Deux attentes restent, voulues et bornées.** Le journal de l'arrêt d'urgence, que tous les comptes doivent voir :
  0,5 s en lecture et 2 s en écriture, et une fermeture ne le consulte jamais. Et une migration : elle est interdite
  tant qu'un service tourne.
- Les deux dernières lignes du tableau comptent **dès que deux services tournent**, même si un seul ouvre : l'ADR 0056
  permet déjà ce cas.
- Cette liste vient d'une lecture du code. Un essai la complète : chaque verrou de la base tenu par A, l'un après
  l'autre, pendant une fermeture sur B.

### 7. Rien ne s'ouvre sans un document signé du propriétaire

- Adopter ce texte n'autorise aucune ouverture simultanée. **Par défaut, la règle reste celle de l'ADR 0056 : un seul
  compte.**
- L'ouverture simultanée demande un **document signé par le propriétaire**, qui nomme les comptes admis ensemble et une
  date de fin. Absent, expiré ou illisible : un seul compte à la fois, à plat avant de passer la main.
- Ce document dit seulement quels comptes peuvent ouvrir pendant la même période. Il ne libère jamais un tour tenu et ne
  lève aucun blocage : l'invariant 6 de l'ADR 0056 reste vrai sur ce point.
- **La base relit la date de fin à chaque départ**, pas seulement au jugement.
- **Un ordre en attente expire au plus tard à cette date.** Sinon, il pourrait ouvrir une position après la fin.
- **Le propriétaire peut avancer la fin à tout moment**, par une commande locale, sans signature : elle ne fait que
  restreindre. La prolonger demande un nouveau document. Enregistrer deux fois le même document est refusé. Après
  l'admission d'une base restaurée ou copiée, un document signé avant elle ne vaut plus : une ancienne sauvegarde ne
  repousse donc pas une fin avancée.
- À la fin, avec des positions sur plusieurs comptes : aucune ne se ferme pour cela (règle absolue 12). Les entrées
  s'arrêtent partout. Elles reprennent sur un compte quand tous les autres sont **prouvés à plat** (ADR 0056, § 4) : ni
  position, ni ordre en attente, ni entrée sans issue.

**Un verrou du poste qui admet plusieurs services d'une même base.** Le mutex de l'ADR 0056 refuse tout second service
tant que le premier existe. Il interdirait donc l'ouverture simultanée.
- À sa place, un fichier de verrou : chaque service ouvert aux entrées en tient un verrou **partagé**, toute sa vie.
  **Il ne retient que les entrées**, comme le mutex, et personne ne l'attend. Un programme mort perd son verrou.
- **Le repère du poste reconnaît la base, par deux contrôles.**
  1. *Sa place* : l'identifiant du serveur PostgreSQL et le numéro interne de la base (OID). Une copie ou une
     restauration ordinaire ne les reprend pas. Différents : aucune entrée, et le repère n'est pas touché.
  2. *Sa suite* : une valeur au hasard, renouvelée à chaque tour, avant toute entrée. La base propose la valeur neuve,
     le programme écrit le repère, puis la base la confirme. Le repère doit donc porter la valeur confirmée ou la valeur
     proposée ; dans le second cas, la base la confirme d'abord. Un programme tué entre deux étapes, même plusieurs fois
     de suite, ne ferme pas la bonne base.
- **Lire, comparer et écrire le repère forment un seul geste**, sous un second verrou, exclusif et bref, tenu sur un
  fichier à part. Sans cela, une base et sa copie toute fraîche liraient la même valeur au même instant et passeraient
  toutes les deux. Avec cela, une seule des deux peut avancer ; l'autre est refusée ensuite.
- Le repère s'écrit dans un fichier neuf, qui remplace l'ancien. Illisible ou coupé : aucune entrée.
- **Ces deux verrous se demandent sans attendre**, après les sorties du passage. Pris ailleurs : pas de tour, et nouvel
  essai au passage suivant. Le programme n'a qu'un fil : s'il attendait un verrou tenu par un programme figé, ses
  fermetures attendraient aussi.
- **Admettre une autre base** demande le verrou du poste **seul**, donc aucun autre service ouvert aux entrées, et
  chaque compte prouvé à plat, comme après une restauration (ADR 0056, § 2).
- Le chemin de ces fichiers est **une constante du programme**, jamais un réglage : deux chemins feraient deux verrous.
- **Passage à cette version** : tous services arrêtés. Le nouveau programme refuse les entrées tant que l'ancien mutex
  existe. Un ancien programme relancé sur la base migrée n'ouvre rien : il n'écrit pas la génération du tour avec sa
  commande.
- Le repère garde aussi les noms des comptes rattachés. Une base restaurée où il manque un nom n'ouvre aucune entrée.

**Préalables, tous prouvés avant ce document :**
1. l'ADR 0056 codée et qualifiée avec un seul compte à la fois ;
2. le premier lot de l'ADR 0055, et l'exclusion par dossier de terminal ;
3. les expositions par instrument, avec leur seconde partie, le risque total ;
4. les cinq attentes communes du § 6 supprimées ;
5. la règle des comptes bloqués ;
6. l'accord du propriétaire pour ouvrir plusieurs terminaux de démo à la fois ;
7. la clause 67.4 relue : si XM l'applique aussi aux comptes de démo, le propriétaire décide si l'avertissement devient
   un refus.

### 8. Contrats, migration

- Contrat figé : une version de plus de `SignedEnvelope`, pour le document du § 7, à grouper avec les ADR 0043, 0048 et
  0055. `OrderCommand` et la signature de `tia.move_command` ne changent pas : la génération du tour s'écrit dans une
  colonne à part.
- Migration : l'état partagé, les demandes de tour, la génération sur la commande, les numéros notés sur la ligne du
  droit, le contrôle ajouté à `tia.move_command`, la condition de remise, la fin du document, le battement et la file
  par compte. Bases jetables de la CI d'abord. **Toute base persistante demande un accord distinct.**

## Conséquences

- A, B et C peuvent être mesurés sur la même période.
- **Attendre son tour peut fausser la comparaison.** Un tour dure sans doute quelques secondes : à mesurer. Avec trois
  demandes à la même clôture, le dernier servi attend deux tours. Chaque rapport compte donc, par compte : les tours
  attendus, l'attente la plus longue, les intentions échues en attendant et les refus `OTHERS_CHANGED`. Si un compte
  perd nettement plus d'entrées que les autres, le rapport dit que la comparaison n'est pas équitable.
- **Une coupure de liaison sur un seul compte arrête les entrées de tous** après 30 s, jusqu'à son retour. Les sorties
  continuent.
- Un compte à l'issue inconnue garde son tour, donc retient les entrées de tous, comme dans l'ADR 0056.

## Limites

- **Un geste à la main n'est vu qu'à la lecture suivante** du compte. Sur un compte arrêté, il n'est pas vu du tout :
  l'écran dit depuis quand il n'est pas revérifié.
- La base refuse une preuve absente, mais elle ne relit pas le courtier : elle croit le connecteur, comme pour chaque
  changement d'état.
- La base prouve que l'état n'a pas changé depuis la prise du tour. Elle ne prouve pas que le jugement l'a bien lu : un
  essai le prouve.
- L'indication « elle perd » et le risque en USD bougent avec le cours sans changer le numéro. La moyenne à la baisse
  entre comptes se juge donc sur une image de quelques secondes. C'est acceptable en démo, où elle avertit seulement ; à
  revoir avant le réel.
- La signature du document est vérifiée par la commande qui l'enregistre, pas par la base. La base relit la liste des
  comptes et la date de fin.
- Un ordre en attente peut s'exécuter à un prix moins bon que prévu : son risque réel est relu ensuite.
- Deux postes ne se voient toujours pas. Une seule base d'exploitation.
- Une copie **physique** du dossier de données de PostgreSQL garde l'identifiant du serveur et l'OID. Seule la suite des
  valeurs la distingue : la première des deux qui prend un tour exclut l'autre, même si c'est la copie. Un ancien
  programme sur une autre base, non migrée, ne voit pas le nouveau verrou.
- Une restauration faite dans la même base, par un autre outil, garde le serveur et l'OID. S'il n'y a eu aucun tour
  depuis la sauvegarde, elle passe, et une fin avancée entre-temps est perdue. La commande du projet crée une base
  neuve : elle n'est pas concernée.
- Le droit de lire l'identifiant du serveur, pour le rôle du service, est à vérifier.
- Deux instruments liés, par exemple EUR/USD et GBP/USD, restent comptés à part.

## Essais, rouges d'abord

**Essai 1 : la position qui tarde à apparaître.** Il montre pourquoi une lecture faite après l'issue ne suffit pas.
1. A et B sont à plat. A prend le tour, juge un achat de 0,01 et l'envoie. L'ordre est exécuté.
2. Le faux courtier rend une première liste **sans** cette position, puis la montre à la lecture suivante.
3. A publie son état d'après cette première liste et rend le tour. B le prend aussitôt et juge une vente du même
   instrument.
- **Attendu** : B compte l'achat de A pour son volume entier, d'après la commande, et sa décision porte l'avertissement
  « positions opposées ». Un état publié qui ne cite pas cette entrée : la base refuse la remise.
- **Rouge avec la règle « lecture commencée après l'issue » seule** : la base accepte la remise, B compte zéro pour A,
  et rien n'avertit.

**Essai 1 bis : le même, avec un redémarrage.**
1. A prend le tour n° 7 et envoie son achat. L'ordre est exécuté. Le service est tué avant de publier son état : une
   fois avant d'écrire l'issue, une fois après.
2. A redémarre et reprend le droit : tour n° 8. Si l'issue manquait, la réconciliation l'établit. La première liste de
   positions est vide.
3. A publie son état et rend le tour.
- **Attendu** : la base refuse la remise tant que l'achat du tour n° 7 n'est ni cité, ni prouvé fini.
- **Rouge avec « acceptée pendant ce tour »** : l'achat appartient au tour n° 7, la base ne l'exige pas au tour n° 8, et
  B compte zéro pour A.

**Essai 1 ter : une liste très en retard.**
1. L'achat de A est exécuté. Les listes du courtier restent vides pendant 25 s, sur trois lectures.
2. A publie son état à chaque lecture et rend le tour.
- **Attendu** : l'achat reste compté pour son volume entier aux trois lectures.
- **Rouge si deux absences suffisent toujours** : il disparaît à la deuxième lecture, et B compte zéro pour A.
- Contre-essai : un ordre en attente accepté, jamais vu, puis lu dans l'historique comme expiré sans exécution. Il sort
  de l'état ; il ne compte pas sans fin.

**Essai 2 : la commande d'un ancien tour.** Il montre pourquoi une commande doit porter son tour.
1. A prend le tour n° 7. B est à plat, état n° 3. A juge et signe un achat, valable 30 s.
2. Une position est ouverte à la main sur B : son état passe au n° 4. Le départ de A est refusé, `OTHERS_CHANGED`. La
   commande reste `PENDING`.
3. A rend le tour, puis le reprend 5 s après : tour n° 8, qui note l'état n° 4 de B.
4. La **première** commande est présentée au départ.
- **Attendu** : refus. Elle appartient au tour n° 7, et rien n'est écrit. L'achat ne part qu'après un nouveau jugement,
  qui a lu la position de B.
- **Rouge si la base compare les numéros seuls** : 4 égale 4, l'ordre part, alors que son jugement comptait zéro pour B.

| Autres cas | Attendu |
| --- | --- |
| A et B jugent au même instant | un seul tour ; le second lit l'état du premier, ordre compris |
| Trois comptes demandent à la même clôture, plusieurs fois de suite | servis dans l'ordre des demandes ; aucun compte n'est servi deux fois pendant qu'un autre attend |
| Service tué après sa demande de tour | sa demande tombe après 10 s ; les autres sont servis |
| Compte avec une fermeture `UNKNOWN` ; intention en file | il ne demande pas le tour ; les autres comptes ouvrent |
| Tour rendu avec une commande sans issue, ou un état lu avant l'issue | refus de la base |
| Compte dont la seule commande sans issue est un déplacement de stop qui a sa levée | il prend le tour, puis le rend |
| Reconnexion de B : une liste vide, puis ses positions | elles restent comptées ; aucune baisse publiée sur une seule liste |
| Position fermée et autre ouverte sur B entre deux lectures, même volume ; ou retournée | le numéro monte |
| Taille du contrat ou valeur du point changée | le numéro monte |
| Position ouverte à la main sur B pendant le tour de A | départ de A refusé, `OTHERS_CHANGED` ; rien d'écrit |
| Position de B fermée, réduite, ou stop resserré, pendant le tour de A | le départ de A n'est pas refusé |
| Prix ou swap de B qui bouge | le numéro d'état ne change pas |
| État de B lu depuis 29 s, puis 30 s ; B figé 40 s entre sa lecture et sa publication | permis, refusé ; refusé |
| B arrêté avec une position ; arrêté à plat ; relancé puis tué aussitôt | entrées de A refusées ; permises ; refusées |
| Compte rattaché mais jamais prouvé à plat, ou absent de la configuration de A | entrées de A refusées jusqu'à sa preuve ; il est compté |
| B coupé du courtier, service en marche | entrées de A refusées après 30 s ; fermetures de A libres |
| Position de B sans stop, ou instrument non déclaré | total « inconnu », jamais partiel ; avertissement, les entrées de A restent permises |
| **Chaque verrou de la base tenu par une transaction figée de A, l'un après l'autre ; fermeture sur B** | elle part sans attendre |
| Service de A en marche, intention de B dans la file | A ne la voit pas ; B la prend |
| Service de B arrêté, service de A en marche | l'arrêt de B se voit |
| A figé pendant qu'il tient le verrou du repère ; entrée, puis fermeture, demandées sur B | B n'ouvre rien ; sa fermeture part sans attendre |
| A figé pendant son tour ; fermetures sur A après relance, et sur B | elles partent |
| Réponse perdue au départ, puis rappel, l'état d'un autre ayant changé entre-temps | le passage déjà écrit est retrouvé ; jamais un refus à tort |
| Document signé absent, expiré, d'une autre clé, ou qui oublie un compte ouvert | un seul compte à la fois |
| Document qui expire, ou fin avancée, entre le jugement et le départ | refus |
| Ordre en attente dont l'échéance dépasse la fin du document | refusé au jugement |
| Fin du document avec des positions sur deux comptes | aucune fermeture ; entrées arrêtées jusqu'à ce que tous les autres soient prouvés à plat |
| Deux services de la même base ; puis un service d'une autre base | admis ; refusé |
| A arrêté à plat ; copie logique de la base ; A relancé sur l'original ; B lancé sur la copie, plusieurs essais | B refusé à chaque essai ; A n'est pas gêné |
| Le même, avec une copie physique : les deux au même instant ; puis la copie la première | une seule des deux bases ouvre, l'autre est refusée ensuite |
| État publié qui retire une exposition sans citer sa preuve | refus de la base |
| Trois anciennes entrées fermées ; migration ; preuve à plat avec leur historique ; un tour pris, puis rendu | la remise est acceptée |
| Le même, une des trois absente de l'historique | preuve « à plat » refusée ; aucune entrée, sorties libres |
| Essai 1 ter, puis arrêt du service pendant les 25 s ; preuve « à plat » demandée | refus, jusqu'à la preuve de fin de l'achat |
| Ordre en attente vu, puis exécuté ; listes vides pendant 25 s | il reste compté ; preuve « à plat » refusée |
| Commande sans génération, ou écrite avant la migration | départ refusé |
| Repère coupé en deux par une panne | illisible : aucune entrée, sorties libres |
| B arrêté à plat ; A juge et part ; puis B redémarre pendant un tour de A, sans changer de numéro | permis ; départ refusé |
| A relancé 61 minutes après la preuve de B | entrées de A refusées jusqu'à une nouvelle preuve de B |
| Fin avancée, puis même document enregistré de nouveau ; puis base restaurée d'avant | refusé ; ce document ne vaut plus |
| Demande de tour confirmée après 12 s, puis après 1 s | passée, puis servie à son ancien rang |
| Nouveau programme, ancien mutex présent ; ancien programme sur la base migrée | entrées refusées dans les deux cas |
| Programme tué entre la valeur proposée, le repère et la confirmation, une puis deux fois de suite | le tour suivant est admis |
| Base restaurée où manque un compte rattaché depuis | aucune entrée ; les sorties partent |
| Numéro de compte, serveur, solde ou prix dans l'état partagé ; lecture par l'agent ou le laboratoire | jamais ; refusée |
| Base `SIMULATION` | rien ne change |

## Alternatives écartées

- **Laisser tous les comptes juger ensemble et refuser celui dont l'état a changé** : à la même clôture de bougie, un
  seul passerait et les deux autres perdraient leur entrée à chaque fois. La comparaison serait faussée.
- **Comparer les états sans tour** : deux départs au même instant ne se verraient pas.
- **Garder le tour jusqu'à l'échéance d'une commande refusée**, au lieu de lier la commande à son tour : sûr aussi, mais
  les autres comptes attendraient jusqu'à 30 s de plus.
- **Garder le tour jusqu'à ce que la position apparaisse** : sûr aussi, mais une liste lente retiendrait tous les
  comptes. Compter l'entrée d'après sa commande protège autant.
- **Verrouiller les lignes des autres pendant le départ** : une entrée figée sur A retiendrait une fermeture sur B.
- **Avertir sans refuser au départ** : le total écrit dans la décision pourrait être faux au moment où l'ordre part.
- **Un plafond commun au risque total, en démo** : écarté par la réponse du propriétaire du 2026-12-22. À reconsidérer
  avant le réel.
- **Un seul service pour les trois comptes** : une panne les toucherait tous, et l'ADR 0003 veut un connecteur par
  terminal.

## Une question pour le propriétaire

**Qui autorise l'ouverture simultanée ?**
- **Un document signé par le propriétaire, avec la liste des comptes et une date de fin (recommandé)** : rien ne s'ouvre
  par oubli, et tout s'arrête seul à la date. Coût : un contrat figé de plus.
- Un accord écrit et une commande locale, sans signature : plus simple, mais aucun programme ne peut vérifier qui l'a
  donné, et rien ne s'arrête seul.
