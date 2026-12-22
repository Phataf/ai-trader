# ADR 0054 — Service de contrôle simulé : compte, statut, mandat et clé réservés à la simulation

Statut : **Approuvée** le 2026-12-22, décisions du propriétaire du 2026-12-22. Numéro attribué par la coordination.

Les principes sont décidés par le propriétaire le 2026-12-22 (décisions 2 à 5, toutes « OUI »). Ce texte les met en
règles. Quatre précisions ne découlent pas mot pour mot de ces décisions ; elles sont listées à la fin, à part, avec les
réponses du propriétaire.

- **Amende** l'ADR 0032 (§ 1 et § 4) et **fait exception** à l'ADR 0043 v5.1 (§ 2, invariant 3, et § 3.1). L'ADR 0043
  est approuvée pour le développement hors ligne depuis le 2026-12-15 ; elle n'est ni sur `main`, ni codée.
- **Précise** les ADR 0005 et 0023 (clé des commandes), 0034 (cloisonnement) et 0036 (statuts).
- **Ne change pas** les ADR 0006, 0009 et 0026, ni aucune règle d'un compte `xm-demo-*`.

## Contexte

Le service de contrôle simulé doit tourner en continu sur un marché factice, pour montrer le circuit complet.
Aujourd'hui, il refuse toute entrée, pour quatre raisons :

1. un mandat de démo et la configuration des comptes n'admettent que des noms `xm-demo-*` ;
2. aucune stratégie n'est admise, et les seules expériences existantes sont simulées, non admissibles et perdantes ;
3. aucun mandat ne cite un compte simulé ;
4. la clé des commandes vit dans le coffre-fort, que DEV-SIM n'a pas.

Donner au compte simulé un nom de compte XM, écrire une fausse admission ou copier une clé de test aurait suffi. Chacune
de ces voies aurait fait passer un résultat simulé pour une mesure XM (règle absolue 8).

## Condition commune : les quatre ensemble

Les décisions A à D ne valent que si ces quatre faits sont vrais **en même temps** :

| N° | Fait | D'où il vient |
| --- | --- | --- |
| 1 | La base est de type `SIMULATION` | inscrit à sa création et immuable (migration 0003) |
| 2 | Le courtier est exactement le `FakeBroker` construit par le service, de provenance `SIMULATED` | type de l'objet, puis provenance du port, jamais réglable (ADR 0034, § 2) |
| 3 | Le compte est un compte de session `sim-sNN` | décision A |
| 4 | La cible est DEV-SIM : hôte, port, base, rôle et révision du schéma | garde `open_simulation_engine`, déjà sur `main` |

- Un seul contrôle, au démarrage du service et avant toute lecture d'intention, vérifie les quatre. Un seul écart, ou
  une lecture impossible, refuse le démarrage. Le refus nomme ce qui diffère, jamais la valeur lue.
- Ce contrôle rend une **portée de simulation**. Le statut (B) et la clé (D) ne se construisent qu'avec elle.
- Un autre courtier qui se dit `SIMULATED` est refusé : sa déclaration ne suffit pas.
- Le nom seul n'ouvre rien. Aucun réglage, aucune variable d'environnement et aucune signature ne remplace un de ces
  faits.
- Les tests sur PostgreSQL visent une base jetable, donnée par le test ; le point d'entrée du service n'offre ni ce
  choix, ni le remplacement des fonctions qui se connectent et lisent la base.

**Le gardien.** Sous la portée de simulation, et là seulement, la partie « gardien » du contrôle d'entrée n'est pas
demandée : le faux courtier n'a pas de terminal, et ses positions disparaissent avec le programme. Le service l'écrit au
démarrage, dans l'événement de début de session et dans le runbook. Tout le reste du contrôle d'entrée demeure : issues
inconnues, passerelle ouverte, carnet des sorties ouvert, arrêt d'urgence. Hors de cette portée, rien ne change : sans
gardien vivant et conforme, aucune entrée. Une session simulée ne prouve rien sur le gardien.

## Décision A — Compte simulé (amendement à l'ADR 0032, exception à l'ADR 0043)

1. **Nom.** `sim-s01` à `sim-s99`, un par session. `sim-s00` est refusé. Le compte `sim-fake` reste le compte de
   génération des données de marché : il ne porte jamais une session.
2. **Numéro et serveur fictifs.** Le serveur est une constante du code, dont le nom dit « simulation ». Le numéro est
   le rang lu dans le nom (`sim-s01` donne 1). Aucun des deux ne se règle. Un numéro déjà présent dans la base sous un
   autre nom refuse le démarrage.
3. **ADR 0032, § 1 et § 4 : texte ajouté.** « Sur une base `SIMULATION`, et là seulement, un mandat de démo cite un seul
   compte de session `sim-sNN`, et aucun autre. Sur une base `OPERATIONAL`, un mandat de démo ne vise que des comptes
   `xm-demo-*` : rien ne change. Un mandat qui mélange les deux est refusé partout. »
   - Le type vient de la base, jamais de l'appelant. Sans type connu, la règle `OPERATIONAL` s'applique.
   - Une commande qui ne lit aucune base (signature, vérification) exige l'option explicite `--simulation`.
4. **Configuration.** Le type des comptes de démo XM ne change pas. Un second type, sans terminal ni entrée du coffre,
   décrit le compte simulé. Le connecteur XM exige le premier et refuse explicitement le second.
5. **Exception à l'ADR 0043.** Cette ADR garde les pertes d'un compte pour toujours : un nouveau mandat n'en efface
   aucune. En simulation, **chaque session est un compte neuf, donc ses compteurs de perte partent de zéro**.
   - La raison : `FakeBroker` perd ses positions avec le processus. Reconstruire ses positions depuis notre base serait
     circulaire, car la réconciliation lui donnerait toujours raison.
   - L'exception vaut pour les comptes `sim-sNN` seulement. Elle ne crée aucun droit pour un compte XM.
6. **Rien n'est effacé.** Le registre, les commandes, les pertes et les résultats de chaque session restent en base,
   sous leur compte. Tout rapport nomme toutes les sessions, y compris les perdantes et celles dont la fin n'est pas
   constatée. Aucun rapport ne présente une seule session sans les autres.
7. **Affichage et sorties.** Les comptes `sim-*` sont dans une liste à part, marquée « SIMULÉ », jamais parmi les unités
   XM. Tout rapport, export, notification ou fichier porte `SIMULATED` et le nom de la session. Un marché factice nourri
   de prix historiques reste `SIMULATED`.

## Décision B — Statut de simulation, sans admission

1. **Ce que c'est.** Une déclaration de la configuration du service simulé, qui nomme une stratégie exacte :
   identifiant, version, empreinte du code, empreinte des paramètres et horizon. Une intention qui diffère sur un seul
   de ces points est refusée.
2. **Ce que ce n'est pas.** Ce n'est ni `DEMO_ADMITTED`, ni une autre valeur de `ValidationStatus`, ni une ligne du
   journal des statuts. C'est un type à part, que rien ne convertit en statut du laboratoire. Aucun contrat figé ne
   change.
3. **Effet.** Sous la portée de simulation, la règle `risk.strategy.status` accepte ce statut pour une intention
   `SIMULATED` d'un compte `sim-sNN`. L'horizon enregistré vient de la même déclaration. Toutes les autres règles du
   Risk Engine et du Compliance Engine s'appliquent sans changement.
4. **Trace.** Chaque décision de risque prise sous ce statut écrit, dans le détail de la règle : « statut de simulation,
   aucune admission ». Le texte est donc conservé avec chaque commande, dans la base.
5. **Jamais offensif.** Un mandat dont le risque par trade dépasse le mandat de mesure est refusé sous ce statut. La
   porte de l'ADR 0009, ses certificats et ses règles statistiques ne lisent jamais ce statut et ne changent pas.
6. **Sur XM, rien.** Une stratégie n'est admise sur un compte XM que par une décision signée (ADR 0036). Des résultats
   obtenus sous ce statut ne peuvent être ni cités par une telle décision, ni comptés comme preuve : ils sont
   `SIMULATED`.

## Décision C — Un mandat signé par session

1. **Signature.** Le propriétaire signe chaque mandat avec sa clé `owner-*`, sur son poste, comme aujourd'hui. Aucune
   session de travail, aucun script et aucun service ne signe à sa place. DEV-SIM ne reçoit que la clé **publique**.
2. **Ce que la signature couvre.** Le mandat cite un seul compte, `sim-sNN`. Ce nom est dans le contenu signé ; il
   désigne la session et dit sa nature simulée.
3. **Enregistrement.** Une commande nouvelle lit le type de la base, refuse toute base qui n'est pas DEV-SIM, puis
   appelle l'enregistrement existant : signature, forme, mode, échéance et version sont vérifiés comme pour XM.
4. **Plusieurs d'avance.** Plusieurs mandats peuvent être signés et enregistrés à l'avance, un par session. Chacun
   autorise un budget de perte simulé de plus : cinq mandats, jusqu'à cinq budgets.
5. **Fins qui demandent une nouvelle décision.** Un mandat signé d'avance ne suffit plus, et toute nouvelle session est
   refusée, si une session précédente de la base a fini ainsi :

   | Fin | Comment elle se constate |
   | --- | --- |
   | **Sur limite** : une règle du registre refuse toute nouvelle entrée | à la fin de la session, **après** les fermetures de l'arrêt |
   | **Arrêt d'urgence**, même levé depuis, quel que soit le compte `sim-*` qu'il a visé | fichier de l'arrêt d'urgence de la simulation |
   | **Non constatée** : le processus est mort sans écrire sa fin, ou sa fin ne correspond pas au registre | journal d'audit chaîné et registre |

   - Les règles du registre sont toutes concernées : budget total, budget du cycle, plancher de capital, risque
     ouvert, pause après pertes, nombre de trades du jour. Une pause encore en cours à la fin compte donc aussi :
     sinon, un compte neuf l'effacerait.
   - Le fichier de l'arrêt d'urgence de la simulation est distinct de celui du poste. Absent ou illisible, il refuse le
     démarrage. Sa première création est un geste explicite du propriétaire.
   - **Limites touchées, limites encore actives.** Une limite atteinte se constate à la fin de la session : une pause
     terminée avant la fin, ou un nombre de trades d'un jour passé, ne demande pas de nouvelle décision. L'événement
     « session finie » et le compte rendu affiché portent pourtant deux listes distinctes : toutes les limites du
     registre touchées pendant la session, même levées depuis, et celles encore actives à la fin. Seule la seconde
     décide de la nature de la fin. Les règles sont celles de la liste ci-dessus ; un ordre refusé ou réduit pour une
     autre raison n'y figure pas. Quand la première liste ne peut pas être établie en entier, elle est dite
     « inconnues », jamais « aucune » ni partielle. C'est toujours le cas d'une session coupée.
6. **La nouvelle décision** est un mandat signé **et** enregistré après cette fin, comparé à la plus récente de toutes
   les fins de la liste. Un arrêt d'urgence non levé refuse toujours : il faut d'abord le document de réarmement, qui
   existe déjà. Une fois levé, le mandat doit encore être postérieur à l'arrêt. Un état illisible refuse.
   - La fin et l'enregistrement se datent à l'horloge du service, jamais à celle de la base. La signature se date à
     l'horloge du poste qui signe. Une heure qui recule refuse.
   - L'ordre est donc : **constater la fin, signer, enregistrer, démarrer.** Une commande constate une fin sans rien
     démarrer. Un mandat signé avant le constat est refusé.
7. **Une seule session à la fois.** Un verrou unique, valable pour toute la base, se prend avant toute lecture et se
   garde jusqu'à la fin. Deux démarrages au même instant, même sur deux comptes, n'en laissent passer qu'un.
   - Verrou tenu : une session est en cours, le second démarrage est refusé et n'écrit rien. Un poste en veille ne fait
     donc pas passer une session vivante pour morte.
   - Verrou libre, mais une session commencée n'a pas de fin : le démarrage prend le verrou, puis le bail, ce qui coupe
     l'ancien processus. Il écrit alors « fin non constatée », à l'heure où il la constate, et se refuse.
   - Un service qui perd le verrou s'arrête : aucune entrée, aucune sortie, aucun battement.
8. **Où les sessions s'écrivent.** Quatre événements du journal d'audit chaîné, sans migration : session commencée,
   arrêt demandé, session finie, fin non constatée. « Session finie » s'écrit après le dernier état du registre. Elle
   porte la nature de la fin, le rang de cet état, le nombre de positions ouvertes et le nombre de commandes sans
   issue. Un désaccord avec la base, lu au démarrage suivant, vaut fin non constatée.
9. **Un compte dont une session a commencé ne redémarre jamais**, même sans commande signée. Une commande signée suffit
   aussi à l'interdire. La session suivante prend un compte neuf.
10. **Arrêt demandé : la fin ordinaire.** Une personne demande l'arrêt du service, par une commande distincte de l'arrêt
    d'urgence et avec une confirmation. Aucune échéance ne le demande à sa place, ni le service, ni une tâche du système
    (règle absolue 12). L'ordre est toujours le même :
    - dès la demande, aucune nouvelle entrée. Une entrée déjà signée et pas encore envoyée ne part pas : la passerelle
      l'annule au journal. Un ordre d'ouverture en attente chez le courtier est annulé par une commande signée ;
    - chaque position du programme est inscrite au carnet des sorties. Sa fermeture suit le chemin de toutes les
      autres : contrôle, commande signée, journal, passerelle ;
    - la boucle continue de tourner et attend, au plus la durée réglée, que toute position soit fermée et que toute
      commande ait une issue ;
    - si c'est fait, le service écrit « session finie » : ordinaire, ou sur limite. Sinon, à la fin du délai, il
      s'arrête et écrit lui-même « fin non constatée ».
    La confirmation demandée est le nom de la session, à taper après l'annonce de ce qui va se passer. Une autre
    réponse, ou aucune, n'écrit rien. L'arrêt d'urgence ne demande aucune confirmation. Une demande d'arrêt déjà
    présente au démarrage le refuse, avant que le compte ou le mandat soit consommé.
11. **Le motif de ces fermetures.** Elles portent le code existant `HOLDING_RULE`. C'est un usage étendu : ce code dit
    « durée maximale, week-end, horaires », et le contrat figé ne change pas. L'événement « arrêt demandé » liste donc
    les positions concernées. Tout résultat compte ces trades à part : la stratégie ne les a pas fermés.
12. **La durée de l'attente** est un réglage de la boucle simulée, sans valeur par défaut, entre 30 et 3600 secondes. Le
    propriétaire la fixe ; 300 secondes sont proposées, à mesurer pendant l'essai de démarrage. Un réglage hors de ces
    bornes refuse le démarrage.
13. **Ce que l'arrêt demandé ne fait jamais** : élargir ou déplacer un stop, fermer hors du contrôle, renvoyer une
    fermeture dont l'issue est inconnue, ni fermer à un prix inventé. Sans prix à jour, donc marché fermé ou prix figé,
    rien ne se ferme et la fin est non constatée. **L'arrêt se demande donc pendant que le marché est ouvert**, avant la
    fermeture du vendredi.
14. **Fermer la console, fermer la session Windows, mettre en veille ou redémarrer le poste n'est pas un arrêt
    demandé.** Si le processus en meurt, c'est une coupure, donc une fin non constatée.

## Décision D — Clé éphémère des commandes

1. **Tirage.** Au démarrage, le service tire 32 octets au hasard avec le générateur cryptographique du système. La clé
   signe et vérifie dans le même processus.
2. **Elle n'est écrite nulle part** par le programme : ni fichier, ni base, ni journal, ni trace d'erreur, ni variable
   d'environnement. Aucune empreinte de la clé n'est écrite non plus.
3. **Son identifiant** (`key_id`) porte le nom de la session et un tirage distinct de la clé. Il est unique à chaque
   démarrage et ne dit rien de la clé.
4. **Preuves conservées**, toutes en ajout seul :

   | Preuve | Où | Existe déjà |
   | --- | --- | --- |
   | Contenu exact de chaque commande et son empreinte SHA-256 | `tia.order_commands`, `tia.management_commands` | oui |
   | Identifiant de la clé qui l'a signée | mêmes tables | oui |
   | Constat « signature vérifiée », avec cet identifiant, écrit avec le passage à l'envoi | journal des commandes | **à ajouter** au motif du passage |
   | Tirage d'une clé : son identifiant, le compte, l'heure | journal d'audit chaîné | **à ajouter** |

5. **Aucun renvoi d'une ancienne commande après un redémarrage.** Quatre barrières :
   - le compte a déjà une session commencée ou une commande signée, donc le démarrage est refusé (décision C, point 9) ;
   - la clé a disparu : une ancienne commande ne se vérifie plus, donc elle est rejetée avant tout envoi ;
   - une commande expire au plus cinq minutes après sa création ;
   - une commande déjà partie, ou d'issue inconnue, ne se renvoie jamais (ADR 0005), quelle que soit la clé.

   La première et la dernière lisent la base : une sauvegarde ancienne, restaurée, les ferait tomber ensemble. La clé
   disparue tient toujours.
6. **Ailleurs, rien ne change.** Hors de la portée de simulation, la clé vient du coffre-fort. Le trousseau éphémère
   ne se construit pas sans cette portée.

## Ce qui doit rester refusé

Un test par ligne, écrit et constaté en échec avant le code. La décision concernée est entre parenthèses.

| N° | Essai | Refusé par |
| --- | --- | --- |
| 1 | un seul des quatre faits communs est faux, ou illisible ; un essai par fait | contrôle de la portée |
| 2 | compte `sim-*` donné au connecteur XM (A) | type de configuration, puis connecteur |
| 3 | `xm-demo-*` ou `xm-real-*` donné au service simulé (A) | type de configuration, puis portée |
| 4 | mandat `sim-sNN` bien signé, sur une base `OPERATIONAL` ; rien n'est écrit (A) | registre |
| 5 | mandat `xm-demo-*` sur une base `SIMULATION` (A) | registre |
| 6 | mandat qui mélange les deux préfixes, sur chaque type de base (A) | registre |
| 7 | mandat qui cite deux comptes `sim-sNN` (A, C) | registre |
| 8 | type de base oublié par l'appelant (A) | valeur par défaut `OPERATIONAL` |
| 9 | `sim-s00`, `sim-fake` ou `sim-s1` comme compte de session (A) | type de configuration |
| 10 | numéro déjà présent sous un autre nom (A) | démarrage |
| 11 | statut de simulation hors de la portée, ou pour une intention `XM_DEMO` (B) | règle de statut |
| 12 | autre version, autre code, autres paramètres ou autre horizon que ceux déclarés (B) | règle de statut, règle d'horizon |
| 13 | mandat offensif sous le statut de simulation (B) | règle de statut |
| 14 | statut de simulation présenté à la porte de l'ADR 0009, ou écrit au journal des statuts (B) | types distincts |
| 15 | mandat signé par une autre clé que `owner-*`, ou expiré (C) | registre, inchangé |
| 16 | session après chaque fin de la liste, avec un mandat signé d'avance ; un essai par règle du registre (C) | démarrage |
| 17 | mandat signé après la fin mais enregistré avant, signé avant le constat, ou daté du futur (C) | démarrage |
| 18 | second démarrage pendant une session vivante, même en veille ; rien n'est écrit (C) | verrou de la base |
| 19 | deux processus, deux comptes, départ simultané : un seul passe (C) | verrou de la base |
| 20 | verrou perdu en cours de session (C) | service, qui s'arrête |
| 21 | arrêt d'urgence sur `sim-s01`, levé ou non, puis démarrage sur `sim-s02` ; fichier absent, illisible, ou celui du poste (C) | démarrage |
| 22 | « session finie » qui ne correspond pas au registre, aux positions ou aux commandes (C) | démarrage |
| 23 | compte dont une session a commencé, ou qui a une commande signée (C, D) | démarrage |
| 24 | horloge du service qui recule (C) | démarrage |
| 25 | commande d'une session précédente, encore dans ses cinq minutes, avec la clé d'une autre session (D) | vérification de la signature |
| 26 | trousseau éphémère demandé hors de la portée (D) | construction |
| 27 | la clé dans un journal, un message d'erreur ou une représentation du trousseau (D) | test de fuite |
| 28 | autre courtier qui se dit `SIMULATED` | contrôle de la portée |
| 29 | mandat réel, quel que soit le compte | verrou du réel, inchangé |
| 30 | nouvelle entrée après une demande d'arrêt, ou entrée signée avant et pas encore envoyée (C) | boucle, passerelle |
| 31 | « session finie » avec une position ouverte ou une issue inconnue (C) | fin de session |
| 32 | arrêt demandé, marché fermé ou prix figé : aucune fermeture, puis « fin non constatée » (C) | boucle, fin de session |
| 33 | stop élargi, ou fermeture hors du contrôle, pendant l'attente (C) | contrôle, inchangé |
| 34 | ouverture dont l'audit a échoué : jamais remise à la passerelle | émission des commandes |

Trois essais doivent au contraire **passer** : une nouvelle session après une fin ordinaire, avec un mandat signé
d'avance ; un arrêt demandé avec une position ouverte et un marché ouvert, qui finit en « session finie » ; et le même
mandat `xm-demo-*` qu'aujourd'hui sur une base `OPERATIONAL`.

## Mise en œuvre

- Aucun contrat figé et aucune migration ne changent. L'affichage (A, point 7) change des schémas de l'API ; il vient
  dans la PR de l'interface.
- `mt5/` change (type de compte accepté par la vérification, motif du passage à l'envoi) : contrôles renforcés et suite
  complète.
- Les tests rouges et le code avancent en parallèle de la validation ; la fusion attend la validation de ce texte.
- Le point d'entrée vient en dernier. Son test de démarrage tourne sous les vrais rôles PostgreSQL.

## Conséquences

- Le service simulé peut accepter des entrées, toujours jugées par tout le contrôle, sous un mandat signé.
- Un résultat simulé ne prouve ni une rentabilité, ni l'admission d'une stratégie.
- Le propriétaire signe une fois par session, et de nouveau après chaque coupure brutale ou chaque limite atteinte.
- Une session se lit seule : son compte, son mandat, ses pertes et sa fin portent le même nom.

## Limites

- **Rien dans un mandat signé ne désigne une base.** Si DEV-SIM est recréée à vide, le même mandat s'y enregistre de
  nouveau, avec un budget neuf. Aucun effet sur XM. Avant une recréation, l'ancienne base est à conserver ou à
  exporter, sinon l'historique des pertes disparaît. **La restauration d'une sauvegarde ancienne** a le même effet :
  elle efface la fin d'une session et ses commandes. Une échéance courte du mandat, de quelques jours, borne ce
  risque ; c'est une recommandation, pas une règle.
- **Une session coupée brutalement peut perdre sa dernière perte.** C'est pourquoi elle demande une décision.
- **Après la fin du processus, plus personne ne peut recalculer une signature.** Il reste le constat écrit à l'envoi et
  l'empreinte du contenu, qui se recalcule. Un administrateur de DEV-SIM pourrait altérer les deux.
- Le système d'exploitation peut écrire une page de mémoire sur le disque. Le programme ne l'empêche pas ; la clé ne
  sert qu'à la simulation et meurt avec le processus.
- La date de signature est déclarée par le signataire. Elle protège d'une erreur, pas d'une fraude ; le propriétaire est
  seul à signer.
- **Les règles qui suivent le prix se jugent une fois par passage**, toutes les deux secondes : plancher de capital,
  budget de perte, risque ouvert. Un prix venu et reparti entre deux passages n'est vu ni par le registre, ni par aucun
  refus, ni par la liste des limites touchées. Aucun refus d'entrée ne manque à cette liste : une entrée n'est jugée que
  sur un état du registre déjà écrit.
- **L'arrêt d'urgence de la simulation est distinct de celui du poste.** Lancer l'un n'agit pas sur l'autre.
- **L'arrêt n'annule pas encore un ordre d'ouverture en attente** (décision C, point 10). Le service refuse donc toute
  intention qui n'est pas au marché. S'il restait malgré tout un tel ordre, la fin serait non constatée.

## Alternatives écartées

- **Un nom `xm-demo-…` pour le compte simulé** : l'interface le montrerait parmi les comptes XM et le connecteur XM
  accepterait sa configuration.
- **Un seul compte simulé pour toutes les sessions** : `FakeBroker` oublierait des positions que la base connaît encore.
- **Une admission « technique » au journal des statuts** : une admission cite des expériences qui la soutiennent ;
  aucune n'existe.
- **Un mandat propre à DEV-SIM, sans signature** : il affaiblirait la règle « tout mandat est signé par le
  propriétaire ».
- **Un coffre-fort ou une clé stockée sur DEV-SIM** : contraire à la décision sur DEV-SIM, qui n'a aucun secret.

## Précisions soumises avec ce texte

Elles vont au-delà de la lettre des décisions 2 à 5. Chacune est plus stricte que le principe, et peut être refusée
seule.

- **P1. Un arrêt demandé ferme les positions, puis la fin est ordinaire** (décision C, points 10 à 13). S'il reste une
  position ou une commande sans issue au bout du délai, la fin est non constatée : sinon, la perte latente disparaîtrait
  avec `FakeBroker`. Deux choix reviennent au propriétaire : fermer à l'arrêt, et la durée de l'attente.
- **P2. Un mandat simulé fixe un budget total de perte.** Sans ce montant, « budget épuisé » n'arriverait jamais. Le
  montant est au choix du propriétaire.
- **P3. Le mandat porte le nom de sa session** : `mandate_id` égal au nom du compte. Un seul nom partout, donc aucune
  confusion avec un mandat XM.
- **P4. Une seule session à la fois** sur la base. Deux sessions simultanées auraient deux budgets indépendants.

### Réponses du propriétaire, 2026-12-22

| Précision | Réponse |
| --- | --- |
| P1, fermer à l'arrêt | oui |
| P1, durée de l'attente | 300 secondes |
| P2, budget total de perte, montant choisi à la signature | oui |
| P3, le mandat porte le nom de sa session | oui |
| P4, une seule session à la fois | oui |
| Limite atteinte, constatée à la fin de la session | oui, avec la liste de toutes les limites touchées |
| Gardien non demandé, sous la seule portée de simulation, et le service le dit | oui |

Ces réponses valent pour la simulation seulement et n'autorisent le lancement d'aucune session.
