# ADR 0056 — Un seul compte de démo XM ouvre à la fois, et la base le garantit

**Ce que cette règle change pour le propriétaire.** Les comptes de démo A, B et C ouvrent des positions l'un après
l'autre, jamais en même temps. Une entrée à l'issue inconnue sur un seul compte bloque les entrées de tous les comptes
de démo, mais jamais leurs sorties.

Statut : **Approuvée** le 2026-12-24, décision du propriétaire du même jour. Numéro attribué par la coordination.
Documentation seule : le code et sa migration viennent dans une PR à part, essais rouges d'abord.

Précise l'ADR 0003 (un connecteur par terminal), l'ADR 0030 (expériences indépendantes) et la règle absolue 5.

## Contexte

- Le propriétaire a fait de la garde commune entre processus un préalable à toute ouverture simultanée sur plusieurs
  comptes de démo XM.
- Chaque expérience de démo a son compte et aura son service. Deux services lancés séparément ne se voient pas :
  aujourd'hui, seul le propriétaire empêche que deux comptes ouvrent en même temps.
- Le bail du connecteur (migration 0007) garantit un seul processus **par compte**. Le journal des commandes (migration
  0018) laisse partir une entrée à la fois **par compte**. Rien ne vaut **entre** deux comptes.
- Toute entrée XM devra passer par `tia.move_command`, au passage à `SENDING`. C'est le seul endroit commun que deux
  programmes ne contournent pas.
- L'ADR 0030 exclut de mêler les expériences : ni budget, ni perte, ni verrou de perte commun. La garde ne porte donc
  que sur **qui peut ouvrir**.

## Décision

### 1. Invariants

1. Dans la base d'exploitation, **un seul compte à la fois détient le droit d'ouvrir**. Ce droit appartient à un
   processus et porte une génération.
2. Une entrée ne passe à `SENDING` que si l'appelant détient ce droit, à cette génération, avec un battement de moins de
   30 s.
3. **Aucune sortie ne lit ce droit, ne prend un de ses verrous ni n'attend le mutex du § 5** : fermeture, réduction,
   stop resserré, annulation, arrêt d'urgence et gardien. Le perdre ne ferme rien. **Cela vaut aussi dans le
   programme** : la boucle n'a qu'un fil, donc aucune demande du droit ne doit la faire attendre (§ 3).
4. **Un refus de ce droit ne retient jamais une sortie**, même indirectement (§ 3).
5. Le droit ne passe à un autre compte que si le précédent l'a **rendu avec la preuve qu'il est à plat** (§ 4). Un
   battement périmé ne suffit jamais.
6. Aucun réglage, mandat ou mode ne désactive la règle. Aucun document signé ne libère le droit.
7. Le droit ne dit rien des limites : le Risk Engine et le Compliance Engine jugent chaque entrée comme aujourd'hui.
8. **La règle ne vaut que sur une base `OPERATIONAL`.** `tia.move_command` sert aussi à la simulation : une entrée
   simulée part comme avant.

### 2. Le droit d'ouvrir

- Une table d'une seule ligne : compte, terminal, processus, génération, heure de prise, battement. Trois fonctions,
  prendre, battre et rendre, sur le modèle du bail du connecteur. Aucun droit d'écriture direct pour un service.
- **Prendre le droit exige déjà le bail de son compte.** Un service qui ne l'obtient pas démarre quand même, fermé aux
  entrées, et dit pourquoi : il doit pouvoir protéger et fermer ses positions.
- **Sans le droit, le service ne prend aucune intention.** Le contrôle de la base (§ 3) n'est qu'un filet : s'y fier
  ferait juger, signer, puis perdre chaque entrée. Les intentions échues entre-temps s'inscrivent « perdues » juste
  après l'obtention du droit, avant toute entrée, comme l'exige la preuve d'audit.
- Le même compte peut le reprendre après un redémarrage, dès que le battement est périmé, avec une génération de plus.
- **Après une restauration de la base, le droit écrit n'est plus fiable** : il peut nommer un ancien détenteur, ou
  personne, pendant que le vrai a une position. Règle : **aucune entrée, sur aucun compte, tant que chaque compte de
  démo connu n'est pas prouvé à plat** (§ 4). Les sorties partent. Pour le savoir, le poste garde hors de la base la
  dernière génération vue, tous comptes confondus. Une base plus ancienne, ou un repère absent, vaut « base restaurée ».
  Ce repère est un fichier hors de la base **et hors de toute sauvegarde** : restauré avec elle, il dirait la même
  chose. Il s'écrit **avant** la première entrée de chaque génération. Il complète les points de contrôle signés de
  l'ADR 0033, qui détectent déjà une base restaurée ; il ne les remplace pas.
- **Regard du propriétaire après une restauration (erratum 1).** À la bascule vers la base restaurée, qui est déjà son
  geste, il regarde le terminal connecté de chaque compte de démo connu, un à la fois : ni position, ni ordre en
  attente. Il le confirme par une commande locale, compte par compte, une fois la base reconnue comme restaurée. La
  base garde chaque confirmation ; elle vaut pour cette restauration seulement. **Elle s'ajoute à la preuve du § 4 et
  ne la remplace jamais.** Tant qu'il en manque une : aucune entrée, sur aucun compte. Les sorties partent.
- Base de simulation : le droit ne s'y demande pas. La session simulée garde son propre verrou (ADR 0054).

### 3. Où la base le vérifie, et pourquoi l'ordre compte

**Ordre fixe des verrous, toujours le même : entrées du compte, bail, droit d'ouvrir, commande.** Aucune attente croisée
ne peut alors retenir une fermeture, qui ne prend que le bail et sa commande.

**Personne n'attend la ligne du droit.** Le programme n'a qu'un fil : s'il attendait cette ligne, tenue par une
transaction figée d'un autre compte, ses propres fermetures attendraient aussi. Une attente bornée ne suffit pas.
- Les trois fonctions et `tia.move_command` la demandent avec **`SKIP LOCKED`** : une ligne prise ailleurs n'est
  simplement pas rendue, sans attente ni erreur. Pas de ligne : « pas obtenu », et nouvel essai au passage suivant. Dans
  `tia.move_command`, cela devient `OPENING_NOT_HELD`.
- **Pourquoi pas `NOWAIT`** : il lève le code `55P03`, que le bail emploie pour dire « bail perdu ». Mal rattrapé, il
  exclurait un service sain, ou cacherait une vraie perte du bail. Avec `SKIP LOCKED`, ce code ne peut pas naître ici,
  et celui du bail sort comme aujourd'hui.
- **Ligne absente n'est pas ligne prise.** Avec `SKIP LOCKED`, les deux donnent le même résultat vide. La seconde se
  règle seule ; la première est un défaut de la base (droit effacé, restauration incomplète) et bloquerait les entrées
  en silence. La migration crée donc cette ligne, et personne ne peut la supprimer. La lecture sans verrou, faite avant,
  dit la différence : ligne absente, alerte critique et entrées fermées, avec un motif propre à l'écran, jamais « nouvel
  essai ». Dans `tia.move_command`, le refus reste le même dans les deux cas.
- **Un battement manqué ne fait pas perdre le droit.** Il se retente à chaque passage. Au moins trois essais doivent
  tenir dans sa durée de 30 s, soit un essai toutes les 10 s au plus. Au-delà, seules les entrées se ferment.
- Ces appels se placent **après les sorties** du passage.
- Un autre compte lit d'abord le droit sans verrou, et ne demande la ligne que s'il est libre ; il la relit une fois
  prise, car elle a pu changer. Sinon, ses essais répétés feraient refuser des entrées du détenteur.
- **Le verrou des entrées du compte, lui, garde son attente. C'est voulu.** Le rappel d'une entrée à la réponse perdue
  doit attendre la fin de la première tentative pour la voir : tous les refus « rien n'est écrit » en dépendent
  (`command_journal.py`). Un refus immédiat à cet endroit ne prouverait rien, et la passerelle se fermerait, sorties
  comprises.
  - Seule une entrée **du même compte** peut le tenir. La garde commune n'ajoute donc aucune attente d'un compte à
    l'autre.
  - **Limite qui existe déjà** : si une première tentative du compte est figée, son rappel attend, et une fermeture du
    même service attend derrière lui, au plus la durée réglée pour les verrous. À traiter avec le journal des commandes,
    pas ici.

Entre le bail et le droit, la fonction cherche d'abord si le passage est déjà écrit, sans verrou. **Le droit se vérifie
après cette recherche**, plus précisément après les refus « commande échue » et « horloge », et avant les conditions de
la preuve d'audit (migration 0020).
- La passerelle ne garde les sorties libres que si le refus **prouve que rien n'est écrit**. Un refus placé avant la
  recherche ne le prouve pas : une première tentative, à la réponse perdue, a pu réussir. La passerelle se fermerait
  alors, **sorties comprises**.
- Le nouveau refus, `OPENING_NOT_HELD`, entre donc dans la liste fermée des refus certains (`_NOTHING_WRITTEN`). Un
  essai le prouve.
- **La commande refusée reste `PENDING`**, puis devient `EXPIRED` au balayage, 30 s au plus après sa signature. Personne
  ne la renvoie, et rien de plus ne s'écrit : une écriture après un refus pourrait échouer à son tour.
- **L'âge du battement se lit avec `clock_timestamp()`**, comme pour le bail. `now()` garde l'heure du début de la
  transaction : un processus figé après l'avoir ouverte ferait passer un battement périmé pour frais.
- **Une transaction ne reste pas ouverte sans fin** : attente de verrou bornée, et transaction inactive fermée par la
  base, pour le rôle d'exécution. Les durées se règlent dans la configuration. **Le service relit ces délais au
  démarrage : absents, aucune entrée.** Ils se posent sur la base d'exploitation seule, car DEV-SIM emploie le même
  rôle. Une restauration ordinaire les perd : c'est démontré sur une copie restaurée le 2026-12-22.

**Le cas du processus figé entre `SENDING` et l'envoi.** À son réveil, l'ordre peut partir. C'est sûr parce qu'aucun
autre compte n'a pu prendre le droit entre-temps : la commande n'a pas d'issue, donc le compte n'est pas à plat.

### 4. Rendre le droit : la preuve que le compte est à plat

Seul le service du compte peut rendre le droit, à son arrêt ou sur demande. La fonction prend les verrous dans l'ordre
du § 3 : entrées du compte, bail, droit. Sans le premier, une entrée passerait entre le contrôle et la remise. Elle
demande les trois sans attendre : l'un d'eux est pris, le droit n'est pas rendu, et le service réessaie au passage
suivant. Le service donne **deux lectures du courtier**, selon les règles de l'amendement 1 de l'ADR 0048 :
- complètes, attestées par le connecteur, distinctes, de la même session, espacées de 10 s au moins ;
- **aucune position, aucun ordre en attente, marge utilisée nulle.** Une seule lecture ne suffit pas : la première liste
  peut être vide juste après la connexion (`H-XM-POSITIONS-SYNC`) ; La lecture attestée existante lit les positions et
  la marge, **pas les ordres en attente**, qui peuvent ne prendre aucune marge : cette lecture est à ajouter ;
- la première **commence après** l'issue de la dernière commande du compte ;
- **tout ce que le compte a ouvert a sa preuve de fin**, lue dans l'historique après la seconde lecture (erratum 1).

**Preuve de fin (erratum 1).** Deux listes vides peuvent manquer un achat exécuté que le courtier ne montre pas encore.
La preuve porte donc sur deux sources réunies : chaque entrée acceptée que la base connaît, et chaque ordre d'ouverture
que l'historique entier du compte montre, même passé à la main. « Acceptée » veut dire `SENT`, `FILLED` ou
`PARTIALLY_FILLED`, même après un passage par `UNKNOWN`. Pour chacun :
- l'ordre d'ouverture est lu dans l'historique comme **terminé** : un reliquat encore ouvert peut s'exécuter ensuite ;
- soit rien n'a été exécuté : ordre annulé, expiré ou refusé, volume restant égal au volume demandé ;
- soit ses transactions d'entrée donnent le même volume exécuté que lui, et les transactions de sortie de sa position
  couvrent ce volume en entier. Une fermeture par une position opposée (`OUT_BY`) compte. Un ordre exécuté dont la
  transaction n'est pas encore visible n'a pas sa preuve.

Le lien se fait par le numéro d'ordre rendu par le courtier. Si la réponse s'est perdue, il se fait par le commentaire
d'ordre, confirmé par le symbole, le sens, le volume et le stop. Sans l'un des deux, ou en cas de doute, il n'y a pas de
preuve. Une erreur de lecture, ou une ligne que le programme ne sait pas classer, ne vaut jamais « rien trouvé ».

La base garde chaque preuve de fin, en ajout seul. **S'il en manque une, le droit reste tenu et le service réessaie au
passage suivant. Toutes les fermetures restent libres.**

**Deux horloges, et une règle pour chacune.**
- **L'ordre se juge sur l'horloge du poste seule.** Le journal garde déjà l'heure de l'issue notée par le connecteur
  (`noted_at`) ; le début de la première lecture vient de la même horloge. Une horloge du poste reculée entre-temps
  donne donc un refus. C'est la règle de l'amendement 1 de l'ADR 0048.
- **L'âge se juge sur l'heure de la base.** Le service lit cette heure juste avant la première lecture et juste après la
  seconde. **Un écart de plus de 5 s avec le poste, ou illisible, à l'un des deux moments : pas de preuve.** C'est la
  tolérance déjà retenue pour cet amendement.
- Les 10 s entre les deux lectures se comptent sur l'horloge murale et sur l'horloge monotone.

La base revérifie elle-même ces points, et lit dans son journal qu'aucune commande du compte n'est sans issue ni encore
valable. **Une exception, une seule** : un déplacement de stop `UNKNOWN` qui a sa levée (`tia.stop_move_releases`) ne
compte pas. Il reste `UNKNOWN` pour toujours ; sans cette exception, le droit ne serait jamais rendu. Elle ne peut pas
vérifier qu'une lecture a eu lieu : elle croit le connecteur, comme pour chaque changement d'état.

**Âge maximal de la preuve : 60 minutes**, valeur retenue. Au-delà, le premier compte se relance pour la refaire.
Raison : une position peut avoir été ouverte à la main depuis. Limite : même récente, la preuve ne voit pas un geste
fait juste après.

**Droit non rendu** (service tué, poste éteint) : seul le même compte peut le reprendre. Il redémarre, prouve et rend.

### 5. Le mutex du poste

Tout service ouvert aux entrées prend en plus un mutex Windows, dans l'espace `Global\`, pour couvrir deux bases sur un
même poste.
- **Il ne retient que les entrées.** Le service démarre sans lui, et aucune sortie ne l'attend. N'importe quel programme
  du poste peut créer ce nom ou le garder : l'effet se limite alors à empêcher d'ouvrir.
- Tenu, inaccessible ou illisible : pas d'entrée. Abandonné par un programme mort : il se reprend, et la base reste
  juge.
- **Tant que le processus du premier compte existe, même figé, le second n'ouvre pas.** C'est voulu.
- Hypothèse à constater : un service et la session du propriétaire voient bien le même nom.
- **Limite** : deux postes avec deux bases ne se voient pas. La règle reste humaine : une seule base d'exploitation.

### 6. Contrats, migration

- Aucun contrat figé ne change. La liste des refus du journal gagne un nom.
- Une migration : la table, ses trois fonctions et le contrôle dans `tia.move_command`. Essai sur les bases jetables de
  la CI. **Toute base persistante, DEV-SIM comprise, demande un accord distinct.**

### 7. Ce que cette ADR ne décide pas

Le trading simultané sur plusieurs comptes. Il demandera un amendement : chaque jugement devra citer l'état le plus
récent des autres comptes, et la base refuser un départ si cet état a changé. Exigence déjà connue : une entrée lira
l'état des autres **sans verrouiller leurs lignes**, sinon une entrée figée sur un compte retiendrait une fermeture sur
un autre. D'ici là, un seul terminal de démo est ouvert à la fois.

## Deux questions posées avec ce texte, et les réponses du propriétaire

1. **Un compte peut-il ouvrir alors que l'autre tient encore une position ? Réponse, le 2026-12-24 : non.** C'est ce qui
   est écrit ci-dessus : les deux risques ne vivent jamais ensemble sans se voir. Coût : une position longue sur A
   retient les entrées de B.
   - Écarté : B ouvre dès que le service de A est arrêté sans commande en doute. Le risque des deux comptes s'ajouterait
     alors sans que personne ne le montre.
2. **Un compte bloqué bloque alors tous les autres. Quand fixer la règle ? Réponse, le 2026-12-24 : avant le premier
   ordre XM**, dans un texte à part, avec « nom retiré » de l'ADR 0055. Cette ADR n'en invente aucune. Deux cas connus :
   - un compte de démo **expiré** ne peut plus prouver qu'il est à plat ;
   - une **entrée à l'issue inconnue** tient déjà son compte sans fin (ADR 0048). Avec cette garde, elle tient aussi les
     entrées de tous les autres.

## Conséquences

- Les expériences A, B et C se succèdent au lieu de se chevaucher, tant que l'amendement du § 7 n'existe pas. Leur
  comparaison demande pourtant la même période de mesure (ADR 0030) : **elle ne sera donc pas possible avec cette seule
  étape.**
- Changer de compte demande un arrêt propre : environ dix secondes de plus, pour les deux lectures.
- Si la base est injoignable, aucune entrée ne part, comme aujourd'hui.
- Après une restauration, chaque compte de démo doit être prouvé à plat avant la première entrée. Un compte bloqué les
  retient donc toutes (question 2).
- **Limites de la preuve « à plat » (erratum 1).** Le retard réel des listes et de l'historique chez XM n'est pas
  mesuré. Une position ouverte à la main, que ni les listes ni l'historique ne montrent encore, passe toujours. On
  suppose que XM garde le commentaire d'ordre : ce n'est pas constaté.
- **Base restaurée et historique en retard (erratum 1)** : les deux sources se taisent, et un compte peut être déclaré
  « à plat » à tort. Aucune lecture ne ferme ce cas : le regard du propriétaire (§ 2) le couvre.

**Essais, rouges d'abord**

| Cas | Attendu |
| --- | --- |
| deux comptes, départ d'entrée au même instant | un seul part |
| A figé, battement périmé ; B demande le droit | refus : A ne l'a pas rendu. B n'ouvre pas tant que le processus d'A existe |
| A arrêté, relancé, prouvé à plat, droit rendu ; B demande le droit | B ouvre |
| A figé entre `SENDING` et l'envoi, puis réveillé | son ordre peut partir ; B n'avait pas pu prendre le droit |
| A figé après l'ouverture de sa transaction, avant l'appel, plus de 30 s | refus : l'heure lue est celle de l'instant |
| transaction d'entrée d'A figée ; fermeture sur B | la fermeture part |
| service sans le droit, ou mutex tenu ailleurs ; fermeture demandée | elle part |
| ligne du droit tenue par la transaction figée d'un autre compte ; **entrée, puis fermeture, demandées dans le même service** | entrée refusée aussitôt, rien d'écrit ; la fermeture part sans attendre |
| première tentative d'entrée à la réponse perdue, puis rappel pendant que la ligne du droit est prise | le rappel retrouve le passage déjà écrit ; jamais un refus à tort |
| ligne du droit tenue ailleurs ; code rendu au programme | jamais `55P03` ; le bail reste tenu |
| ligne du droit absente de la base | entrées fermées, sorties libres ; alerte critique, motif différent de « pas obtenu » |
| suppression ou `TRUNCATE` de cette ligne, par tout rôle | refus |
| bail réellement perdu, ligne du droit libre | `55P03` sort toujours, comme aujourd'hui |
| un, puis deux battements du droit manqués, puis un réussi | le droit reste tenu |
| B essaie sans cesse d'obtenir le droit tenu par A | aucune entrée d'A n'est refusée de ce fait |
| service sans le droit, intentions en file | aucune n'est prise ni signée ; échues, elles sont inscrites « perdues » avant la première entrée |
| déplacement de stop `UNKNOWN` avec sa levée, compte à plat | le droit se rend ; sans levée, refus |
| entrée et remise du droit au même instant | l'une des deux seulement |
| réponse perdue, puis rappel | jamais deux départs ; la passerelle garde les sorties ouvertes |
| refus `OPENING_NOT_HELD` | la passerelle retient les entrées seules |
| droit rendu avec une seule lecture, deux lectures à 9,9 s, une marge non nulle, une position, un ordre en attente | refus |
| droit rendu avec une commande `SENDING` ou `UNKNOWN`, ou une lecture commencée avant l'issue de la dernière commande | refus |
| achat exécuté, puis listes vides pendant 25 s, marge lue nulle ; remise demandée (erratum 1) | refus, le droit reste tenu ; une fermeture part sans attendre |
| le même, avec un arrêt et un redémarrage du service juste après l'envoi (erratum 1) | refus, pareil |
| le même, une fois la position fermée et sa transaction lue (erratum 1) | le droit se rend |
| 0,02 demandés ; 0,01 exécuté puis fermé ; le reste attend encore ; listes vides (erratum 1) | refus : l'ordre n'est pas terminé |
| position fermée à moitié, puis liste vide (erratum 1) | refus : les sorties ne couvrent pas tout le volume |
| ordre lu comme exécuté, sa transaction pas encore visible (erratum 1) | refus |
| ordre en attente expiré sans exécution, lu dans l'historique (erratum 1) | le droit se rend |
| position ouverte à la main ; redémarrage ; listes vides ; l'historique la montre (erratum 1) | refus |
| réponse du courtier perdue ; entrée retrouvée par son commentaire, puis fermée (erratum 1) | le droit se rend |
| réponse perdue ; commentaire effacé, ou deux ordres possibles (erratum 1) | refus, le droit reste tenu |
| erreur pendant la lecture de l'historique (erratum 1) | refus, le droit reste tenu |
| base restaurée d'avant un achat ; l'historique montre cet achat, sans fermeture (erratum 1) | refus ; aucune entrée sur aucun compte |
| base restaurée, preuves complètes, un compte pas encore confirmé (erratum 1) | aucune entrée sur aucun compte ; les fermetures partent |
| base restaurée, tous les comptes confirmés, une preuve manquante (erratum 1) | aucune entrée sur aucun compte |
| confirmation d'une restauration précédente (erratum 1) | ne compte pas |
| preuve de plus de 60 minutes | refus : à refaire |
| battement du droit, horloge du poste reculée | sans effet : l'heure de la base décide |
| preuve « à plat » : horloges du poste et de la base à plus de 5 s, avant ou après les lectures ; heure de la base illisible | preuve refusée |
| preuve « à plat » : horloge du poste reculée après l'issue de la dernière commande | preuve refusée |
| base restaurée : ancien détenteur, ou aucun, alors qu'un autre compte a une position | aucune entrée sur aucun compte ; la fermeture part |
| repère du poste absent | comme une base restaurée |
| délais du rôle d'exécution absents au démarrage | le service tourne, sans entrée |
| base `SIMULATION` | une entrée simulée part comme avant |
| second service, sur une autre base du même poste | il démarre, sans entrée |

## Alternatives écartées

- **Compter sur le propriétaire** : c'est la règle actuelle. Elle ne résiste ni à une erreur de lancement, ni à un
  service relancé tout seul.
- **Laisser un autre compte prendre un droit au battement périmé**, comme pour le bail : un compte figé n'est pas un
  compte à plat.
- **Lire la preuve dans `tia.durable_readings`** (première version de ce texte) : aucun programme n'y écrit encore, et
  une seule lecture y ferait foi.
- **Un verrou de session PostgreSQL**, comme en simulation : perdu avec la connexion, il n'arrête pas un processus qui
  croit encore l'avoir.
- **Un seul service pour tous les comptes** : une panne les toucherait tous, et l'ADR 0003 veut un connecteur par
  terminal.
- **Refuser au jugement plutôt qu'au départ** : du temps passe entre les deux, et un autre compte peut ouvrir pendant ce
  temps.
