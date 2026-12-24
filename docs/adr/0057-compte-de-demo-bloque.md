# ADR 0057 — Un compte de démo bloqué : le relancer, le retirer, ou le mettre en quarantaine

Statut : **Approuvée** le 2026-12-24, décision du propriétaire du même jour : oui aux questions 1 et 2, et la question 1
**en démo seulement**. Documentation seule : aucun code, aucune migration. C'est le texte que l'ADR 0056
demande avant le premier ordre XM, et la « quarantaine » annoncée par l'ADR 0048.

- **Applique** la décision du propriétaire du 2026-12-18 : « OUI au maintien du blocage des entrées tant que l'issue
  reste inconnue. Prévoir ultérieurement la mise en quarantaine d'un compte définitivement ambigu, sans réouverture
  injustifiée. »
- **S'appuie sur** l'ADR 0055 (un nom, un seul compte, et « nom retiré ») et sur l'ADR 0056 avec son erratum 1.
- **Exception à signaler** : à la question 1 de l'ADR 0056, le propriétaire a répondu qu'un compte n'ouvre pas tant
  qu'un autre tient une position. Une quarantaine laisse les autres ouvrir alors qu'une position oubliée reste possible,
  sans être probable. C'est pourquoi elle demande sa signature, compte par compte.
  - **Deux invariants adoptés de l'ADR 0056, § 1, changent aussi**, pour une quarantaine seulement. L'invariant 5 veut
    que le droit passe à un autre compte seulement après la preuve « à plat ». L'invariant 6 dit : « Aucun document
    signé ne libère le droit. » Ici, un document signé le libère sans cette preuve.
  - *Exemple.* A achète 0,01 lot d'EUR/USD, avec un stop à 30 pips. La réponse se perd, et ni les listes ni l'historique
    ne montrent jamais l'achat. A est mis en quarantaine, puis B achète aussi. Si l'achat de A existait quand même et
    que le cours baisse, les deux perdent : environ 3 USD de plus du côté de A, hors coûts et écart de cours. Personne
    ne surveille cette position ; seul son stop chez XM la ferme.

**En bref.** Un compte qui ne peut plus prouver qu'il est vide arrête les entrées de tous les autres. Ce texte propose
de l'écarter pour toujours, sur signature du propriétaire et après deux jours de contrôles. Les autres rouvrent. La
perte possible de ce compte s'affiche et avertit, à chaque décision. **En démo, elle ne refuse aucune entrée** : le
risque total n'y a pas de plafond commun, selon la réponse du propriétaire du 2026-12-22.

## Contexte

Un compte rend le droit d'ouvrir seulement s'il prouve qu'il ne tient plus rien. S'il ne peut pas le prouver, **aucun
autre compte n'ouvre, sans limite de durée**. Quatre causes connues :

| Cause | Le compte se lit encore ? |
| --- | --- |
| service arrêté, terminal fermé, liaison coupée | oui, après une relance |
| entrée, fermeture ou annulation dont l'issue reste inconnue (ADR 0048) | oui |
| entrée acceptée, dont l'historique du courtier ne montre pas la fin (erratum 1 de l'ADR 0056) | oui |
| compte de démo expiré ou fermé par XM | **non, plus jamais** |

## Décision

### 1. Trois sorties, dans cet ordre

| Sortie | Quand | Preuve |
| --- | --- | --- |
| **Relancer** | toujours en premier | le compte prouve qu'il est à plat, comme d'habitude |
| **Retirer le nom** (ADR 0055) | le compte ne servira plus, et il peut encore prouver qu'il est à plat | la même, et aucune commande sans fin |
| **Quarantaine** | la preuve est impossible, et le reste | § 2 |

**Un cas ordinaire se règle d'abord ailleurs.** La réponse d'une fermeture se perd, et le stop ferme la position au même
moment : la fermeture reste sans issue, alors que la fin de la position peut être prouvée. L'amendement 2 de l'ADR 0048,
un texte à part, traitera ce cas ; la quarantaine reste le dernier recours. Ce texte tient aussi sans lui : ce cas
suivrait alors la règle commune, avec un pire cas nul pour cette position.

### 2. Ce que la quarantaine exige

**Compte encore lisible**
1. Deux constats, faits **deux jours de trading différents**, le terminal relancé entre les deux. Le connecteur le
   vérifie : il note l'heure de démarrage du terminal, et celle du second constat doit être postérieure au premier.
2. À chaque constat, toute la preuve « à plat » est réunie, sauf la fin des expositions restantes (§ 3) : aucune
   position, aucun ordre en attente, marge nulle, historique lu sans erreur.
3. **Une position ou un ordre visible : refus.** Le propriétaire le ferme d'abord dans MetaTrader 5.

**Compte devenu illisible**
1. Deux refus de connexion par le serveur, constatés par le connecteur, deux jours de trading différents. Une panne de
   réseau n'est pas un refus. Seul le code exact du refus d'identification compte (-6) ; un code inconnu n'en est pas
   un. Il est enregistré en base. Ce que XM rend pour un compte expiré n'est pas établi (hypothèse
   `H-XM-DEMO-EXPIRED-CODE`) : tant que ce n'est pas constaté, ce cas ne s'applique pas.
2. **La confirmation de XM que ce compte est expiré ou fermé**, lue par le propriétaire, avec sa date. Le refus seul ne
   prouve rien : un mot de passe changé donne le même.

**Dans les deux cas**
- **Préalable : le calcul et l'affichage du risque total de tous les comptes**, décrits dans l'amendement 1 de
  l'ADR 0056, § 5. Sans eux, rien ne compterait le pire cas : la commande refuse. Si cet amendement n'est pas adopté, il
  manque ce seul calcul, à écrire à part ; le reste de ce texte ne change pas.
- Toutes les commandes du compte sont échues, et tous les services sont arrêtés. La commande prend elle-même le verrou
  du poste (ADR 0056, § 5) : un programme encore vivant, même figé, la fait échouer.
- Un document signé par la clé du propriétaire, valable 24 heures et une seule fois : le même que celui de l'ADR 0055,
  avec une opération de plus. Il cite le compte par son nom, chaque exposition restante (§ 3), le pire cas ou la mention
  « inconnu », et le motif. Ni numéro de compte, ni serveur.
- Les preuves sont refaites à l'application, sauf la confirmation de XM : le second constat peut être celui-là. Chaque
  lecture de MetaTrader 5 attend la confirmation du jour du propriétaire, comme les autres. La ligne de quarantaine fait
  foi seule. Le journal d'audit s'écrit juste après, dans sa propre transaction ; s'il manque, il est repris au
  démarrage suivant.

### 3. Ce que la quarantaine fait

**Elle ne dit pas que le compte est vide. Elle dit qu'il n'ouvrira plus jamais, et que les autres comptent son pire
cas.**

- **Le compte n'ouvre plus jamais, et la base le vérifie elle-même** à chaque départ d'une entrée, dans
  `tia.move_command`, après le verrou des entrées. Un service figé avant la quarantaine et réveillé après n'ouvre donc
  rien. Ni son nom ni son numéro ne resservent. Un nouveau compte prend un nom neuf et un mandat neuf.
- **Il ne retient plus les autres.** La commande libère le droit d'ouvrir s'il le tenait, et augmente sa génération : un
  ancien détenteur ne peut plus ni le prolonger, ni le rendre. Elle prend ses verrous dans l'ordre de l'ADR 0056, § 3,
  sans attendre. Elle sort aussi le compte de la liste de ceux qui doivent prouver qu'ils sont à plat.
- **Son pire cas reste compté, sans limite de durée** : volume entier, perte jusqu'au stop, coûts compris. Il figure
  dans le risque total. Chaque décision des autres comptes porte l'avertissement « compte en quarantaine », et l'écran
  le montre en permanence. Plusieurs quarantaines s'additionnent.
- **Comment il se calcule.** Pour une entrée : la perte au stop écrite dans la décision de risque liée, coûts compris,
  plus l'écart de prix que l'ordre permettait. Pour une position lue : son volume et son stop. **Un pire cas n'est
  jamais négatif** : un stop déjà en gain compte zéro, sinon il diminuerait le risque affiché des autres.
- **Les expositions restantes**, donc le pire cas, réunissent :
  1. toute entrée acceptée sans preuve de fin, **quel que soit son état**, même `FILLED` ;
  2. toute commande sans issue ; une fermeture compte la position qu'elle visait ;
  3. les positions et les ordres de la dernière lecture connue, si le compte est illisible ;
  4. tout ordre d'ouverture que l'historique montre sans fin, même passé à la main.

  La même exposition vue par deux voies compte une fois. Une exposition dont la fin est prouvée ne compte pas.
- **Le pire cas vaut « inconnu », jamais un nombre**, dans trois cas : une exposition restante n'a pas de stop connu ;
  le compte est illisible et aucune lecture complète de ses positions et de ses ordres n'est enregistrée ; ou le compte
  est illisible et la base a été restaurée depuis cette lecture, car elle a pu oublier des entrées. Le document signé le
  dit. Le risque total s'affiche alors « inconnu » aussi longtemps que la quarantaine dure.
- **Aucune commande ne change d'état.** Une issue inconnue reste inconnue. Une signature n'est jamais une preuve du
  courtier.
- **Elle ne remet aucune perte à zéro et ne libère aucun budget.** Les pertes du compte restent comptées dans son
  mandat, ses budgets consommés le restent, et ses verrous aussi. Un mandat qui couvre plusieurs comptes garde les
  pertes de celui-ci. La quarantaine n'est pas un moyen d'échapper à une limite.
- **Ses sorties restent libres.** S'il se lit encore, son service peut repartir pour fermer et protéger, jamais pour
  ouvrir.

### 4. Ce qui peut changer ensuite

- **Une position ou un ordre reparaît sur ce compte** : alerte critique, et plus aucune entrée sur aucun compte. Les
  fermetures restent libres. Le propriétaire ferme la position. Les entrées des autres reprennent après une preuve « à
  plat » complète (ADR 0056, § 4, et son erratum 1), sauf pour les expositions déjà citées dans le document signé. **Ce
  blocage est écrit en base** : il survit au redémarrage de tous les services.
- **Le courtier donne enfin la preuve de la fin d'une exposition** : elle s'applique, et cette exposition sort du pire
  cas. La preuve qu'une entrée a été exécutée ne retire rien. Le compte, lui, n'ouvre toujours pas.
- **Base restaurée d'avant la quarantaine** : la quarantaine est perdue, donc le compte bloque de nouveau. C'est le sens
  prudent. Il faut un nouveau document signé. Si le compte est devenu illisible, son pire cas vaut alors « inconnu »
  (§ 3).

### 5. Éviter d'en arriver là

Un compte qui va expirer peut encore prouver qu'il est à plat. Le retirer avant coûte peu ; le mettre en quarantaine
après coûte plus.
- Au premier rattachement, le propriétaire note la date de fin du compte, s'il la connaît.
- **Sept jours calendaires avant cette date** (valeur proposée), le compte n'ouvre plus. Un ordre en attente déjà posé
  est annulé ce jour-là, sinon il pourrait encore ouvrir. Les positions suivent leurs règles normales : aucune n'est
  fermée pour cette raison. Tant qu'il en reste une, une alerte part chaque jour, jusqu'au dernier, et le propriétaire
  décide. Une fois le compte à plat, il retire le nom.
- Date inconnue : l'écran le dit, sans rien bloquer.
- L'ADR 0055 prévoit « nom retiré » pour un nom rattaché au mauvais compte. Ce texte l'étendrait à un compte qui ne
  servira plus, avec les mêmes preuves.

### 6. Démo seulement

En réel, un compte en doute bloque tout. Aucune quarantaine n'y existe, et ce texte n'en prépare aucune.

## Mise en œuvre

- Elle entre dans le second lot de l'ADR 0055, avant le premier ordre XM : une opération de plus dans le document signé
  et dans la même migration. Aucune base persistante sans un accord distinct.
- Cette migration réécrit `tia.move_command` : elle prend son rang parmi celles qui touchent cette fonction.
- **Préalables de code** : enregistrer aussi en démo XM les positions lues, ce que seule la session simulée fait
  aujourd'hui ; y ajouter les ordres en attente, ce qui peut demander un changement de contrat, donc une décision à
  part ; enregistrer le code de refus de MetaTrader 5 ; enregistrer, avec chaque constat, l'heure de démarrage du
  terminal, que le connecteur sait déjà lire ; écrire pour XM l'annulation d'un ordre en attente à la date du § 5.
- Si l'amendement sur le trading simultané est adopté, son tableau du § 3 gagne une ligne : « en quarantaine : son pire
  cas ; entrées permises ». Ses avertissements sur les positions opposées comptent aussi ce pire cas.

## Conséquences

- Positif : un compte expiré n'arrête plus tout le projet.
- Négatif : deux jours de trading sans aucune entrée, au moins. Un compte neuf à créer par le propriétaire, un mandat à
  signer, et la mesure de l'expérience de ce compte repart de zéro.

**Limites**
- **Une position oubliée peut exister.** Seul son stop chez XM la protège, et il réduit la perte sans la garantir.
- Sur un compte illisible, une position ouverte à la main après la dernière lecture n'est vue par rien : ni la base, ni
  la lecture, ni le pire cas. Le propriétaire le dit dans le motif s'il en a ouvert une.
- Un compte en quarantaine n'est plus surveillé, sauf si le propriétaire relance son service.
- La durée de vie d'un compte de démo chez XM, et le sort de ses positions à la fin, **ne sont pas établis** (hypothèse
  `H-XM-DEMO-EXPIRY`, à inscrire dans `docs/runbook/xm-facts.md`). Les pages publiques de XM n'ont pas pu être lues. À
  demander à XM.
- En démo, le pire cas avertit ; il n'empêche aucune entrée.
- La base ne relit pas le courtier : elle croit le connecteur. Elle ne vérifie pas non plus la confirmation de XM : elle
  garde ce que le propriétaire a signé.

## Essais, rouges d'abord

| Cas | Attendu |
| --- | --- |
| Quarantaine demandée après un seul constat ; après deux constats le même jour ; sans relance du terminal entre les deux | refus ; pour la relance, l'heure de démarrage du terminal décide |
| Une position, un ordre en attente ou une marge non nulle à l'un des constats | refus |
| Historique illisible à l'un des constats | refus |
| Compte illisible : liaison coupée, ou code inconnu, au lieu du refus d'identification exact | refus |
| Compte illisible : deux refus du serveur, sans confirmation de XM dans le document | refus |
| **Lecture à 10:00 ; achat exécuté à 10:01, `FILLED` ; compte illisible à 10:02** | l'achat est dans le pire cas et dans le document, pour son volume entier |
| Compte illisible : dernière lecture avec une position sans stop | acceptée ; pire cas « inconnu », dit dans le document |
| Compte illisible, base restaurée d'avant une entrée ; ou aucune lecture enregistrée | pire cas « inconnu », jamais zéro |
| Compte lisible : ordre passé à la main, que l'historique montre sans fin | acceptée ; cet ordre est dans le pire cas |
| Même position vue par la dernière lecture et par la base | comptée une fois |
| Dernière lecture avec une position dont le stop est déjà en gain | elle compte zéro ; le risque des autres ne baisse pas |
| Calcul du risque total absent | refus |
| Compte illisible : dernière lecture avec une position et son stop | acceptée ; cette position est dans le pire cas |
| Fermeture en doute, position absente ; fin de la position prouvée, puis non prouvée | elle compte zéro ; elle compte la position entière |
| Service du compte encore vivant, même figé | refus |
| Document expiré, déjà utilisé, d'une autre clé, d'un autre compte, ou qui oublie une exposition restante | refus |
| Quarantaine appliquée ; le compte tenait le droit d'ouvrir | droit libéré dans la même transaction ; un autre compte le prend |
| Entrée demandée sur le compte en quarantaine ; même numéro sous un nom neuf | refus |
| Fermeture demandée sur le compte en quarantaine | elle part |
| Service qui n'a pas le verrou du poste, figé avant la quarantaine, réveillé après | son entrée est refusée par la base ; sa fermeture part |
| Ancien détenteur du droit, qui le prolonge ou le rend après la quarantaine | sans effet : la génération a changé |
| Un des verrous est pris au moment de la quarantaine | refus, rien d'écrit ; le propriétaire relance |
| Panne juste après la ligne de quarantaine, avant le journal d'audit | la quarantaine tient ; le journal est repris au démarrage suivant |
| Budgets de perte et verrous du compte, lus avant puis après la quarantaine | identiques ; rien n'est remis à zéro |
| Mandat sur plusieurs comptes, dont un en quarantaine après une perte | la perte y reste comptée ; aucun budget n'est rendu aux autres |
| Décision d'un autre compte | elle porte l'avertissement et le pire cas, pour le volume entier |
| Commande en doute, après la quarantaine | toujours `UNKNOWN` au journal |
| Position qui reparaît sur le compte en quarantaine ; puis tous les services redémarrent | aucune entrée sur aucun compte, avant comme après ; alerte ; les fermetures partent |
| La même position fermée ; une seule lecture vide, puis la preuve complète | toujours bloqué, puis les autres rouvrent |
| Preuve tardive : l'entrée a été exécutée ; puis sa fin | elle reste comptée ; elle sort du pire cas, et le compte n'ouvre toujours pas |
| Base restaurée d'avant la quarantaine | le compte bloque de nouveau |
| Compte de type réel dans le document | refus |
| Ordre en attente posé, date de fin dans 7 jours | annulé |
| Position encore ouverte la veille de la fin | aucune fermeture automatique ; alerte chaque jour |
| Date de fin dans 8 jours, puis dans 7 jours ; date inconnue | entrées permises, puis refusées ; permises, avec la mention à l'écran |

## Alternatives écartées

- **Ne rien prévoir** : un seul compte expiré arrête tout, sans fin.
- **Libérer après un délai** : le temps qui passe ne prouve rien (ADR 0048, § 4).
- **Croire la déclaration du propriétaire que le compte est vide** : l'ADR 0048 l'interdit. Ici, sa signature accepte un
  risque compté ; elle n'affirme aucun fait du courtier.
- **Repartir d'une base neuve** : cela effacerait les pertes et le doute au lieu de les traiter.

## Questions pour le propriétaire

**Question 1. Quand un compte de démo ne peut plus prouver qu'il est vide, acceptez-vous que les autres rouvrent après
sa mise en quarantaine, signée par vous ?** Je recommande oui, avec toutes les conditions du § 2. Ce oui change aussi,
pour ce seul cas, les invariants 5 et 6 de l'ADR 0056. Avec un non, un seul compte expiré ou ambigu arrête les entrées
de tous les comptes, sans fin.

**Question 2. Un compte dont vous connaissez la date de fin doit-il cesser d'ouvrir sept jours avant, pour être retiré
proprement ?** Je recommande oui. Avec un non, il ouvre jusqu'au bout, et une position ouverte ce jour-là mène à une
quarantaine.
