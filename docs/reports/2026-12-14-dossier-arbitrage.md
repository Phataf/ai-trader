# Dossier d'arbitrage du 2026-12-14

Dix textes à approuver **un par un**. Approuver un texte permet d'écrire le code correspondant ; cela n'autorise ni fusion, ni
migration appliquée, ni connexion à un compte, ni ordre, ni clé, ni dépense.

Les « compléments » sont des clauses ajoutées par ce dossier, quand le texte ne dit pas exactement ce que vous avez décidé. Les
approuver vaut pour le texte **et** ses compléments, qui y seront recopiés avant le code.

## Où en est chaque texte

**Approuvés par le propriétaire le 2026-12-14, vers 23:38 UTC, tels qu'écrits : n° 1 avec 1-a et 1-b, n° 2 avec 2-a, n° 3, n° 4, n° 10.** L'accord
vaut pour l'empreinte indiquée à chaque section. Il permet d'écrire le code, sans fusion, migration appliquée, connexion ni ordre. Un
texte modifié change d'empreinte : l'ancien accord ne s'y reporte pas. **Les n° 5 à 9 ne sont pas approuvés.**

| N° | Texte | Position du propriétaire | Ce qui manque |
| --- | --- | --- | --- |
| 1 | Limites d'entrée signées | **Approuvé**, avec 1-a et 1-b | Code |
| 2 | Observation du compte A | **Approuvé**, avec 2-a, compte A seul | Code ; la première lecture reste un feu vert distinct |
| 3 | ADR 0039, décision de gestion | **Approuvé**, critères de réalisation ajoutés | Code |
| 4 | ADR 0040, option A | **Approuvé**, critères de réalisation ajoutés | Code, avec le n° 10 |
| 5 | ADR 0042, cycle sans écriture | Principe favorable, **à corriger** | **Texte révisé prêt** (§ 5), proposé et pas encore approuvé |
| 6 | ADR 0043, reprise signée | Favorable, reprise à la fenêtre suivante, **à préciser** | **Texte révisé prêt** (§ 6), proposé et pas encore approuvé |
| 7 | ADR 0041, dépense d'IA, premier mode | Favorable avec 7-a et 7-b, **à corriger** | **Texte révisé prêt** (§ 7), proposé et pas encore approuvé |
| 8 | Clés retirées et révoquées | Favorable à l'ancienne version, **à corriger** | **Texte révisé prêt** (§ 8), proposé et pas encore approuvé |
| 9 | Droits signés des sources | **Adoption reportée** | **Texte révisé prêt** (§ 9) ; dépend du n° 8 |
| 10 | Amendement de l'ADR 0024, réserve des sorties | **Approuvé**, critères de réalisation ajoutés | Code, puis preuves PostgreSQL avant tout branchement |

Les critères de réalisation des n° 3, 4 et 10 vont dans un document à part : leur texte garde donc son empreinte. Les n° 4 et 10 partagent
**une seule** montée de version de `RateLimitPolicy`. Le blocage pour preuve manquante fera l'objet d'un texte séparé : preuve calculée **et**
signature, jamais la signature seule.

---

## 1. Limites d'entrée signées

`docs/reports/2026-12-13-projet-adr-prix-limite-signe.md`, commit `74c28ef3af8534a1a56517b8c9e2ba2da8f58707`
SHA-256 `3f5c73a4543da3143ce77a343f96fea9691696c72a2c70a85d0e065318858a64`

**Pourquoi.** Essai sur courtier fictif : 1,80 USD approuvés, le prix bouge avant l'envoi, 6,80 USD risqués. Rien ne le voit.

**Clauses.**
1. Chaque approbation et chaque commande portent un bloc signé : pire prix d'entrée, risque maximal, pas et taille de contrat, valeur
   du pas, coûts, équité jugée, marge maximale, empreinte des positions et ordres.
2. La taille se calcule au **pire prix**, sur le plus petit de : registre, équité du compte moins la réserve, plafond du mandat.
3. Ordre au marché permis seulement si le courtier applique l'écart de prix demandé. Sinon, ordre limite seulement. **Ordres stop
   d'entrée refusés partout.** Mode d'exécution inconnu : refus.
4. Après l'attente du quota, tout est relu. Équité plus basse, position ou ordre changé, marge, valeur du pas ou prix au-delà de la
   limite : refus, sans nouvelle taille ni nouvel essai.
5. Valeurs provisoires : 20 points d'écart, 1 seconde d'âge du prix, réserve de 0,1 % sur la valeur du pas.
6. Aucune sortie ne lit ces limites.

**Contrats.** `RiskDecision` et `OrderCommand` passent en version 2. Pas de migration attendue.

**Compléments, pour suivre vos décisions du 2026-12-14.**
- **1-a.** Un ordre limite est refusé tant que `H-XM-LIMIT-FILL` (jamais exécuté plus mal que son prix) n'est pas démontrée. Seul
  un essai en démo, que vous autorisez à part, peut faire exception pour la démontrer.
- **1-b.** Aucune stratégie de marché n'est convertie en ordre limite sans nouvelle version, nouveau backtest et nouvelle validation.

**À savoir.** Si XM exécute au marché, les deux stratégies actuelles ne pourront pas entrer : elles n'émettent que des ordres au
marché. La conception de leurs versions à ordre limite est prête, pas leur code.

## 2. Observation du compte A avec le mot de passe principal

`docs/reports/2026-12-13-projet-mode-observation-a.md`, commit `698348e13f2046e779ba4bfc029865ac92a5b657`
SHA-256 `01c67fd8b75bc194d3e07c1b9f21e8e97d16782443e3e45612f5279202298947`

**Clauses.**
1. Python se **rattache** à un terminal que vous avez ouvert et connecté. Il ne lit ni le coffre ni le mot de passe.
2. Compte A seulement, terminal portable réservé, `C:\TraderIA\terminals\xm-demo-a`.
3. Trading automatique coupé et API Python interdite de trading : relus avant et après chaque lot. Valeur absente : refus.
4. Ports 22345 et 22346 fermés. Aucune position, aucun ordre, aucune transaction nouvelle.
5. Douze fonctions permises ; jamais `order_check`, `order_send`, `login` ni `symbol_select`.
6. Au premier écart, arrêt définitif de la séance.

**Différence avec la règle en place (PR n°41).** Aujourd'hui, des droits de trading actifs arrêtent la lecture. Ce mode l'accepte,
pour le compte A seulement, parce que le terminal interdit le trading à Python. Ailleurs, la règle reste.

**Complément 2-a.** La règle de la PR n°41 reste active jusqu'à ce que le code de ce mode soit fusionné et testé. La première
lecture demande un feu vert distinct.

**Limite.** On ne prouve pas que le terminal refuserait un ordre : seul un envoi le montrerait, et il n'est pas demandé.

## 3. ADR 0039 : décision de risque pour la gestion des positions

`docs/adr/0039-decision-de-risque-de-gestion.md`, commit `ed0278e`
SHA-256 `f3f4ce5514ce62cdf36dc62f9e28b612afd4136f284a9104284073b5ba73390f`

**Clauses.**
1. Nouveau document `ManagementRiskDecision` pour déplacer un stop, fermer en partie ou en totalité, annuler un ordre en attente.
2. Le stop ne fait que se rapprocher, le volume ne fait que baisser, le risque après n'est jamais supérieur au risque avant.
3. Valable 60 secondes au plus, une seule fois, pour une position, un compte et un mandat précis.
4. Juste avant l'envoi, l'état est relu : position, côté ou volume différent, refus. Un stop modifié n'empêche **jamais** une fermeture.
5. Les sorties d'urgence n'ont besoin d'aucune de ces décisions.

**Contrats.** `ManagementRiskDecision` v1 ; `ManagementCommand` v2 ; une migration (`0012`, provisoire). **Différence avec vos
conditions du 2026-12-08 :** aucune.

## 4. ADR 0040, option A : pas de positions opposées dans un compte

`docs/adr/0040-couverture-dans-un-meme-compte.md`, commit `ed0278e`
SHA-256 `8b61f0b7310150d64ed03a1bb99a0c74526a57c0d8207e95fccf799350486121`

**Clauses.**
1. Ouverture refusée si le compte a déjà, en sens opposé sur le même symbole, une position, un ordre en attente ou une commande
   d'issue inconnue.
2. Aucun réglage ni mandat ne désactive la règle. Données inconnues ou périmées : refus.
3. Elle ne concerne que les ouvertures, jamais une sortie. La passerelle la refait juste avant l'envoi.

**Contrats.** `RateLimitPolicy` v2 et une ligne dans `config/compliance.yaml`. **Différence avec aujourd'hui :** la règle
provisoire ignore les ordres en attente et peut être désactivée.

## 5. ADR 0042 : clore un cycle sans écriture

`docs/adr/0042-cloture-d-un-cycle-sans-ecriture.md`, commit `ed0278e`
SHA-256 `d65d365bc4eb9d492cfc678c30135ddd328f1e49003cfaf88a5b71249c8145e7`

**Clauses.**
1. Un cycle sans trade se clôt avec un décompte de zéro, au lieu de rester bloqué.
2. Aucune perte, aucun budget consommé ni verrou n'est remis à zéro.
3. Une écriture tardive va dans le cycle suivant ; un cycle clos ne se rouvre pas.
4. Une clôture n'émet aucun ordre et ne ferme rien.

**Contrats.** `CycleClosure` v2 ; une migration (`0013`, provisoire). **Différence avec vos décisions :** aucune.

**Version révisée du 2026-12-14, à approuver :** branche `lot1/adr-drafts-1.6`, commit `eec1ef4`, même fichier,
SHA-256 `fee41c0ceb674c41a45d4acd11e8286b5e70ff3aa9d960fba67462817612f509`. Relue par la coordination le 2026-12-15.

- **Correction de fond.** L'ancienne version affirmait que la première écriture du registre existe toujours. C'est faux : rien
  ne l'écrit encore. Le texte distingue donc deux cas : un cycle vide d'un registre déjà ouvert, et un premier cycle dont le
  registre n'a jamais été ouvert.
- **Premier cycle sans registre.** Il ne se clôt à zéro que si le contrôle prouve, dans une seule transaction, qu'il n'y a
  jamais rien eu pour ce compte et ce mandat : aucune écriture, aucun état, aucun trade, aucune commande, aucune position ni
  ordre au courtier. Une trace trouvée refuse (`REGISTER_LOST`) ; une lecture impossible refuse aussi (`REGISTER_UNKNOWN`).
  Le cycle reste alors ouvert, entrées refusées. La clôture n'écrit jamais le capital d'ouverture à votre place.
- **La base vérifie elle-même** le décompte et la tête de la chaîne, par une contrainte et un déclencheur. Les anciennes
  clôtures restent telles quelles. Le retour arrière est refusé dès qu'une clôture v2 existe.
- Vérifié en lecture seule sur `traderia_dev` le 2026-12-15 : aucune clôture de cycle enregistrée.

## 6. ADR 0043 : reprise signée après une limite de perte

`docs/adr/0043-reprise-signee-et-suspension-des-entrees.md`, commit `ed0278e`
SHA-256 `e13a02a599186213b915fd736656455c87f744941cd7336e3e66c67b6fc04155`

**Clauses.**
1. Un document signé par `owner-*` lève **une** suspension précise, une seule fois, dans les 24 heures.
2. Il vaut pour le registre que vous avez vu. Une écriture arrivée entre-temps le rend sans effet.
3. Aucune perte n'est effacée. Le verrou du budget global ne se lève jamais ainsi : il faut un nouveau mandat.
4. Aucune sortie n'est bloquée. Porte illisible ou périmée : entrée refusée.
5. Au redémarrage, la suspension est recalculée de deux façons ; un désaccord refuse les entrées.

**Contrats.** `EntryResumeDecision` v1 ; version suivante de `SignedEnvelope` ; une migration.

**À confirmer :** même signée, la reprise n'a d'effet qu'à la **période suivante**. Sinon, une même semaine aurait deux limites de
perte entières. Recommandation : confirmer.

**Hors de cette approbation :** le blocage pour preuve manquante. Votre règle (preuve calculée **et** signature, jamais l'une sans
l'autre) est écrite par le chantier 1 à `34b04bc`, mais le calcul n'existe pas encore. Elle vous sera soumise à part.

**Version révisée du 2026-12-14, à approuver :** branche `lot1/adr-drafts-1.6`, commit `eec1ef4`, même fichier,
SHA-256 `82b7412b5fd1234b9e76aad18f91f9490352195178018e7f16e0d62f1bb999cf`. Relue par la coordination le 2026-12-15.

- **La reprise à la fenêtre suivante est écrite comme règle.** Le document se signe dans les 24 heures qui précèdent
  l'ouverture de la fenêtre suivante, ou après. Signé trop tôt, il n'est pas encore valable mais n'est pas usé. Il sert une
  seule fois. Expiré, il ne revit jamais, même si l'horloge recule.
- **Cycle continu : pas de reprise signée.** La suspension dure jusqu'à un texte séparé. Sinon, une reprise donnerait une
  seconde limite de perte entière dans la même période.
- **Limite dite franchement :** signer un **nouveau mandat** dans la même semaine ouvre un registre neuf, donc une nouvelle
  limite. Ce texte ne ferme pas cette voie. Elle passe par votre signature, jamais par le système ; le texte séparé devra
  la traiter.
- **Au redémarrage**, la suspension est retrouvée par deux sources. Un désaccord, par exemple après une restauration
  partielle, refuse les entrées. Ce blocage ne se lève qu'avec le texte « preuve manquante », pas encore écrit : les entrées
  peuvent donc rester fermées longtemps dans ce cas. Les sorties ne sont jamais bloquées.

## 7. ADR 0041 : autorisation de dépense d'IA, premier mode

**Version révisée du 2026-12-14, à approuver :** branche `lot3/adr-0041-premier-mode`, commit
`d04aa8b11a5c6850178ba62ae09d6517c53af281`, SHA-256 `bc376f600d9a775f7dcdb207506a28519feb7f26d24667ea79ab6ca969a5c632`. Elle remplace
la version ci-dessous.
- **Toute** autorisation tient dans un seul mois civil UTC, pas seulement la première.
- Les plafonds de l'organisation **et** de l'espace de travail : relevés au plus 7 jours avant la signature, dans le même mois, et un
  refus réellement constaté depuis 90 jours au plus. Sans les deux refus constatés, aucune autorisation positive. Recharge automatique
  coupée, champ obligatoire.
- Le crédit Max qui expire n'est pas le plafond qui repart à zéro le 1er du mois.
- Nouveau § 9 : perte maximale restante, chiffrée cas par cas (appels en vol, copie de la machine, clé d'accès volée). Le dépassement
  possible chez le fournisseur reste inconnu et n'est pas supposé nul.
- Clé retirée ou révoquée : renvoi au texte n° 8.
- Le fonctionnement continu est sorti dans `docs/adr/projet-temoin-continu-ia.md` (SHA-256 `88b5215f…eadcfb`), étude non soumise.
  Accepter le n° 7 n'accepte rien de ce document.

Version précédente, remplacée :
`docs/adr/0041-autorisation-de-depense-ia-signee.md`, commit `e169a401b90d3083a5bec050b2424a73c7718eac`
SHA-256 `57b1306919ce80986e725aca312c819cc171d15751e9ba0f040cc78b2a7bd30c`

**Clauses.**
1. Une clé `aispend-*`, tenue hors du poste et du VPS, est la seule à autoriser un montant. `owner-2026` peut seulement couper.
2. 7 jours au plus la première fois, 30 ensuite, sans renouvellement.
3. Le plafond du fournisseur est obligatoire et doit bloquer. C'est une attestation signée : le système ne peut pas le vérifier.
4. L'autorisation vise une seule installation. Base restaurée ou copiée : refus.
5. Un support amovible sert de témoin. Vous publiez dessus **chaque jour** ; sans publication depuis 26 heures, l'IA payante s'arrête.
6. Avant chaque appel : fichier d'autorisation, plafonds, révocations et échéance. Un montant nul coupe sans signature.
7. Une révocation est définitive.

**Compléments.**
- **7-a.** La section « Fonctionnement continu, 24 heures sur 24 » n'est **pas** approuvée. Elle reste refusée tant qu'un verrou
  entre machines, ou un plafond global vraiment bloquant, n'est pas démontré.
- **7-b, fait nouveau.** Le plafond du fournisseur repart à zéro le 1er du mois. Une autorisation à cheval sur deux mois laisserait
  dépenser **deux fois** la perte acceptée. Aucune autorisation ne passe donc d'un mois UTC à l'autre.

**À savoir.** Aucun coût maximal n'est garanti sans le plafond du fournisseur. Deux machines clonées peuvent dépenser chacune le
montant du jour avant d'être détectées.

## 8. Clés du propriétaire retirées et révoquées

`docs/adr/projet-cles-retirees-et-revoquees.md`, commit `f459bdc`
SHA-256 `ed9189d3790f38d214623d836de6b9dda5ea02d1f78df14f96367cbbc117e9a6`
Les versions précédentes (`70fb2236…9834e7`, puis `48d59773…dd13c`) sont remplacées.

**Pourquoi.** Aujourd'hui, une rotation ordinaire de clé rendrait fausses les anciennes décisions signées et bloquerait des entrées.

| État | Signer | Relire une décision déjà inscrite |
| --- | --- | --- |
| En service | Oui | Oui |
| Retirée, sans fuite | Non | Oui, pour l'historique seulement |
| Révoquée, fuite ou soupçon | Non | **Non** |

**Conséquence d'une révocation.** Mandats à signer de nouveau, aucune entrée d'ici là ; stratégies concernées à enregistrer de nouveau.
Les sorties restent possibles. Rien n'est effacé, rien n'est réactivé seul.

**Ajouts du soir, à votre demande.**
1. L'opérateur révoque **tout de suite** sur la machine, par une commande locale sans signature ni PR. La PR vient après.
2. Une révocation connue d'une seule source suffit. Rien ne l'annule, pas même une base restaurée. Après une restauration de la machine
   entière, les entrées restent fermées jusqu'à la comparaison avec la copie indépendante.
3. La clé publique révoquée est gardée comme preuve, sans plus rien autoriser.
4. Le réarmement est signé par une clé nouvelle.
5. `owner-2026.pub` reste en place tant que le code et la procédure ne sont pas prouvés avec des clés éphémères.
6. Les mêmes règles valent pour les clés réservées `aispend-*` (n° 7) et `srcrights-*` (n° 9) ; chacune n'arrête que ce qu'elle autorisait.

## 9. Droits signés des sources

**Version révisée du 2026-12-14, à approuver après le n° 8 :** branche `lot3/droits-sources-revision`, commit
`d7cdf9337988dfd27204c0ce8e19903274ff6dc9`, SHA-256 `20c5857368c7d6e925273fd34f90ecb8a460985781935fa378659461be8df47d`.
- a) Une clé réservée, `srcrights-AAAA-MM`, distincte des mandats, recommandée dès la première source. Une fuite de `owner-2026`
  n'emporterait plus les sources, et inversement.
- b) Registre hors de la base, chaîné, avec copie indépendante. **Après toute restauration, toutes les sources sont fermées** : comparaison
  avec la copie, inventaire des rôles et des droits, caches vidés, puis une nouvelle signature par source.
- c) Une preuve **par droit** ; la conservation doit survivre à la fin du contrat, par écrit. Doute = refus. Un magasin effaçable serait
  une autre ADR, jamais un contournement.
- d) Après une révocation, une nouvelle signature ne rétablit rien. Une récupération demanderait une nouvelle ADR et quatre vérifications
  indépendantes ; sinon la perte est définitive.
- Deux dépendances : le n° 8, qui devra aussi couvrir les clés `srcrights-*`, et des sauvegardes chiffrées dont la restauration est prouvée.

Version précédente, remplacée :
`docs/adr/projet-droits-de-source-signes.md`, commit `562ae6e7ca379bc01e01e2c138e24d05c0aa534d`
SHA-256 `2366f47f5cfde919bacc1f0bdd4a9b983a0846e161958528b81a7f1cbcc22357`

**Clauses.**
1. Sans décision signée, une source n'est ni collectée ni lue. Huit droits, tous à renseigner ; conservation illimitée exigée.
2. Couper ne demande pas de signature ; rouvrir en demande une.
3. Durée : 366 jours au plus, comptés depuis minuit UTC du jour où **vous avez lu les conditions**, pas depuis la signature.
4. À l'échéance, plus de collecte ni de lecture. Une nouvelle décision rend les anciens contenus lisibles.

**Votre question : une récupération est-elle possible après une clé révoquée ?** **Non.** Les contenus collectés sous cette clé
restent stockés mais deviennent illisibles pour de bon. Une nouvelle décision ne vaut que pour les contenus **nouveaux**, et
collecter de nouveau un contenu inchangé ne le rétablit pas. Seule une autre ADR pourrait le changer ; il ne faut pas compter dessus.

---

## 10. Amendement de l'ADR 0024 : une part des requêtes réservée aux sorties

`docs/reports/2026-12-14-projet-amendement-adr-0024.md`, commit `23fd04771d8163b4df3e0f9f8396b8d8e76360a9`
SHA-256 `7312586d63d34c35fe035b62abf80bb81c158ea1079a2c301f4f9c9c957ad201`

Vous en aviez accepté le principe ; voici le texte.

**Clauses.**
1. Aucun plafond n'est relevé. Le gardien et le connecteur ont chacun une part fixe de 9 requêtes de trading par minute et par compte.
2. Sur les 9 du connecteur, 6 sont réservées aux sorties ; entrées et demandes ordinaires : 3 au plus. Lectures : 81 réservées sur 199.
3. **Nouveau :** resserrer un stop compte comme une demande ordinaire, pour qu'un stop suiveur ne vide pas la réserve. Si le
   resserrement attend, le stop déjà posé chez XM reste en place.
4. Ce n'est **pas** une garantie de six fermetures par minute. Juste après une entrée, une sortie peut attendre environ 6 secondes.

**Ensuite.** Nouvelle version d'un contrat, code, puis preuves sur PostgreSQL, avant tout branchement.

---

## Tranché : l'or et l'univers commun de A, B et C

**Décision du propriétaire, 2026-12-14, vers 23:38 UTC : or exclu provisoirement pour les trois.** EURUSD d'abord, US500 candidat sous
conditions. Les modifications sont prêtes à relire sur la branche locale `coord/univers-sans-or` (`cae8ebf`), non publiée. La suite de cette
section est l'analyse qui a précédé.

Vous avez exclu XAUUSD des « options opérationnelles ». Ce mot désigne les options du moteur de décision, donc B et C. **Vaut-il aussi
pour A ?** Trois textes en vigueur prévoient l'or :

- la roadmap et le critère AC1-35 : le premier trader A joue **XAU-ORB**, au jalon 1.12 ;
- les mandats d'exemple : classes permises `FX_MAJOR` et `METAL`. **US500 n'y est pas permis**, alors qu'il est désormais prioritaire ;
- l'ADR 0031 : A, B et C doivent avoir le **même univers** pour être comparés.

| Choix | Conséquence |
| --- | --- |
| **Or exclu pour les trois, indices ajoutés** (recommandé) | Univers commun EURUSD et US500. Autre stratégie à choisir pour A ; aucune n'est qualifiée. ADR 0031, AC1-35 et les trois mandats d'exemple à modifier |
| Or exclu pour B et C, A garde XAU-ORB | A peut avancer seul, mais ses résultats ne se comparent plus à ceux de B et C |
| Or exclu pour les trois jusqu'à la preuve, sans autre choix | Le jalon 1.12 attend une source d'annonces chinoises, sans date |

**Quelle stratégie pour A ?** (note du chantier 2, `af44d41`, vérifiée en partie dans le code)

- XAU-ORB n'est pas programmée : y renoncer ne fait perdre aucun code.
- Deux stratégies le sont, `trend-breakout` et `mean-reversion`. Elles acceptent EURUSD et US500, mais n'y ont **jamais été mesurées**.
- **Aucune ne peut passer d'ordre en démo aujourd'hui**, sur aucun instrument. Le Risk Engine exige une admission signée par vous, fondée
  sur des expériences. Il faut d'abord un historique XM de qualité ; l'historique externe ne suffit pas.
- Les deux entrent au marché : si XM ne garantit pas la borne de prix, ces entrées seront refusées.

Le choix de la stratégie peut donc attendre ; celui de l'univers sert dès la première lecture du compte A.

Autre inconnue : le volume minimal de US500 chez XM peut être trop
grand pour 100 USD ; la lecture des instruments le dira. Rien ne presse : la première observation et la recette technique passent avant.

## Décisions déjà prises, rien à approuver

- **Or.** XAUUSD est exclu des options opérationnelles tant que la couverture des annonces chinoises n'est pas prouvée. Son
  observation peut être autorisée à part. EURUSD et US500 ne sont pas bloqués.
- **Réserve des sorties.** 6 des 9 requêtes de trading et 81 lectures par minute et par compte, acceptées en principe. Le texte
  est maintenant le n° 10 ; rien n'est branché avant votre accord.
- **Anthropic.** Le développement de A, B et C continue, sans appel payant. Détail : `docs/intelligence/strategie-anthropic.md`.

## Plus tard, rien à décider aujourd'hui

- **Numéro du compte A en base.** Enregistrer une lecture du compte écrirait son numéro et le serveur en clair, sans effacement possible,
  y compris dans les sauvegardes. Cinq rôles de service, dont l'agent et les stratégies, pourraient les lire en plus de celui qui écrit. Je
  recommande de fermer d'abord cet accès aux rôles qui n'en ont pas besoin. Les chantiers 1 et 4 préparent cette migration. La première observation n'écrit rien : la question ne se pose
  qu'après.
- **Ordres de recette (jalon 1.11).** Deux règles les refusent aujourd'hui. Projet écrit, en revue : exception limitée à la démo, avec un plan
  signé qui fixe chaque ordre d'avance. Fermer ces positions demande aussi le texte n° 3.

## Comment répondre

Une ligne par texte suffit, par exemple : « 1 approuvé avec 1-a et 1-b », « 6 approuvé, reprise à la période suivante », « 9 refusé ».
Un texte sans réponse n'est pas approuvé.
