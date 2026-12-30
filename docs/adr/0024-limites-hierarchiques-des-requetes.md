# ADR 0024 — Limites hiérarchiques des requêtes au courtier

Statut : acceptée, 2026-12-06 (gel des contrats v1 validé par le propriétaire, version 0.3.0).

## Contexte

Les limites de requêtes étaient définies par compte seulement. Avec plusieurs terminaux par VPS et plusieurs VPS,
la somme des limites locales pouvait dépasser ce que le système doit s'interdire globalement ; un redémarrage ou une
reconnexion pouvait aussi rouvrir des seaux pleins et produire une rafale.

## Décision

- `RateLimitPolicy` (`config/compliance.yaml`) définit un seau à jetons (`TokenBucket` : débit par seconde, rafale,
  plafond par minute au plus 60 fois le débit) par catégorie (`TRADE`, `ORDER_CHECK`, `PRICE_POLL`, `HISTORY`,
  `INFO`) à chaque niveau : système, VPS, terminal, compte, symbole.
- Partage statique : chaque niveau enfant, multiplié par le nombre maximal d'enfants (`max_vps`,
  `max_terminals_per_vps`, un compte par terminal), tient dans le niveau parent ; le contrat le vérifie au chargement
  (`TokenBucket.fits_within`). Le plafond global est ainsi garanti sans coordination entre processus.
- Une requête consomme un jeton à tous les niveaux qui la concernent ; elle attend ou est reportée si un seul est
  vide (`ComplianceDecision` à report).
- Redémarrage : les seaux repartent vides (`buckets_start_empty_after_restart`) ; reconnexion : délai exponentiel
  borné (`ReconnectPolicy`) ; augmentation du nombre de terminaux : nouvelle configuration revue, puisque le partage
  statique repose sur le maximum déclaré.
- Interdictions explicites (`forbidden_practices`, ensemble minimal imposé par le contrat) et refus de positions
  opposées entre comptes en réel.
- Valeurs initiales prudentes, à confirmer en démo : hypothèse H-RATE-01 (`docs/runbook/xm-facts.md`).

## Conséquences

Le limiteur (jalon 1.6) applique la configuration validée ; le partage statique gaspille la capacité des terminaux
inactifs, ce qui est accepté au volume visé. Un partage dynamique ne sera étudié que si la mesure en démo montre une
contrainte réelle.

## Alternatives écartées

Limiteur central partagé (point unique de défaillance, dépendance réseau entre VPS) ; limites par compte seulement
(plafond global non garanti).

## Amendement 1 (2026-12-14) : une part des requêtes réservée aux sorties

Statut : approuvé par le propriétaire le 2026-12-14. Texte complet :
`docs/reports/2026-12-14-projet-amendement-adr-0024.md`, SHA-256
`7312586d63d34c35fe035b62abf80bb81c158ea1079a2c301f4f9c9c957ad201`. Le paragraphe approuvé pour cette ADR, tel quel :

> **Amendement (date de l'accord).** Sous les plafonds existants, inchangés, une part des requêtes du connecteur est
> réservée aux sorties : fermeture, réduction, annulation d'un ordre en attente et arrêt d'urgence, avec leurs lectures. Par
> compte et sur toute période de 60 secondes, les demandes ordinaires s'arrêtent à 3 requêtes de trading sur les 9 du
> connecteur, et à 118 lectures d'information sur 199. Une demande est ordinaire si elle ne déclare rien ; un resserrement
> de stop est ordinaire. La configuration refuse une réserve nulle, ou égale au total. La réserve est tenue par le budget
> partagé en base ; si un plafond y manque, la demande ordinaire est refusée. Elle protège les sorties de nos propres
> requêtes. Elle ne garantit ni un nombre de fermetures par minute, ni un délai.

Du même texte : « C'est le contrôle qui déclare une sortie, d'après la commande signée. Ni une stratégie ni l'agent ne
le peuvent. »

**Condition de cet accord** : « preuves PostgreSQL avant tout branchement »
(`docs/reports/2026-12-15-decisions-du-proprietaire.md`, n° 10). Le texte complet les énumère, dans « Avant tout
branchement », point 5. La boucle du service XM n'ouvre pas la réserve avant que ces preuves soient vertes en CI.

## Amendement 2 (2026-12-27) : la réserve des lectures dès qu'une sortie est due, et plusieurs fermetures ensemble

Statut : dans `docs/adr/README.md`.

### Pourquoi

Une sortie lit le compte avant sa signature, puis encore avant son envoi. L'amendement 1 n'ouvre la réserve qu'à la
commande signée : les lectures d'avant prennent la part ordinaire, et peuvent attendre jusqu'à une minute.

Quand plusieurs fermetures sont dues ensemble, le connecteur n'a que neuf envois par minute, un toutes les trois
secondes. Une à la fois par passage, la dernière partait trop tard, et des fermetures refusées sans cesse prenaient la
place des autres.

Durées **mesurées en simulation** le 2026-12-27 : le service entier, un courtier factice qui répond aussitôt et le vrai
limiteur de requêtes (`SIMULATED`), depuis la cause jusqu'au départ de la dernière fermeture, avec trois secondes entre
deux passages. Elles ne mesurent rien chez XM, dont le temps de réponse s'ajoute.

| Cas | Dernière fermeture partie |
| --- | --- |
| Six, toutes acceptées | 34 secondes, même juste après trois autres ordres |
| Six, dont une refusée trois fois | 55 secondes ; **72** juste après trois autres ordres |
| Une refusée trois fois, à côté d'une septième position encore ouverte | **78 secondes** |
| Neuf, toutes acceptées | 49 secondes |
| Dix, toutes acceptées | **76 secondes** : la dixième attend la minute suivante |
| Une seule, le programme meurt juste avant l'envoi puis redémarre aussitôt | **76 secondes** : il doit d'abord être sûr que la première demande ne partira plus |

### Règle

1. **Qui déclare la sortie avant la signature : le carnet des sorties**, donc le contrôle. Une sortie est « due » quand
   elle y est inscrite et pas encore finie. Ni une stratégie, ni l'agent, ni un appelant ne peuvent le dire à sa place.
2. Les lectures d'information d'une sortie due prennent la réserve, du début de sa tentative à sa fin, quelle que soit
   l'issue. Hors de ce bloc, tout redevient ordinaire.
3. **Une sortie que le carnet ou le journal empêche déjà de signer ne prend pas la réserve** : son délai court encore
   après un échec certain (1 à 60 secondes), ou sa commande précédente est sans réponse. La réconciliation de cette
   commande garde la règle de l'amendement 1.
4. À chaque passage, une sortie due ouvre la réserve une fois au plus, dans l'ordre de la règle 11.
5. **Aucun plafond ne change** : 199 lectures d'information par minute et par compte, 118 ordinaires, 81 réservées ; les
   mêmes rafales, le même rythme.
6. Les plafonds des requêtes de trading ne changent pas : neuf par minute pour le connecteur, dont six réservées aux
   sorties. Leur réserve reste jugée sur la demande et sur la position relue. Les règles 10 à 12 disent seulement qui
   attend.
7. L'annulation d'un ordre en attente garde la règle de l'amendement 1 : elle ne passe pas par le carnet des sorties, et
   n'ouvre la réserve qu'une fois signée.
8. **Pendant la minute de blocage qui suit un journal des quotas illisible**, la réserve ne s'ouvre pas avant la
   signature. Le prix n'a pas de réserve : la fermeture ne partirait pas, et ses lectures seraient perdues.
9. Restent ordinaires : la lecture générale de chaque passage, une entrée, un stop resserré, et toute demande qui ne dit
   pas ce qu'elle est.
10. **Un nouvel essai laisse la place aux premiers.** Après un échec certain, une fermeture ne reprend une place
    d'envoi que s'il en reste une, dans la minute, pour chaque position du programme dont aucune fermeture n'est encore
    signée, six au plus.
11. **L'ordre des sorties d'un passage** : les positions sans stop ; puis les fermetures déjà essayées deux fois, avec
    ou sans stop, une seule par passage ; puis les premiers essais des positions que leur stop protège ; puis les
    annulations d'ordres en attente ; puis les deuxièmes essais de ces positions. À égalité, celle qui attend depuis le
    plus longtemps.
    - Une annulation ne passe jamais avant une position sans stop. Un stop en doute compte comme absent.
    - Quatre fermetures au plus commencent à un même passage. Celle qui a déjà été essayée deux fois ne commence que si
      aucune autre ne l'a fait avant elle.
    - Aucune ne garde cette place pour elle : une fermeture qui échoue toujours n'en fait attendre aucune sans fin.
12. **La place d'envoi se juge pour l'instant de l'envoi.** Avant de commencer, puis juste avant de signer, le programme
    retire de l'attente annoncée le temps minimum des lectures qui restent. Il ne signe donc pas une commande qui ne
    pourrait pas partir. Ce temps est un minimum : une fermeture qui aurait pu partir attend parfois le passage suivant.
13. **Une position que la lecture générale du passage ne montre plus ne se relit pas** : sa fermeture attend, sans rien
    prendre au quota, que son absence soit prouvée. L'identifiant décide, pas le ticket. Sans lecture générale, rien
    n'est tenu pour absent.
14. **Une fermeture en échec garde sa réponse jusqu'au passage suivant**, sauf ce qui peut cesser au même passage : une
    position enfin reconnue, une base qui répond de nouveau.

### Preuves exigées avant d'activer

Les preuves PostgreSQL de l'amendement 1 d'abord. Puis, avec le courtier factice, un essai par ligne :

- six sorties sans prix et une sortie refusée une fois, qui pourrait partir : elle part dans le délai mesuré ;
- une sortie qui attend son délai, ou une réponse, ne prend aucune place réservée ;
- pendant la minute de blocage, aucune lecture d'avant la signature ne prend la réserve ;
- ni une entrée ni un stop resserré n'entrent dans le bloc, et le bloc se referme après une erreur ;
- jamais plus de 199 lectures par minute, ni plus de 118 ordinaires ;
- quota plein à chaque étape : la sortie attend sans compter comme une panne du service, et repart ;
- six, sept et neuf fermetures ensemble : la dernière part en moins de 60 secondes, et une seule commande est signée par
  position ;
- une fermeture refusée deux fois, à côté d'une puis de trois autres qui échouent toujours : elle part en moins de 60
  secondes ;
- l'ordre complet de la règle 11, avec une annulation ;
- un stop perdu pendant le passage qui ferme les autres : sa fermeture part en moins de 60 secondes.

### Ce que cela ne garantit pas

- **Un délai.** Le rythme des lectures et le quota d'envoi restent. Dépassent la minute, mesurés : dix fermetures
  ensemble, une fermeture que le courtier refuse trois fois juste après trois ordres ou à côté d'une septième position,
  et une reprise après une mort du programme juste avant l'envoi. Calculés seulement : neuf fermetures juste après trois
  ordres (65 secondes), et sept fermetures avec dix secondes entre deux passages.
- **À côté d'autres fermetures en échec**, une fermeture refusée plusieurs fois attend son tour. Après deux refus,
  mesuré : 43 secondes à côté de trois autres toujours refusées. Calculé seulement : environ 50 à côté de cinq autres,
  et 90 après trois refus.
- Après un journal des quotas illisible, les sorties n'ont que six places d'envoi pendant une minute.
- Rien n'est mesuré chez XM (H-RATE-01).
