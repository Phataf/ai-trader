# ADR 0048, amendement 3 — Ordre annulé, disparu chez le courtier : le geste qui rouvre les entrées

Statut : **Proposé le 2026-12-27.** Le propriétaire a accepté le geste le même jour, à une condition : « l'amendement
de l'ADR 0048 et le diff me sont montrés avant tout commit, et le code est prouvé avant le premier ordre XM ». Rien de
ce texte ne s'applique avant son accord sur ces mots.

La question à laquelle il a répondu oui : « acceptez-vous ce geste, seulement quand le compte est vide et que son
solde s'explique ? »

## Contexte

- Le programme annule un de ses ordres en attente, puis cherche son sort. Si le courtier ne montre plus cet ordre,
  rien ne prouve qu'il ne s'est pas exécuté. Les entrées du compte restent alors fermées sans fin (« Conséquences »,
  décision 0048-FIN), et aucun document signé n'y change rien (§ 5, invariants 1 et 2).
- **Ce cas doit rester rare.** Une entrée au marché ne laisse aucun ordre en attente (ADR 0045), si le courtier
  respecte cette demande. La règle du pire prix refusera les entrées limite et stop : elle est écrite, mais rien ne
  l'appelle encore pour XM. Le geste est une précaution.
- Le propriétaire voit sur l'écran du terminal ce que le programme ne sait pas prouver : l'historique entier du
  compte.

## Décision

### 1. La règle

Les entrées d'un compte de démo peuvent se rouvrir, pour **un seul ordre** nommé par son numéro, quand le propriétaire
a signé un document pour cet ordre **et** que le programme a constaté lui-même, après cette signature, toutes les
conditions du § 3. La signature seule ne rouvre rien ; les constats seuls non plus.

**Ce n'est pas une preuve du courtier.** Le § 4 de l'ADR ne change pas. Le document dit ce que le propriétaire a vu ;
les constats disent que rien ne le contredit. Ni l'un ni les autres ne donnent une issue aux commandes.

### 2. Le document signé : `VanishedOrderRelease`, version 1

Les règles communes du § 1 de l'ADR s'appliquent sans changement : usage unique, 24 heures au plus, 5 minutes de
tolérance, `EXPIRED` inscrit pour toujours, démo seulement, ni login ni serveur.

| Champ | Contenu |
| --- | --- |
| `document_id` | identifiant consommé une seule fois |
| `issued_at`, `valid_until` | 24 heures au plus entre les deux |
| `scope` | `DEMO` |
| `account_ref`, `order_ticket` | un compte, un ordre |
| `reading_sha256` | empreinte de ce que le programme savait de cet ordre quand le document a été préparé |
| `seen` | ce que le propriétaire a vu : `CANCELLED` (l'ordre annulé) ou `NOTHING_MORE` (rien de plus que la partie déjà connue) |
| `note` | une phrase du propriétaire |

Une commande locale le prépare, à partir de la base ; le propriétaire le signe avec sa clé `owner-*`. S'il voit une
transaction ou une position de plus, ou s'il a un doute, il ne signe pas.

`reading_sha256` couvre le compte, l'ordre, les commandes que la levée nommerait, les transactions connues de cet
ordre et ses apparitions. Elle couvre aussi le numéro du compte et son serveur, sans les écrire. Si l'un d'eux a changé
depuis, le document ne vaut plus : il faut en préparer un autre.

### 3. Ce que le programme constate lui-même

**Deux lectures valables**, au sens de l'amendement 1, § 1, commencées après l'enregistrement du document, à 10
secondes au moins, distinctes, sous le même bail et la même session. Chacune relit les positions, les ordres en
attente, la marge, le solde et tout l'historique, ordres et transactions. Elles doivent dire la même chose. Au moindre
doute, tout recommence.

Ces lectures prennent la part ordinaire du quota, jamais la réserve des sorties, et passent après les sorties dues.
Après un refus, le programme attend une minute au moins avant de recommencer.

Deux constats d'abord : le compte lu est celui que la base connaît sous ce nom, et la dernière trace écrite de l'ordre
est une absence. Puis les six conditions ci-dessous. **S'il en manque une seule, aucune levée**, et le programme dit
laquelle, sans aucun montant.

| N° | Condition |
| --- | --- |
| 1 | L'ordre est le nôtre, le courtier l'a déjà montré en attente, et **cette apparition est écrite en base** ; une annulation est signée pour lui, et aucune n'attend encore de partir |
| 2 | **Le compte est vide** : aucune position, aucun ordre en attente, marge utilisée nulle |
| 3 | Les transactions de ce numéro sont exactement celles que la base connaît ; leur volume et le dernier volume restant lu redonnent le volume demandé. Si l'historique montre l'ordre, il y est annulé, échu ou refusé, jamais exécuté en entier |
| 4 | **Le solde s'explique** : solde de départ, plus toutes les opérations lues depuis, égale le solde lu. Une opération que le programme ne comprend pas suffit à refuser |
| 5 | **L'ordre ne peut plus être actif** : son échéance chez le courtier est passée de deux heures au moins : une heure de marge, et une pour un changement d'heure du serveur. Sans échéance : 24 heures au moins depuis la première absence écrite après sa dernière apparition, avec une fermeture puis une réouverture du marché de ce symbole entre-temps. Sans absence écrite : la condition manque. Horaires inconnus : la condition manque |
| 6 | **Rien d'autre ne retient les entrées**, à part les commandes que la levée nomme |

- **Solde de départ** : le dernier écrit en base et lu avant la dernière apparition écrite de l'ordre. Sans lui,
  aucune levée.
- **Le calcul du solde est celui de la preuve d'un trou** (`control/durable/gap_proof.py`). L'en-tête de ce module dit
  qu'une preuve ne lève jamais un blocage : cela reste vrai. Ici, il sert de condition à un geste signé, jamais de
  levée.
- **Le délai du point 5** est un choix prudent, sans mesure (`H-XM-VANISHED-ORDER-WAIT`, à mesurer en démo).
- Un refus du programme ne consomme pas le document : il reste utilisable jusqu'à sa fin. Une levée le consomme.

### 4. Ce que la levée fait

- **Elle rouvre les entrées de ce compte, et rien d'autre.** Elle nomme les commandes qu'elle couvre : chaque
  annulation signée pour cet ordre, et l'entrée qui l'a posé si elle est encore sans issue. Toutes s'écrivent
  ensemble, en ajout seul, ou aucune.
- **Ces commandes gardent leur état.** Aucune transition n'est écrite, aucune issue n'est inventée (invariant 1). Le
  programme continue de chercher leur issue, et une preuve du courtier l'emporte toujours.
- **Elle ne vaut jamais** pour une entrée dont l'ordre n'a jamais été vu, pour une fermeture, une réduction ou un
  stop. Une fermeture sans issue garde donc les entrées fermées.
- **Elle ne touche aucune sortie.** Aucune ne la lit ni ne l'attend (invariant 3).
- **Elle ne finit pas un arrêt demandé.** Un arrêt nomme toujours cet ordre parmi ce qui reste : son sort n'est pas
  prouvé.

### 5. Où elle est écrite

- **Les apparitions**, `tia.resting_order_sightings`, en ajout seul : l'ordre vu en attente, puis vu absent, puis
  revenu. Écrites par le connecteur. Leur écriture passe après les sorties dues du même passage. Une apparition non
  écrite ne retient ni l'annulation ni aucune sortie ; elle prive seulement du geste.
- **Les documents signés**, `tia.order_release_documents`, en ajout seul : l'enveloppe et l'heure de sa réception,
  puis sa fin s'il n'a pas servi. Écrits par le contrôle (`tia_control`). Pas dans le registre des documents : l'écran
  le lit, par deux flux fermés.
- **Les levées**, `tia.vanished_order_releases`, en ajout seul : le compte et l'ordre (clé, donc une seule levée), les
  commandes nommées, les transactions connues, les deux lectures, le document et l'empreinte de son enveloppe, la
  session, le bail, la provenance. Ni montant, ni numéro de compte, ni serveur.
- **Une seule voie d'écriture** pour les apparitions et une pour les levées, ouvertes au connecteur seul (`tia_exec`),
  sous son bail. La base revérifie ce qu'elle peut : commandes de ce compte et de cet ordre, états, apparition écrite,
  deux lectures distinctes à 10 secondes au moins, document reçu et jamais consommé.
- **`tia.move_command`** ne change que d'une condition : une commande `UNKNOWN` nommée par une levée de ce compte ne
  rend plus le journal incertain, **tant que cet ordre n'est pas revenu**. Ses autres refus, leur ordre et ses verrous
  restent identiques.
- La base ne peut pas vérifier qu'une lecture a eu lieu : elle croit le connecteur, comme pour l'amendement 1.

### 6. Si l'ordre reparaît

En ordre, en position ou en transaction de plus sous ce numéro :

- les entrées de ce compte se ferment aussitôt, avec une alerte critique, et le retour s'écrit en base ;
- **un retour écrit annule l'effet de la levée pour toujours.** Seule une preuve du courtier les rouvre alors, par la
  règle ordinaire ;
- aucune seconde levée n'est possible pour cet ordre.

**Après chaque redémarrage**, un compte qui a une levée garde ses entrées fermées jusqu'à deux lectures valables où
rien de plus ne porte ce numéro.

## Ce que ce texte change

| Texte | Avant | Après |
| --- | --- | --- |
| « Conséquences », décision 0048-FIN | une issue que le courtier ne fixe jamais bloque les entrées sans fin, et aucune règle ne les rouvre sans preuve du courtier | une exception : l'ordre en attente annulé puis disparu, aux conditions du § 3 |
| § 2, ligne « Annulation d'un ordre en attente » | l'ordre compte comme actif tant que le courtier ne montre pas sa fin | sauf s'il a une levée, et qu'il n'est pas revenu |
| § 2, ligne « Entrée (ordre au marché ou en attente) » | une entrée sans issue refuse toute nouvelle entrée | sauf l'entrée nommée par cette levée |
| § 5, invariant 2 | aucune exposition d'issue inconnue ne sort du calcul des risques, quel que soit le document | sauf l'ordre d'une levée : le compte vient d'être constaté vide, et son solde expliqué |
| Amendement 1, § 2 | une annulation ou une entrée sans issue bloque ; aucun document signé ne produit une levée | sauf ce document, pour ce seul ordre |
| ADR 0058, § 8 | le propriétaire n'a aucun geste pour rouvrir | un renvoi à cet amendement |

**Restent entiers** : les invariants 1, 3, 4 et 5 ; la règle des déplacements de stop ; tout ce qui concerne une
fermeture ou une réduction ; le constat d'issue et l'examen d'une contradiction.

## Conséquences

- Positif : un ordre perdu de vue ne condamne plus un compte de démo.
- Négatif : un document signé de plus, une migration, trois tables, et une condition de plus dans la fonction la plus
  sensible du journal.
- **Sans échéance chez le courtier, le geste est refusé aujourd'hui** : les horaires des symboles ne sont pas encore
  collectés (`sessions_source`), et le point 5 les exige. Il ne servira pour ces ordres qu'après cette collecte.
- **Deux ordres disparus en même temps n'ont pas ce geste** : chacun retient l'autre (condition 6), et les entrées
  restent fermées, sauf preuve du courtier. Les juger ensemble demanderait une autre règle.
- **Dès qu'un document attend d'être jugé, puis après une levée, sans fin aujourd'hui, le compte entier se relit chaque
  minute**, après les sorties dues. La boucle attend alors son quota deux secondes environ, cinq au plus, et le temps de
  réponse du terminal s'ajoute. Une fermeture qui devient due pendant ce temps part au passage suivant.
- **Ce qui reste possible.** L'ordre s'est exécuté, puis fermé sans gain ni perte. Ou deux mouvements inconnus
  s'annulent exactement. Ou l'ordre s'exécute après la levée, malgré le délai : les entrées se ferment à la lecture
  suivante, mais une entrée a pu partir entre-temps. Au moment de la levée, le compte est vide et aucune perte n'est
  en cours.
- **Un retour peut être oublié.** Si l'ordre revient en attente pendant que la base est coupée, puis disparaît avant
  un redémarrage, rien ne l'a écrit. Une transaction, elle, resterait dans l'historique. Base coupée, les entrées sont
  déjà fermées. Le cas est très rare.

## Tests exigés, rouges d'abord

| Cas | Attendu |
| --- | --- |
| Toutes les conditions, document valable | Levée écrite ; une entrée part ; les commandes gardent leur état |
| Chaque condition du § 3 manque, une à la fois | Aucune levée ; la raison est dite, sans montant |
| Une seule lecture ; deux à 9,9 s ; session ou bail changé ; deux lectures qui diffèrent | Aucune levée ; l'attente recommence |
| Lecture commencée avant l'enregistrement du document | Aucune levée |
| Document périmé, déjà servi, d'un autre compte, d'un autre ordre, ou dont l'empreinte ne correspond plus | Refus |
| Partie exécutée connue, puis ordre disparu | Levée |
| Une transaction de plus sous ce numéro ; ordre exécuté en entier dans l'historique | Aucune levée |
| Fermeture faite à la main, lue et expliquée | Levée |
| Solde qui ne s'explique pas ; opération non comprise ; solde de départ lu après la dernière apparition | Aucune levée |
| Échéance passée de moins de deux heures ; sans échéance, 23 h 59 ; sans fermeture du marché ; horaires inconnus | Aucune levée |
| Sans échéance, ordre vu il y a trois jours, absent depuis une heure | Aucune levée |
| Levée pour une commande et pas pour l'autre | Impossible |
| Fermeture sans issue de la même position ; arrêt d'urgence ; pause ; autre issue inconnue | Entrées toujours fermées |
| Deux ordres disparus, un document valable pour chacun | Aucune levée |
| L'ordre revient, avant puis après un redémarrage | Entrées fermées, alerte critique ; aucune seconde levée |
| Redémarrage sans retour | Entrées fermées jusqu'à deux lectures valables |
| Écriture directe dans une table ; fonction appelée par un autre rôle ; bail perdu | Refus |
| Une sortie due pendant chacun de ces cas | Elle part |
| Descente de la migration avec une ligne écrite | Refusée |

## Alternatives écartées

- **Garder le blocage sans fin** : il faudrait un autre compte de démo après un seul ordre perdu.
- **Signer avec des positions ouvertes** : une position venue de cet ordre pourrait se cacher parmi elles.
- **Rouvrir sans le propriétaire** : un historique qui ne montre rien ne prouve pas qu'il ne s'est rien passé.
- **Écrire `CANCELLED`** pour clore la commande : ce serait inventer une issue que le courtier n'a pas donnée.
- **Oublier un retour après deux lectures vides**, comme pour un stop : l'ordre a montré qu'il pouvait revenir.
