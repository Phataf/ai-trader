# ADR 0058 — Service de trading XM : son architecture, et son développement sans envoi possible vers XM

**Ce que cette règle change pour le propriétaire.** Le programme qui tradera un jour sur les comptes de démo XM peut
commencer à s'écrire. Tant qu'il se développe, il ne parle qu'à un faux courtier et ne peut pas atteindre XM : il
refuse de démarrer avec autre chose. Le brancher sur XM, même pour lire, demandera un autre texte et un autre accord.

Statut : **Acceptée** par le propriétaire le 2026-12-24. Question 1 : oui, en démo seulement. Questions 2 à 8 : oui aux
réponses recommandées. **La clé de démo ne sert jamais à un compte réel. Le retour à deux services est obligatoire avant
tout compte réel.** Sept précisions, acceptées le même jour, sont inscrites aux § 7, 8 et 10 et à la question 7 : remise
à zéro de la durée d'une coupure, coupure juste après le lancement, sortie bloquée par une panne du programme,
position sans stop dont l'entrée reste sans réponse, sortie sans prix du symbole, délai après une fermeture en échec
certain, entrées fermées après 10 minutes sans aucun canal d'alerte. Cette dernière règle est remplacée, sur décision du
propriétaire du 2026-12-25, par une règle plus stricte : 10 minutes sans Telegram suffisent.

- **Met en œuvre** pour un compte XM les ADR 0005 (chaîne d'ordre), 0044 (racine de composition), 0046 avec son
  amendement 2 (délais quand l'heure est en doute), 0048 (issues inconnues), 0055 (mémoire de l'heure, comptes
  reconnus), 0052 (fermetures sous l'arrêt d'urgence) et 0056 (un seul compte ouvre à la fois).
- **Demande un écart** à l'ADR 0023 : en démo, un même programme signerait et enverrait. C'est une protection en
  moins. Le propriétaire y répond à part (question 1).
- **Fait une exception** à l'ADR 0054, dans les essais seulement : le même compte simulé peut redémarrer (§ 3).
- **Précise** la référence, § 9, point 7 : « toute position sans stop est fermée » ne vise que les positions du
  programme. Celles que le propriétaire ouvre lui-même donnent une alerte (question 8).
- **Ne change pas** les ADR 0006, 0009 et 0026 (réel verrouillé), ni aucun contrat figé.
- **Précisions acceptées depuis** : § 5 (point 9), 7, 8 et 11.

## Contexte

- Aucun programme n'assemble aujourd'hui un service XM. `traderia-runtime` ne connaît que le faux courtier, pour des
  sessions simulées qui ne redémarrent jamais.
- Un service XM doit tenir ce que la simulation n'a pas à tenir : une position reste ouverte chez le courtier quand le
  programme s'arrête, l'heure du serveur n'est pas l'heure UTC, et un gardien tourne dans le terminal.
- Le propriétaire demande de développer ce service sans attendre la plateforme continue, sur une branche isolée, avec
  un faux courtier et sans possibilité d'envoi vers XM. Les conditions pour développer et celles pour activer sont
  donc séparées (§ 11).
- **Un envoi vers XM existe déjà dans le code** : `mt5/adapter.py` appelle `order_send` et `order_check`, un appel de
  chaque, et nulle part ailleurs. Ne rien écrire de neuf ne suffit donc pas : il faut que le service ne puisse pas
  atteindre ce fichier.

## Décision

### 1. Ce que ce texte ouvre, et ce qu'il n'ouvre pas

| Étape | Courtier | Base | Accord |
| --- | --- | --- | --- |
| **Développement** | le faux courtier, seul | jetable, de type simulation | **ce texte** |
| Lecture seule sur XM | terminal XM, sans aucun port d'ordre, clé des commandes jamais lue | exploitation | un amendement, puis la confirmation du jour |
| Ordres en démo XM | terminal XM | exploitation | un autre amendement, tout le § 11, un mandat signé et un accord pour l'ordre |

- Aucune option, aucun réglage et aucune signature ne fait passer d'une étape à l'autre. Chacune a son assemblage.
- Les amendements diront qui ouvre la connexion XM, la base d'exploitation et la clé, sans que la racine lise le
  coffre. L'ADR 0044, amendement 1, laisse ce point ouvert ; ce texte ne le règle pas.

### 2. Un programme par compte

- **Un seul programme par compte de démo**, lancé à la main par le propriétaire. Il tient le terminal, le contrôle et
  la base, sous deux rôles distincts (`tia_control`, `tia_exec`). Il ne lance jamais MetaTrader 5 et ne redémarre pas
  seul.
- **Signer et envoyer dans le même programme, en démo seulement : un écart à l'ADR 0023, soumis à part (question 1).**
  Cette ADR garde la clé dans deux services, un qui signe et un qui vérifie, chacun sous son propre compte Windows.
  - Ce qu'on perd : la signature ne protège plus contre ce programme lui-même. Une erreur ou une intrusion dans ce
    programme pourrait signer, puis envoyer.
  - Ce qui reste : la signature protège encore contre une commande changée en base ; les deux moteurs de contrôle
    jugent avant toute signature ; chaque position garde son stop, et le gardien reste séparé.
  - Si le propriétaire choisit deux services, ce texte est récrit aux § 2, 4 et 7 avant tout code de ces pièces.
  - Conditions : aucun modèle d'IA, aucune stratégie, aucun contenu externe dans ce programme ; deux connexions, et
    aucune fonction ne reçoit les deux. **Un compte réel est refusé tant que les deux vivent ensemble** ; un essai le
    prouve.
- Rien ne se décide dans la racine : elle assemble. Un seuil ou un refus vit dans `control` ou `control_service`.

### 3. Sans envoi possible vers XM : cinq barrières

| N° | Barrière | Preuve |
| --- | --- | --- |
| 1 | **Le port des ordres n'accepte que le `FakeBroker`**, par son type exact : ni classe dérivée, ni objet qui se dit simulé | essai écrit d'abord : toute autre passerelle, refus de démarrer |
| 2 | **Tout est faux ensemble** : lectures et envois viennent du même objet. Jamais des positions lues chez XM avec un envoi factice | essai : deux objets différents, refus |
| 3 | **La base est celle d'un essai** : type simulation, compte `sim-sNN`, et nom, **lu dans la base elle-même**, qui commence par `traderia_test_`. Tout autre nom refuse : la base du propriétaire, DEV-SIM, et leurs copies | un essai par refus, et un par lecture impossible |
| 4 | **Aucun paquet hors du connecteur n'atteint l'envoi réel**, même par un import indirect | contrat `import-linter`, ci-dessous |
| 5 | **Aucune commande installée** : le service ne démarre que dans les essais | l'essai existant qui n'admet qu'un point d'entrée reste inchangé |

Les barrières 1 à 3 se vérifient en une fois, avant toute lecture. Un écart ou une lecture impossible refuse. Le refus
nomme ce qui diffère, jamais la valeur. Une enveloppe de lecture autour du faux courtier est permise. Elle est d'un
type exact, nommé dans le code, et c'est le faux courtier qu'elle contient qui est comparé : un objet quelconque
pourrait dire en contenir un et lire ailleurs.

**Le contrat `import-linter` proposé**, le vingt et unième :

```toml
[[tool.importlinter.contracts]]
name = "Aucun paquet hors du connecteur n'atteint l'envoi réel d'ordres (ADR 0058)"
type = "forbidden"
source_modules = [
    "traderia.core", "traderia.config", "traderia.vault", "traderia.storage", "traderia.observability",
    "traderia.control", "traderia.control_service", "traderia.strategies", "traderia.cycles", "traderia.notify",
    "traderia.api", "traderia.cli", "traderia.models_gateway", "traderia.sources", "traderia.agent", "traderia.lab",
    "traderia.collect", "traderia.runtime", "traderia.strategy_runtime",
]
forbidden_modules = ["traderia.mt5.adapter", "traderia.mt5.official"]
```

- `import-linter` suit les imports indirects. Un module du connecteur qui importerait l'adaptateur, puis serait
  employé par le service, ferait donc échouer la CI.
- **Il devrait passer dès aujourd'hui** : à la lecture du code de `main`, aucun de ces paquets n'atteint ces deux
  fichiers. `lint-imports` doit encore le prouver.
- **Conséquence** : la lecture attestée des positions, la preuve d'un déplacement de stop qui l'emploie, l'arrivée des
  prix (`mt5/feed.py`) et la surveillance de la connexion demandent aujourd'hui la classe `Mt5Broker`, donc
  l'adaptateur. Pour servir ici, chacune recevra, dans son propre fichier, une interface étroite qui ne contient que
  ses lectures. Leur comportement ne change pas.
- **Un essai existant change d'une valeur** : celui qui compte vingt contrats en comptera vingt et un. Son diff est
  soumis au propriétaire.
- Un essai de plus lit l'arbre du code, pas son texte : sur le module du terminal, `order_send` et `order_check` ne
  sont appelés qu'une fois chacun, dans `mt5/adapter.py`.

**L'exception à l'ADR 0054.** Un compte de session simulée ne redémarre jamais (décision C, point 9), car le faux
courtier perd ses positions avec le programme. Ici, l'essai garde le faux courtier et relance un service neuf : c'est
le seul moyen d'éprouver une reprise. L'exception vaut pour ces essais, sur une base jetable. Le service simulé garde
sa règle.

### 4. Les pièces

| Pièce | Fichiers neufs | Réemploie |
| --- | --- | --- |
| Boucle et états | `control_service/xm_loop.py` | contrôle, carnet des sorties |
| Étapes d'un passage | `runtime/xm_steps.py` | passerelle, répartiteur, réconciliation |
| Transactions | `runtime/xm_deals.py` | `tia.deals` |
| Copie en base de l'arrêt d'urgence | appel dans `runtime/xm_steps.py` | `control/kill_switch_copy_pg.py`, que rien n'appelle aujourd'hui |
| Démarrage et assemblage | `runtime/xm_service.py` | rôles, bail, faits du courtier |
| Lecture du compte | `mt5/account_reads.py` | `runtime/broker.py`, `runtime/held_positions.py` |
| Sonde de l'heure | `mt5/clock_probe.py` | normaliseur et mémoire de l'heure (ADR 0055) |

La boucle simulée ne change pas. Aucune table et aucun contrat figé ne naissent de ce texte. Une seule migration est
prévue pour ce service, le battement par compte : aujourd'hui, deux services écriraient la même ligne. Elle a son
propre accord.

### 5. Lire le compte et ses positions

1. **Lecture seule par construction.** Le lecteur ne reçoit que des fonctions de lecture. Ni connexion, ni
   vérification d'ordre, ni envoi n'est à sa portée ; un essai le prouve.
2. **Le bon compte, à chaque passage.** Le compte relu doit être celui déclaré, dans la même connexion. Un autre
   compte arrête tout, sorties comprises : elles pourraient toucher le mauvais compte.
3. **Compte reconnu par la base** (ADR 0055). Un compte XM jamais rattaché est refusé, et le service ne rattache
   jamais. Seul un compte simulé se rattache tout seul.
4. **Ce qui n'est pas lu reste inconnu.** Jamais zéro, jamais la valeur du passage précédent présentée comme neuve.
   Une information inconnue ferme les entrées.
5. **Une liste de positions n'est valable que complète** : aucun ticket en double, liaison vérifiée avant et après,
   même connexion, même bail. Une liste vide va avec une marge utilisée nulle.
6. **Une absence se prouve deux fois.** Liste vide, ou position connue qui manque : deux lectures complètes, à 10
   secondes au moins, sur les deux horloges du poste (`H-XM-POSITIONS-SYNC`). Les positions vues, elles, peuvent se
   fermer dès la première.
7. **Une heure refusée ne retient que sa position.** Les autres positions, et les règles qui ne lisent aucune heure,
   continuent.
8. **Une position que le programme n'a pas ouverte** n'est pas fermée par lui. Il alerte et retient les entrées. Une
   seule exception est proposée, sous l'arrêt d'urgence : question 8.
9. **La liste des ordres en attente ne retient aucune fermeture.** Ce point a été ajouté après l'acceptation de ce
   texte, avec l'accord du propriétaire. Une fermeture ne tire rien de cette liste : sa cible, son volume et la
   protection contre un doublon viennent de la base et des positions.
   - Les sorties se décident sur les positions attestées. Une fermeture part après une nouvelle lecture des positions,
     jamais sur la liste des ordres. Une panne du terminal, de la session, du bail ou de la base interrompt toujours
     le passage.
   - Liste absente, ou incomplète parce qu'elle montre un ordre que le programme ne connaît pas : les entrées sont
     fermées, un arrêt demandé ne finit pas, et une alerte critique le dit. Les sorties restent examinées, même si une
     annulation ne peut pas se décider faute de liste : l'état écrit est « dégradé », jamais « en pause » pour cette
     seule cause (§ 10).
   - Le compte ne se prouve vide que sur une liste complète. Un ordre vu, même inconnu, efface une preuve d'avant ;
     une liste absente ne l'efface pas (§ 8, coupure longue).
   - Un ordre ne passe pour parti que sur une liste complète.
   - **Le programme n'annule pas un ordre qu'il ne connaît pas, même sous l'arrêt d'urgence** (§ 8). Un ordre d'un type
     inconnu se retire à la main. Un ordre en cours d'ajout, de modification ou de retrait attend de redevenir lisible.
     Le gardien, quand il est qualifié, demande sous cet arrêt le retrait de tous les ordres.
   - Une fermeture dont la précédente a une issue inconnue attend toujours sa preuve.

**Les transactions**
- La première lecture prend tout l'historique du compte. Les suivantes partent de la dernière transaction écrite, avec
  24 heures de recouvrement (valeur proposée, à mesurer). Aujourd'hui, tout l'historique est relu à chaque passage, ce
  qui use le quota du courtier.
- L'historique complet est relu une fois par jour et après chaque reconnexion, puis comparé à la base.
- **Une transaction déjà écrite garde sa date.** Elle se retrouve par compte, serveur et ticket. Un autre montant, ou
  une autre date, est un refus nommé, jamais une correction.
- Sans cette règle, chaque redémarrage ferait passer les anciennes transactions pour des conflits.
- Avant un arrêt le vendredi, le service prévient si une transaction est trop récente pour être datée sûrement.

### 6. Mesurer l'écart d'heure

Le serveur de XM n'est pas à l'heure UTC. Sans écart confirmé, aucune heure n'est convertie, donc aucune entrée n'est
jugée.

- **Mesure** : l'heure du dernier prix d'un symbole choisi dans la configuration. Cinq lectures au plus, à une
  seconde ; elle s'arrête au premier prix nouveau.
- **Confirmation** : deux mesures égales, séparées de 60 secondes à 15 minutes. Marché ouvert, il faut environ 1 min
  10 (calculé, pas mesuré).
- **Rythme** : toutes les 60 secondes pendant un doute, toutes les 5 minutes ensuite.
- **Les sorties passent avant.** Chaque lecture est un travail séparé, au rang de la collecte. La sonde se retire dès
  qu'une sortie est due. Un prix déjà lu à ce passage lui suffit.
- **Marché fermé** : aucune mesure. Après 15 minutes, l'écart n'est plus confirmé : entrées fermées, doute écrit en
  base.
- **L'heure de réception** se lit sur l'horloge sans recul du poste au moment même où le prix arrive. Un essai du
  service le prouve.
- Aucun prix n'est écrit ni affiché par la sonde.
- **Dans les essais, le faux serveur est à deux ou trois heures de l'UTC, jamais à zéro** : une conversion oubliée se
  verrait.

### 7. Démarrer, puis reprendre

| | Étape | Si elle échoue |
| --- | --- | --- |
| 1 | Barrières 1 à 3 du § 3 | refus |
| 2 | Verrou des lectures MT5 du poste, sans attendre | refus : une autre lecture est en cours |
| 3 | Configuration : compte attendu, heure du serveur déclarée | refus, avec la vraie raison. Un compte XM déclaré en UTC, ou non déclaré, est refusé |
| 4 | Base : type, version, deux rôles ; limites de durée relues sur les connexions du service | refus |
| 5 | Terminal désigné : réservé par son dossier pour toute la vie du service, puis ouvert et seul | refus, avant tout appel au terminal ; ni bail pris, ni base changée |
| 6 | Compte reconnu par la base, puis bail du compte | refus : mauvais compte, ou un autre programme le sert ; le terminal est rendu |
| 7 | Connexion, compte relu. Le signe de vie commence, à l'état « démarrage » | refus ; le bail et le terminal sont rendus |
| 8 | Début du doute sur l'heure écrit en base | entrées fermées |
| 9 | **Reprise**, ci-dessous | entrées fermées, sorties libres |
| 10 | Sonde de l'heure ; arrêt d'urgence, mandat et plan de phase en vigueur ; points de contrôle signés ; gardien | entrées fermées |
| 11 | Droit d'ouvrir du compte (ADR 0056) ; intentions d'avant le démarrage inscrites « perdues » | entrées fermées |

- Les étapes 5 et 6 ont été échangées après l'acceptation de ce texte, avec l'accord du propriétaire : un programme
  refusé à l'étape 5 n'a encore rien changé en base.
- **Un programme figé garde son terminal.** Aucun autre ne démarre à sa place sur ce poste : le propriétaire le ferme
  d'abord à la main, attend 30 secondes, puis relance. D'ici là, aucune sortie ne part ; le stop protège, puis le
  gardien quand il est qualifié et si le mandat le demande. Le remplacement décrit plus bas commence donc après cette
  fermeture.
- Dans les essais, les étapes 2, 5 et 11 emploient de faux verrous : aucun terminal n'est cherché sur le poste.
  L'essai écrit lui-même l'état du gardien.
- Aucune sortie n'attend les étapes 10 et 11.
- Un refus alors que la base connaît une position ouverte le dit à l'écran, avec le geste à faire dans le terminal.
- Sur XM, tant que le service tourne, aucune autre lecture MT5 n'est possible sur le poste ; et une lecture en cours
  empêche le service de démarrer. Avec une position ouverte, le propriétaire ne lance donc aucune autre lecture.

**La reprise suit le même ordre au démarrage, au retour de la base et au retour du terminal.** Elle commence toujours
par deux preuves : le bail, relu, est encore à nous ; le compte, relu, est le même. Sans elles, rien ne part.
Ensuite :

1. commandes marquées « j'envoie » passées « issue inconnue » ; commandes échues fermées ;
2. carnet des sorties et mandat relus, positions relues chez le courtier (§ 5) ;
3. numéros d'ordre manquants cherchés chez le courtier (§ 9) ;
4. sorties dues inscrites : celles du carnet, l'arrêt d'urgence, un stop manquant, les règles du mandat ;
5. **ces sorties partent**, sauf pour une position dont une fermeture est peut-être déjà partie ;
6. issues inconnues réconciliées, puis les sorties qu'elles libèrent ;
7. transactions écrites, registre à jour ;
8. entrées ouvertes, si tout le § 8 est vrai.

- **Un second programme qui remplace un programme figé** suit le principe accepté par le propriétaire : seule attend
  la position dont une fermeture est peut-être en route. Les autres se ferment tout de suite. Ce principe demande que
  chaque position se reconnaisse à ses deux numéros.
- Un retour bref de la base ne suffit pas. La durée de la coupure revient à zéro après un passage entier où la base a
  répondu, reprise finie et sorties examinées, même si une autre étape a échoué. Tout le reste demande encore un
  passage complet réussi.

### 8. Un passage, les entrées et les sorties

**Un seul fil, toujours dans cet ordre** : bail ; passerelle ; positions ; sorties déjà dues ; sorties nouvelles ;
positions en doute ; issues inconnues ; transactions et registre ; prix et heure ; intégrité ; intentions, une à la
fois ; photographie du compte. Les sorties dues sont relues après l'intégrité et entre deux intentions.

**Si le passage dure, le bail se prouve de nouveau pour une sortie. Cet ordre ne change pas.** L'âge de la preuve est
regardé trois fois : avant de relire chez le courtier la position ou l'ordre visé, avant de signer, puis avant
d'envoyer. À 20 secondes ou plus, la preuve est redemandée à la base. Si la base ne la donne pas, rien ne se signe : la
sortie reste due, comme quand la base est trop lente pour écrire, et le passage suivant recommence par le bail. Une
commande déjà signée ne part que si la base l'accepte.

| État | Entrées | Sorties | On en sort quand |
| --- | --- | --- | --- |
| Démarrage | non | non | bail pris et compte vérifié |
| Reprise | non | oui, position relue | les huit points du § 7 sont finis |
| Ouvert | oui | oui | un doute, une panne ou une demande d'arrêt |
| Sorties seules | non | oui | le doute est levé par une preuve |
| Base coupée | non | **non** : rien ne part sans être écrit | la base répond, puis reprise complète |
| Entrées verrouillées | non | oui | un redémarrage par le propriétaire |
| Arrêt demandé | non | oui | aucune position, ou confirmation qui nomme chaque position laissée |

**Une entrée** suit la chaîne sans raccourci : `TradeIntent`, Risk Engine, Compliance Engine, `OrderCommand` signée,
passerelle. Elle part seulement si tout est vrai au jugement, puis de nouveau juste avant l'envoi :

- mandat signé en vigueur, et stratégie admise par une décision signée ou, pour un ordre de recette seulement, statut de
  recette de l'ADR 0059. Le statut de simulation n'est jamais accepté pour un compte XM ;
- reprise finie, aucune sortie due, aucune issue inconnue, aucune position non reconnue ;
- heure du serveur confirmée, prix récent, registre et transactions à jour ;
- arrêt d'urgence lu et non posé, gardien vivant et conforme (`EntryGate`, jamais le contrôle de la simulation) ;
- voie d'alerte vivante (question 7) ;
- preuve du bail récente, audit de l'entrée écrit d'abord.

Une information illisible vaut un refus.

**La règle du pire prix reste telle quelle** (ADR 0050). Le mot « marché » y désigne deux choses, et elle juge les deux,
avant la signature :

- **le type de l'ordre**, choisi par le programme. Seule une entrée « au marché » peut passer ; une entrée limite ou
  stop est refusée ;
- **le mode d'exécution du symbole**, fixé par le courtier pour ce compte. En mode « instantané » ou « sur demande », le
  courtier refuse au-delà de l'écart envoyé : le prix est borné, l'entrée peut passer. En mode « au marché » ou « en
  bourse », il ignore cet écart et rien ne borne le prix : l'entrée est refusée, même si l'ordre est de type « au
  marché ». Un mode inconnu ou illisible vaut un refus.

Le mode du compte de recette n'est pas encore lu. Que XM applique bien cet écart se vérifie en démo
(`H-XM-EXECUTION-MODE`).

**Les faits d'une entrée se lisent avant de prendre l'intention.** Une intention prise dans la file a toujours une issue
écrite : la prendre sans ses faits la perdrait. Le service regarde donc l'intention de tête et la laisse en place
pendant qu'il lit, un symbole par passage : le sien, puis ceux des positions et des ordres en attente. Il la prend quand
tout est lu, et la juge dans la même étape.

- **Sans rien lire**, il prend et refuse, sous sa vraie cause, une intention échue, d'un autre compte, qui n'est pas au
  marché, dont le prix est en pause, ou retenue par une intention d'avant le démarrage.
- **L'attente a une fin** : 40 secondes, ou moins de 10 secondes de validité restante. Le temps passé entrées fermées ne
  compte pas dans les 40 secondes. L'intention est alors refusée, et le journal dit combien de temps elle a attendu, et
  pourquoi. Une lecture ratée n'est pas une attente : elle refuse au passage suivant.
- **Une base ou un terminal perdus pendant ces lectures** laissent l'intention dans la file.
- **Tant qu'une fermeture reste due**, aucune intention n'est regardée. Exécutée, elle le reste jusqu'à la lecture qui
  prouve l'absence de la position, donc au moins jusqu'au passage suivant.
- **Des faits lus pour une intention ne servent jamais à une autre** : la première a pu ouvrir une position.
- Les caractéristiques d'un symbole valent 60 secondes et la marge d'un lot 30 secondes, comme dans la simulation ; au
  plus 5 symboles par entrée. **L'envoi relit** le prix, les caractéristiques et le mode d'exécution.

Ces valeurs sont dans `config/ops/xm-entries.yaml`. Elles sont calculées, pas mesurées. Trois limites en viennent :

- si le levier du compte baisse, la marge jugée reste trop basse pendant 30 secondes au plus ; le courtier, lui,
  applique la vraie au moment de l'ordre ;
- de plusieurs intentions publiées ensemble, une à quatre se jugent par minute, selon le nombre de symboles ; les
  dernières finissent refusées ;
- la file des intentions est aujourd'hui commune à tous les comptes. Une file par compte reste exigée avant que deux
  comptes servent ensemble (§ 11) : sinon, chacun prendrait et refuserait les intentions de l'autre.

**Les sorties** ne sont jamais retardées tant que la base répond. Seuls ces cas retiennent une sortie :

| Cause | Ce qui protège |
| --- | --- |
| Base coupée, trop lente pour écrire, ou qui refuse d'écrire | stop chez le courtier ; alerte ; puis la règle des coupures longues, ci-dessous |
| Bail pris par un autre programme | l'autre programme, et le stop |
| Une fermeture de cette position est peut-être déjà partie, ou cette position, inconnue du carnet, est peut-être celle, renumérotée, d'une fermeture en route | le stop ; alerte à 60 secondes |
| Terminal ou liaison perdus, marché fermé | le stop, sauf marché fermé |
| Quota du courtier | une réserve gardée pour les sorties |
| Fermeture d'avant en échec certain : refusée, échue, annulée ou en échec. L'essai suivant attend 1 seconde, puis 2, 4, 8, 16, 32, et 60 au plus, sans abandon | le stop ; alerte à 60 secondes |

- Un prix du symbole absent, non lu, croisé, ancien ou sans heure sûre, un arrêt d'urgence, un registre bloqué ou un
  gardien absent ne retiennent jamais une sortie. Une cotation croisée, où la vente dépasse l'achat, est inutilisable :
  elle compte comme un prix absent. Sans prix du symbole, elle part au dernier prix de la position, lu avec elle à ce
  passage. Si ce prix manque ou n'est pas supérieur à zéro, ou si les caractéristiques du symbole manquent ou sont
  périmées, rien ne part : la sortie reste due, le programme réessaie, l'alerte part à 60 secondes et le stop protège.
- Un mandat illisible empêche seulement de décider les sorties qui en dépendent. Celles déjà dues partent.
- **Le délai après un échec certain ne vaut jamais pour une issue inconnue** : elle est réconciliée, sans renvoi. Le
  stop serveur reste sur chaque position. Avant le premier ordre XM, l'alerte de ces échecs doit atteindre le
  propriétaire par un canal qui marche, et le marché fermé doit être traité.
- **Marché fermé.** La sortie due part d'abord, même si l'horaire dit le symbole fermé : un horaire faux ne retient
  jamais un premier essai. Si le courtier répond « marché fermé », elle attend sans nouvel envoi, tant que le marché est
  fermé à coup sûr ; un prix neuf du symbole la fait repartir, même si l'horaire dit fermé. Sinon elle repart, avec le
  délai ci-dessus. Après un redémarrage, ou si sa position n'a pas été relue, elle peut faire une demande de plus.
  L'alerte des 60 secondes part comme pour toute sortie retenue.
- **Une annulation d'ordre en attente suit le même délai** après un échec certain, et la même règle quand le marché est
  fermé. Une issue inconnue se relit, sans renvoi, comme pour une fermeture.
- **Fermé à coup sûr** demande tout ceci, et au moindre doute le marché n'est pas fermé :
  - des horaires du symbole en cours de validité. Tant que le gardien ne les exporte pas, ce sont ceux que le
    propriétaire a relevés à l'écran, compte par compte, datés et valables 92 jours au plus
    (`config/demo/market_sessions.yaml`) ;
  - aucune séance sur toute la plage que peut avoir l'heure du serveur, avec une heure de marge de chaque côté. Marché
    fermé, le dernier écart confirmé sert à borner cette plage, jamais à convertir une donnée (ADR 0055) ; aucun écart
    jamais mesuré, et rien n'est sûr ;
  - un prix resté le même deux minutes au moins et relu depuis deux minutes au plus. Tant qu'une sortie attend, le prix
    de son symbole se relit une fois par minute.
- **Coupure longue de la base : c'est le service qui pose l'arrêt d'urgence « tout fermer », après 15 minutes, et le
  gardien ferme.** Le gardien ne ferait rien de lui-même, car le signe de vie continue.
  - La durée se compte sur des échecs répétés. Marché fermé à coup sûr, elle s'arrête et garde sa valeur.
  - **Base perdue, cette règle ne tient que deux minutes.** Chaque lecture du terminal prend d'abord sa place dans le
    quota commun, qui est en base (ADR 0024) : aucun prix ne se relit plus. Deux minutes après le dernier prix, le
    marché n'est donc plus tenu pour fermé, et la durée avance comme un jour ouvert. L'arrêt peut ainsi se poser un
    jour fermé. Le propriétaire le lève avant la réouverture ; sinon tout se ferme à la réouverture.
  - Une base qui répond compte aussi comme coupée quand, à cause d'elle, aucune fermeture ne peut être décidée ou
    essayée : bail, preuve du compte ou quota refusés ou trop lents ; carnet non relu, compte non prouvé vide ;
    passerelle fermée alors qu'une fermeture est due. Une fermeture qui attend derrière une écriture refusée compte de
    même, tant que cette écriture reste refusée. Un terminal perdu, base saine, ne compte pas, ni une fermeture qui
    attend seulement l'issue d'une précédente : la durée garde sa valeur.
  - Le vendredi, **si le mandat interdit le week-end**, elle passe à 5 minutes dès l'heure où ces fermetures doivent
    partir. Si cette heure ou l'écart du serveur est inconnu, les 5 minutes valent dès 00:00 UTC.
  - Deux cas sans arrêt : le dernier passage réussi ne montrait ni position, ni ordre, ni issue inconnue, et aucun
    envoi n'a commencé depuis ; ou, depuis le lancement, la reprise n'a pas encore prouvé une première fois le bail et
    le compte. Dans ce second cas, la durée ne court pas. Le service alerte aussitôt, répète l'alerte tant que la
    coupure dure, n'écrit aucun signe « connecté » ni « dégradé », et reprend quand la base répond.
  - Pour repartir, il faut le document signé du propriétaire.
  - **Tant que le gardien n'est pas qualifié**, l'arrêt n'est pas posé ainsi : l'alerte part, et le propriétaire
    ferme.
- **Un stop doit être confirmé, pas seulement demandé.** Une position du programme relue sans stop deux fois de suite,
  dont une après l'issue connue de son entrée, se ferme aussitôt, avec une alerte. Une seule lecture fausse ne coûte
  donc pas une fermeture réelle. Un stop illisible n'est pas un stop absent : alerte, sans fermeture. Position
  étrangère sans stop : alerte, entrées fermées. Stop plus large que le dernier confirmé : question 4.
  - Si l'issue est encore inconnue 60 secondes après que le programme l'a vue sans stop, il la ferme aussi, par son
    numéro. Une nouvelle lecture complète doit la montrer encore sans stop, et elle doit être reconnue comme la sienne.
    Sinon : alerte, sans fermeture par ce cas. L'issue de l'entrée reste inconnue : aucun renvoi, entrées fermées. Le
    service refuse de démarrer avec un numéro magique à 0.
  - Elle est reconnue comme la sienne si toutes ces conditions sont vraies : le numéro magique du programme, jamais 0 ;
    une entrée signée du même compte, sans issue connue, de même symbole et de même sens ; un volume qui ne dépasse pas
    celui de cette entrée ; une position absente de la liste prise avant l'envoi, et dont l'identifiant n'appartient à
    aucune autre entrée ; et chaque position du programme encore inexpliquée, avec ou sans stop, a sa propre entrée qui
    peut l'expliquer.
  - Les 60 secondes se comptent sur l'horloge sans recul du poste. Un redémarrage les remet à zéro ; l'alerte part quand
    même. Une position qui est peut-être celle d'une fermeture déjà partie attend.
- **Sous l'arrêt d'urgence**, le service ferme chaque position par son numéro et annule les ordres en attente, en
  seconde voie du gardien (ADR 0052). Ses conditions restent entières : la copie de l'arrêt est écrite en base **avant
  la première de ces fermetures**, sinon aucune d'elles ne part ; compte en couverture seulement ; jamais de fermeture
  par symbole, ni partielle.
- **Ce service sait faire ces deux fermetures, essayées sur le faux courtier seulement.** Le service simulé ne les fait
  pas : sans gardien, un arrêt d'urgence y laisse les positions ouvertes, avec leur stop. Aucun service ne décide
  encore d'annuler un ordre en attente. Sur XM, les fermetures de la seconde voie attendent toujours la preuve qu'une
  fermeture par numéro n'ouvre jamais de position inverse (`H-XM-CLOSE-BY-TICKET`).
- **Les annulations n'attendent pas cette preuve** : annuler un ordre n'ouvre aucune position. La copie de l'arrêt en
  base reste exigée avant elles aussi, et un ordre que le programme ne connaît pas ne s'annule toujours pas (§ 5,
  point 9). Un ordre peut s'exécuter pendant son annulation : le courtier la refuse, et une position existe, avec son
  stop. Cette voie ne la ferme pas avant la preuve ; le gardien la ferme quand il est qualifié, et d'ici là le
  propriétaire le fait. **Avant tout usage, un essai prouve ce cas** : la position est vue au passage suivant, une
  alerte part, et le compte n'est jamais dit vide sans avoir relu les ordres, les transactions et les positions.
- **Pendant une pause des entrées demandée par le propriétaire, le programme annule ses propres ordres d'ouverture en
  attente** (décision du propriétaire du 2026-12-26). Un ordre qui s'exécute est une entrée : la pause n'en permet aucune.
  - Seule compte une pause que le propriétaire a demandée, à l'écran, en ligne de commande ou par Telegram, et lue avec
    certitude parmi tous les arrêts actifs. Une pause d'une autre origine, un arrêt d'urgence illisible, une alerte en
    panne ou un prix absent ferment les entrées, sans faire commencer aucune annulation.
  - Seuls les ordres d'ouverture du programme sont annulés. Un ordre posé à la main, ou par un autre programme, n'est
    jamais touché : il peut encore ouvrir une position pendant la pause.
  - Le reste d'un ordre exécuté en partie est annulé aussi (exception à l'ADR 0045, règle 2). La partie exécutée reste
    ouverte. Un reste illisible ou incertain n'est jamais annulé à l'aveugle.
  - Les positions gardent leur stop et leurs règles de sortie. Les fermetures passent avant ces annulations.
  - Une annulation signée va jusqu'au bout, avec ou sans redémarrage, même si la pause est levée entre-temps. Marché
    fermé, elle attend l'ouverture : l'ordre peut s'exécuter juste avant.
  - Un ordre peut s'exécuter pendant son annulation : la position reste ouverte, avec son stop, et une alerte le dit.
    Cette alerte doit atteindre le propriétaire avant le premier ordre XM.
  - À la levée de la pause, aucun ordre annulé n'est remis. Les entrées restent fermées tant que le sort de chacun n'est
    pas prouvé. Si le courtier ne le montre plus, le propriétaire n'a aujourd'hui aucun geste pour les rouvrir.
  - Le motif signé reste `PENDING_EXPIRY`. Le journal dit « annulé pendant une pause », jamais « expiré ». Après un
    redémarrage, il dit « à l'arrêt demandé ou pendant une pause », car la base ne garde pas laquelle des deux.
  - La simulation ne change pas : elle suit l'ADR 0054, amendement 1.
- Une fermeture qui échoue n'est jamais renvoyée. Une nouvelle décision est prise, une fois la précédente connue.

**Trois cas arrêtent tout, sorties comprises** : la base dit qu'un autre programme a pris le bail ; le terminal montre
un autre compte ; deux fils appellent la passerelle. Continuer pourrait fermer deux fois, ou toucher un autre compte.

**Pièces obligatoires.** Le service refuse de démarrer s'il manque l'une de ces protections, facultatives en
simulation : alerte des 60 secondes ; lecteur des numéros d'une position ; numéro d'ordre écrit avec l'issue ; réserve
de quota des sorties ; preuve d'audit des entrées ; contrôle du gardien ; limites de durée de la base. Un essai par
pièce retirée. **Un gardien absent ou une voie d'alerte muette n'empêchent pas de démarrer** : ils ferment les
entrées, jamais les sorties.

### 9. Aucun doublon

- Chaque commande passe une seule fois de « prête » à « j'envoie », et la base refuse la seconde écriture. Une seule
  fermeture à la fois par position.
- **Reconnaître une position** : quatre règles.
  1. L'issue d'une entrée et son numéro d'ordre s'écrivent dans la même transaction, ou pas du tout. Ce sont deux
     écritures aujourd'hui. Un compte rendu mal formé ne retient pas l'issue pour toujours : elle s'écrit seule, avec
     une alerte critique, et la recherche au démarrage retrouve le numéro.
  2. Position, ordre et transaction doivent s'accorder sur leurs numéros.
  3. Le commentaire de l'ordre ne suffit jamais : symbole, côté, volume et stop sont comparés aussi.
  4. Plusieurs correspondances possibles : aucun numéro n'est attribué, et le doute reste.
- Le volume que l'ordre dit avoir exécuté doit égaler la somme des transactions lues. Sinon, l'issue reste inconnue.
- **Aucune trace n'est jamais la preuve que rien n'est parti.** Une issue inconnue ne donne jamais de renvoi.

### 10. S'arrêter, et le signe de vie

**Arrêt demandé.** Une seconde commande, jamais Ctrl+C. La demande nomme le démarrage visé : une vieille demande est
sans effet. Les entrées se ferment d'abord. Compte à plat, constaté par deux lectures : le droit d'ouvrir, la
connexion et le bail sont rendus, le dossier du terminal en dernier. Le journal finit par « arrêt normal » et le
nombre de positions laissées : la surveillance distingue ainsi un arrêt voulu d'une disparition. Position ouverte :
question 2.

**Base coupée n'est pas bail perdu.** Le service ne s'arrête que si la base **dit** qu'un autre programme a pris le
bail. Sinon, il reste en marche, compte la durée et applique la règle des coupures longues.

**Le signe de vie** est un fichier du poste, écrit toutes les 5 secondes sans la base. Le gardien le lit : si le
mandat le demande, il ferme tout quand ce signe manque trop longtemps, 10 minutes au plus.

| Situation | État écrit | Compteur du gardien |
| --- | --- | --- |
| Compte pas encore vérifié | rien | continue |
| Du compte vérifié au premier passage où une sortie peut partir | « démarrage » | continue |
| Tout va bien | « connecté » | remis à zéro |
| Entrées fermées, base coupée ou sorties seules | « dégradé » | remis à zéro |
| Terminal injoignable, ou sorties pas examinées à ce passage | « en pause » | continue |
| Boucle figée : aucun passage fini depuis 2 minutes | plus rien | continue |

- **Les sorties sont examinées si**, à ce passage, les positions ont été relues et chaque sortie due a été essayée, ou
  retenue pour une cause nommée. Sinon, l'état est « en pause » : le gardien croirait tout en ordre et personne ne
  fermerait.
- Une sortie que notre propre panne empêche de partir n'est pas examinée : réponse précédente pas relue à ce passage,
  ou journal, clé ou signature en échec. De même si les sorties nouvelles n'ont pas pu être décidées : carnet non écrit,
  ou arrêt d'urgence non lu. L'état est alors « en pause ». Ne donnent pas cet état : un refus du courtier, un quota,
  un marché fermé, une réponse relue mais encore inconnue, un mandat illisible, une heure en doute, un prix absent, une
  position étrangère. Si c'est le quota qui empêche de relire la réponse, la sortie est seulement en attente : le
  gardien ne prend pas le relais ; restent le stop et l'alerte à 60 secondes.
- **Exception : base coupée.** L'état reste « dégradé », même si le terminal est injoignable en même temps, car la
  règle des 15 minutes court encore.
- Une position ouverte à la main ou un mandat illisible ne font pas courir le compteur : sinon, le gardien fermerait
  tout pour une position que le propriétaire a voulue.
- Le signe s'écrit hors de la boucle : une boucle figée ne peut pas se signaler elle-même.
- **Aucune entrée tant que le gardien n'a pas lu un signe écrit après le premier « connecté » ou « dégradé ».** Sinon,
  son compteur, déjà dépassé, lui ferait fermer la position aussitôt ouverte. Aucune sortie n'attend ce contrôle.
- Ces deux dernières règles sont exigées avant de signer un mandat « tout fermer ». D'ici là, le mandat reste en
  « alerte seule ».

### 11. Prérequis

**Pour développer** : l'accord du propriétaire à ce texte, et les numéros de migration de la coordination. Le faux
courtier existe. Les branches déjà écrites s'intègrent ensuite, sans bloquer le début.

**Pour lire XM sans ordre** : l'amendement du § 1 ; l'heure du serveur par compte et la garde du dernier compte
fusionnées ; la mémoire de l'heure en base, avec l'accord pour cette base ; le compte rattaché par le propriétaire.

**Pour le premier ordre en démo XM**, tout ce qui suit, sans exception :

- ce service complet et ses essais verts, fusionnés ; le second amendement du § 1 ;
- positions reconnues à deux numéros ; réconciliation partielle ; file par compte ; interruptions ; ordres en attente
  annulés à l'arrêt ;
- base trop lente comptée comme coupée, et remplacement sans attente générale, qualifiés sur PostgreSQL ; bail reconnu
  sans nom interne de PostgreSQL ;
- battement par compte ; transactions XM enregistrées ; registre ouvert à ces transactions, par décision du
  propriétaire ;
- fermetures sous l'arrêt d'urgence et sans stop, codées et prouvées ; alerte réellement reçue par le propriétaire ;
  alerte des 60 secondes exigée au démarrage ;
- semaines qui finissent un jeudi réglées dans le calendrier ;
- mode d'exécution du symbole et autres caractéristiques du compte lus, puis arbitrage du propriétaire sur le pire prix
  en mode d'exécution « au marché » ; les deux refus du § 8 appelés avant chaque signature, avec un essai pour chacun ;
- gardien compilé, chargé et qualifié, protocole 2 ; garde commune des comptes (ADR 0056) ;
- statut de recette codé et prouvé (ADR 0059) ;
- preuves de recette exigées ; plateforme continue en place ; mandat signé, et accord pour cet ordre.

**Aucun de ces points n'est levé par ce texte.**

### 12. Essais, rouges d'abord

| Sujet | Ce qui doit être prouvé |
| --- | --- |
| Barrières | un essai par refus du § 3 ; compte réel refusé ; aucun appel d'envoi hors de l'adaptateur |
| Lecture | liste vide puis pleine ; ticket en double ; position connue absente une fois ; compte qui change ; heure refusée pour une seule position ; lecture en échec, jamais zéro |
| Transactions | redémarrage sans doublon ; montant ou date contredits, refusés ; recouvrement ; relecture complète |
| Heure | serveur à +2 h et +3 h ; changement d'heure ; marché fermé ; sonde en cours et sortie due, la sortie passe avant |
| Démarrage | chaque ligne du § 7 en échec ; bail rendu après un refus ; chaque pièce obligatoire retirée |
| Sorties | chaque cause qui ne doit pas retenir une sortie ; stop absent une fois, deux fois, illisible ; arrêt d'urgence sans copie en base ; le gardien ferme d'abord, puis l'inverse ; fermeture due pendant chaque attente |
| Signe de vie | boucle figée ; base coupée 14 minutes, puis 15 ; base coupée et terminal injoignable ensemble ; panne qui empêche les sorties ; position étrangère ; mandat illisible ; première entrée avant lecture par le gardien |
| Arrêt | position ouverte ; vieille demande ; ordre en attente ; base coupée |
| Pause demandée | nos ordres annulés, ceux des autres intacts ; pause du propriétaire posée après une pause automatique ; pause automatique seule et arrêt illisible, aucune annulation ; pause levée après une annulation refusée une fois ; reste d'un ordre exécuté en partie ; ordre exécuté pendant son annulation ; marché fermé ; aucun ordre remis à la levée ; ordre d'un autre programme retiré pendant la pause, les entrées rouvrent ; le motif au journal |
| Coupure longue | 14 et 15 minutes ; vendredi avec et sans week-end permis ; heure de fermeture inconnue ; marché fermé ; compte certainement vide ; envoi commencé juste avant la coupure ; gardien non qualifié |

**L'essai central : un faux courtier qui survit à l'arrêt.** Le service est coupé à chacun de ces moments, puis un
service neuf repart avec la même base et le même faux courtier.

| Coupure | Attendu |
| --- | --- |
| avant d'écrire « j'envoie » | rien n'est parti ; la sortie est décidée de nouveau |
| après « j'envoie », avant l'envoi | issue inconnue, aucun renvoi, entrées bloquées, alerte |
| après l'envoi, avant d'écrire la réponse | l'ordre est retrouvé ; un seul ordre chez le courtier |
| pendant l'écriture de l'issue et du numéro | les deux, ou aucun |
| une position sur trois a une fermeture en route | les deux autres se ferment tout de suite |
| pendant l'écriture des transactions | aucune en double, aucune perdue |
| base coupée, programme en marche | aucun envoi ; au retour, positions relues d'abord |

Dans chaque cas : jamais deux fermetures d'une position, jamais de position inverse, aucune entrée avant la fin des
sorties. Une série garde la même clé d'un service à l'autre, comme sur XM ; une autre la change. Les essais sur
PostgreSQL tournent en CI, sur des bases jetables.

## Questions au propriétaire

**La question 1 demande sa propre réponse.** Pour les questions 2 à 8, un seul « oui à tout » suffit pour suivre les
recommandations.

1. **En démo, un même programme peut-il signer les ordres et les envoyer ?** C'est un écart à l'ADR 0023.

| | Un seul programme par compte (recommandé en démo) | Deux services, comme l'ADR 0023 |
| --- | --- | --- |
| Ce que vous perdez | la signature n'arrête plus une erreur ou une intrusion dans ce programme | rien |
| Ce qui reste | contrôle avant signature, signature contre une commande changée en base, stop sur chaque position, gardien séparé, compte réel refusé par ce programme | les mêmes, et la séparation |
| Coût | un accord nouveau avant tout compte réel, qui revient à deux services | positions, prix, heure et marge passent par la base : tables et migrations neuves, règles de fraîcheur ; deux programmes et deux comptes Windows à lancer et à surveiller ; une sortie dépend des deux |

   Recommandé : un seul programme, en démo seulement. Une sortie dépend de moins de pièces, et l'écart cesse avant
   tout compte réel.

2. **Arrêt demandé alors qu'une position est ouverte ?** Recommandé : le service reste en « sorties seules » jusqu'à
   sa fermeture. Une seconde confirmation, qui nomme chaque position laissée, permet de l'arrêter quand même : elle
   garde son stop, mais plus rien ne la ferme à la fin de sa durée ni le vendredi. Si le mandat dit « tout fermer »,
   le gardien la ferme ensuite.
3. **Mandat expiré avec une position ouverte : ses règles de sortie s'appliquent-elles encore ?** Recommandé : oui.
   Elles ne font que fermer. Sinon, la position ne garde que son stop.
4. **Stop trouvé plus large que le dernier confirmé : alerte et entrées fermées, ou fermeture immédiate ?**
   Recommandé : l'alerte et les entrées fermées, car un stop existe encore.
5. **Panne imprévue d'une étape : les entrées se verrouillent et les sorties continuent ?** Recommandé : oui. En
   simulation, tout s'arrête, et cela ne change pas.
6. **Arrêt demandé : les ordres d'ouverture en attente sont-ils annulés d'abord ?** Recommandé : oui. Sinon, l'un
   d'eux pourrait ouvrir une position que personne ne suit.
7. **Sans voie d'alerte vivante, les entrées restent-elles fermées sur XM ?** Recommandé : oui. Le service lit un
   petit fichier du poste et exige deux choses : la surveillance a donné signe de vie depuis moins de 2 minutes,
   **et** Telegram a accepté un message depuis moins de 13 heures. La seconde est nécessaire : une
   surveillance en marche ne prouve pas qu'un message peut partir. Le délai de 13 heures est le dernier filet : un
   message d'essai part déjà après 4 heures sans message accepté. Aucune sortie n'est retenue.

   **Telegram en panne** (décision du 2026-12-25). Le service XM n'ouvre plus de position dès que Telegram refuse les
   messages depuis 10 minutes, même si le courriel de secours fonctionne. La limite est atteinte à 10 minutes justes.
   - Tout message que Telegram n'a pas confirmé compte comme un refus : réponse négative, absence de réponse, réponse
     illisible. Les 10 minutes partent du premier refus depuis le dernier message accepté.
   - Un appel léger, qui n'écrit rien au propriétaire, part toutes les 2 minutes. S'il échoue, un message d'essai
     silencieux part aussitôt, puis toutes les 2 minutes tant que Telegram refuse. L'appel léger ne ferme rien et ne
     rouvre rien : seul un message compte. Une panne vue par cet appel ferme les entrées en 13 minutes environ.
   - Si l'appel léger échoue alors que les messages passent, les entrées restent ouvertes, et un message d'essai part au
     plus toutes les 10 minutes. Une vraie panne ferme alors les entrées en 21 minutes environ.
   - Si l'appel léger passe alors que les messages sont refusés, la panne ne se voit qu'au message d'essai suivant, qui
     part après 4 heures sans message accepté : les entrées se ferment alors au plus tard en 4 heures et 10 minutes
     environ.
   - Les entrées reprennent d'elles-mêmes dès que Telegram accepte un message. Un courriel accepté ne les rouvre jamais.
   - Le courriel dit la panne et sa fin. Une panne du courriel seul se dit par Telegram et ne ferme rien.
   - Si Telegram demande d'attendre, aucun message ne part vers lui avant la fin du délai, une heure au plus. Les
     alertes urgentes n'attendent pas : dès que la panne a 2 minutes, elles partent par le courriel, quand il est
     libre.
   - Les fermetures et les stops n'attendent jamais ce contrôle.
   - La durée se compte aussi sur une horloge qui ne recule pas. La surveillance garde l'heure du début de panne à
     travers ses redémarrages.
   - Après un redémarrage de la surveillance, aucun message ancien ne compte : les entrées restent fermées jusqu'à ce
     que Telegram accepte un message. Le premier essai attend deux minutes, sauf au tout premier lancement. Une
     surveillance qui redémarre sans cesse n'envoie donc pas plus d'un essai par canal et par deux minutes. Quand le
     poste n'enregistre plus rien, une alerte peut, elle, repartir à chaque redémarrage : le lanceur espacera ceux-ci.
   - Si le poste refuse d'enregistrer les alertes, cela se dit une fois par démarrage, deux minutes après le premier
     refus, par Telegram, sinon par courriel. Sans rien à écrire, ce premier refus peut n'arriver qu'après quatre
     heures. La fin se dit aussi, sauf si la surveillance a redémarré entre-temps. Un redémarrage ne rouvre pas les
     entrées pour autant.
   - Cette limite s'ajoute aux deux autres : une surveillance de moins de deux minutes, un message accepté par Telegram
     depuis moins de treize heures. Sans preuve lisible, les entrées restent fermées.
8. **Sous l'arrêt d'urgence, le programme ferme-t-il aussi une position qu'il n'a pas ouverte ?** Recommandé : oui,
   sous cet arrêt seulement. La référence le définit par « tout fermer, tout bloquer ». Partout ailleurs, il n'y
   touche pas, **même si elle n'a pas de stop** : il alerte. Le gardien fait déjà ainsi sous cet arrêt : le oui aligne
   les deux voies.

## Conséquences

- Le service avance sans attendre XM, et chaque règle de reprise se prouve avant le premier ordre.
- La CI refuse tout code qui rapprocherait un paquet de l'envoi réel. Brancher XM demandera de changer ce contrat,
  donc un texte et un accord : ce ne peut pas être un oubli.
- Un résultat obtenu ici est `SIMULATED`. Il ne prouve ni une performance, ni le comportement de XM.
- Deux boucles vivent côte à côte, la simulée et celle-ci. Le coût est accepté : la boucle simulée retient une
  fermeture quand le prix manque, ce qui serait dangereux sur XM.

## Limites

- **La coupure est jouée dans un seul processus.** Un programme réellement tué n'est pas éprouvé par ces essais.
- **Le faux courtier n'est pas XM.** Le commentaire gardé, le numéro de position qui change, la réponse à une
  fermeture déjà faite et la durée d'un envoi restent à constater en démo.
- La connexion et la reconnexion réelles ne sont pas éprouvées ici : elles ont leurs propres essais, avec
  l'adaptateur.
- **Python n'empêche pas un code hostile du même programme d'importer l'adaptateur.** Les barrières protègent d'une
  erreur, pas d'une malveillance.
- Une réponse de la base figée sans coupure peut bloquer le programme. Le signe de vie cesse alors, et le gardien
  prend le relais.
- Les durées de ce texte sont calculées, pas mesurées.

## Alternatives écartées

- **Attendre la plateforme continue pour commencer** : écarté par le propriétaire. Le service est le plus long à
  écrire, et rien dans son code n'en dépend.
- **Étendre le service simulé** : une option « XM » dans la même commande pourrait se choisir par erreur, et ses
  règles de session, un compte par démarrage, sont contraires à celles d'un compte XM.
- **Lire XM et envoyer au faux courtier** : des positions vraies et des ordres faux ne s'accorderaient jamais. La
  réconciliation ne prouverait rien, et une étape de plus rapprocherait l'envoi réel.
- **Interdire seulement les imports directs de l'adaptateur** : un module intermédiaire suffirait à contourner la
  règle.
- **Essayer sur DEV-SIM** : elle garde les preuves des sessions simulées, et ses règles de session interdisent la
  reprise que l'on veut éprouver.
