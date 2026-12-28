# ADR 0059 — Statut propre aux ordres de recette, tiré du mandat et du plan de phase signés

Statut : **Proposée**, 2026-12-25. Projet du chantier 6, v3 : trois précisions au § 5 et deux essais (25 et 26). Remplace la v2 (`d9432b35…`). Numéro réservé par la
coordination. **Texte seul : aucun code avant l’accord écrit du propriétaire.**

- **Modifie** les ADR 0049 (plan de phase signé) et 0058 (service XM), aux points des § 7 et 8.
- **Ne modifie pas** les ADR 0009 (porte statistique), 0034 (provenance) et 0036 (décisions de statut).
- Base lue : `main` `2afc920`, `lot1/plan-de-phase` `5c5da9d`, `lot1/service-xm` `8cd174c`. Rien n'est exécuté.

## 1. Le problème

Un ordre de recette éprouve la chaîne d'exécution. Il ne vient d'aucune stratégie. Aujourd'hui, le Risk Engine le refuserait toujours sur XM :

| Règle | Motif | Où |
| --- | --- | --- |
| Statut | aucun statut vérifié ; celui de simulation refuse toute intention qui n'est pas simulée | `control/risk/rules.py:289` et `306` |
| Horizon | « horizon enregistré de la stratégie inconnu » | `control/risk/rules.py:495` |

Le propriétaire ne peut pas lever ce refus par une admission. La recette est exclue de la bibliothèque (`core/contracts/lab.py:842`), et une décision sur
une version absente du registre est refusée (`lab/registry/store.py:558`). C'est voulu : une recette n'est pas une stratégie.

Les essais ne l'ont pas montré, car leur banc fabrique un statut `DEMO_ADMITTED`.

**Pourquoi c'est important :** l'amendement 1 de l'ADR 0036 fait venir les coûts mesurés des lectures et des ordres techniques. Sans ordre technique
possible, une partie de ces mesures ne peut pas exister.

## 2. Décision

1. **Un type à part, `RecetteStatus`**, dans `control/recette.py`. Rien ne le convertit en statut du laboratoire, et il n'est écrit dans aucun journal de
   statuts.
2. **Il ne vaut que si tout est vrai** (§ 3). Un fait absent ou illisible refuse comme un fait faux.
3. **Son horizon vient du plan signé** (§ 4), jamais de l'intention.
4. **Un ordre de recette n'a pas d'autre statut possible.** Avec l'approche `ACCEPTANCE_TEST`, un statut du laboratoire est refusé, même `DEMO_ADMITTED`.
   Aujourd'hui, une stratégie admise dont l'intention déclarerait cette approche passerait la règle de statut sans plan de phase.
5. **L'inverse aussi :** toute autre approche est refusée avec ce statut.
6. **Jamais une admission, jamais une statistique, jamais un risque offensif** (§ 6).

## 3. Les conditions

| N° | Condition | Lue dans |
| --- | --- | --- |
| 1 | L'approche de l'intention est `ACCEPTANCE_TEST` et sa stratégie `technical-acceptance` | l'intention |
| 2 | L'intention, le mandat et le plan sont en démo. Provenance `XM_DEMO`, ou `SIMULATED` pour les essais | l'intention, le mandat, le plan |
| 3 | Le compte est celui de recette, `xm-demo-r`, le même que pour la taille (`ACCEPTANCE_ACCOUNT`). Le mandat ne cite que lui | l'intention, le mandat, le plan |
| 4 | Le mandat est signé, en vigueur, et **ne permet que `ACCEPTANCE_TEST`** | registre des documents signés |
| 5 | Le mandat n'est pas offensif | le mandat |
| 6 | Le plan de phase est signé, dans sa validité, dernière version de sa phase, dans la campagne en cours, et rattaché à ce mandat | registre des documents signés |
| 7 | **Un seul** rang du plan correspond : symbole, sens, type, stop, objectif, volume minimal du symbole, et fenêtre d’envoi ouverte maintenant. Deux rangs possibles : refus | le plan, l’horloge injectée, les caractéristiques du symbole |
| 8 | Ce rang n'est pas consommé, et aucun arrêt `PHASE_CEILING` ne vaut pour la phase ou la campagne | journal en base |

- Les conditions 6 à 8 ont **une seule écriture** : une fonction publique sortie de `control/phase_plan.py`, dont `entry_verdict` se sert aussi. `entry_verdict` entier ne convient pas,
  car il exige une perte au stop que cette règle ne connaît pas encore.
- La taille elle-même reste fixée ensuite, au minimum du symbole, par la règle de taille.
- Les empreintes du code et des réglages de l'intention sont tracées, mais pas comparées. Le rang signé fixe déjà tout ce qui part.

## 4. L'horizon

Le contrat du plan ne porte aucun horizon. **Un champ obligatoire s'y ajoute : `horizon`, `SCALP` ou `INTRADAY`.** Aucun autre n'est admis, donc aucune
position de plusieurs jours.

- Une nouvelle version d'une phase garde le même horizon. Une phase suivante peut en changer.
- La règle existante ne change pas : l'horizon de l'intention doit égaler celui du plan, puis être permis par le mandat.
- **Le statut porte l’horizon de son plan**, et la règle de statut le compare aussi. Le juge lit le statut et l’horizon en deux fois : une nouvelle version du plan entre les deux
  ferait sinon juger deux plans différents. Le statut se relit à chaque jugement.
- Ce contrat n'est pas encore dans `main` : le champ s'ajoute avant le gel, sans montée de version.

## 5. Où il est jugé

- **Au jugement**, par le Risk Engine, avec son heure (`ctx.now`). La règle garde son nom, `risk.strategy.status`.
- **Au point d'envoi, le refus qui fait foi ne change pas** (ADR 0049, § 5). Le rang est revérifié, puis consommé, dans la transaction qui inscrit « envoyée ».
  Un statut accordé au jugement ne réserve donc rien : un rang consommé ou un plan échu entre les deux refuse l'envoi.
- **La base refuse elle-même.** `tia.move_command`, seule voie vers « envoyée », refuse une entrée de recette dont la consommation du rang n’est pas écrite dans la même
  transaction. La consommation a sa table, avec une clé unique par campagne, phase et rang. Sinon, un défaut du programme enverrait un ordre sans rang.
- **Comment la base reconnaît une entrée de recette.** L'approche n'a pas de colonne : la base la lit dans l'intention liée à la commande. Absente ou
  illisible, l'entrée est refusée. Sur le compte de recette, toute entrée exige un rang, quelle que soit son approche. Une ligne de consommation sans rang ne suffit jamais.
- La règle juge d’abord, sur une lecture numérotée. La consommation et l’envoi partent ensuite dans une seule fonction de la base : verrou des entrées du compte, recherche du
  passage déjà écrit (une reprise ne se heurte pas à son propre rang), puis consommation et envoi. Elle refuse si le journal du plan **ou un compteur de la phase** a changé depuis la
  lecture : une sortie peut partir entre les deux. Un refus à ce point est un refus avant l’envoi, donc certain.
- **Trace :** chaque décision écrit dans le détail de la règle « recette, aucune admission », avec la campagne, la phase et le rang.
- **Les sorties ne le lisent jamais.** Un plan échu, un rang consommé ou un journal illisible ne retient aucune fermeture.

## 6. Ce qu'il n'ouvre pas

- Aucune statistique : les contrats refusent déjà cette approche dans un certificat (`core/contracts/control.py:270`), une campagne et la bibliothèque.
- **Aucun autre refus n'est levé.** Restent notamment la règle du pire prix « au marché », la référence du spread, le calendrier, l'heure du serveur, l'arrêt
  d'urgence, le gardien, le Compliance Engine et la commande signée.
- Aucun ordre, aucun `order_check`, aucune connexion, aucune signature. Le premier ordre garde son propre accord.
- Le réel reste refusé par les contrats du mandat, du plan et de l'intention.

## 7. Ce qui change dans l'ADR 0049

1. Contrat du plan : le champ `horizon` du § 4, dans le schéma, l'interface et les règles de resserrement.
2. § 5 de l'ADR : le refus anticipé se fait aussi au Risk Engine, par le statut. Il reste une commodité ; le point d'envoi fait foi.
3. Le refus par la base du § 5 ci-dessus : une table de consommation et une réécriture de `tia.move_command`. Cette migration arrive seule, après la 0021 et la n° 224. Son numéro
   vient du registre, et elle garde son propre accord.
4. Ce que signe un rang : distances et sortie prévue, si le propriétaire l’accepte (§ 13).

Les plafonds, les rangs, les budgets, la réserve et `PHASE_CEILING` ne changent pas.

## 8. Ce qui change dans l'ADR 0058

Au § 8, première condition d'une entrée, la phrase devient :

> mandat signé en vigueur, et stratégie admise par une décision signée **ou, pour un ordre de recette seulement, statut de recette de l'ADR 0059**. Le
> statut de simulation n'est jamais accepté pour un compte XM ;

Au § 11, la liste des conditions du premier ordre gagne une ligne : « statut de recette codé et prouvé ». Pendant le développement, le service n'accepte que
des comptes `sim-sNN` : ce statut n'y est donc jamais accordé. Il s'éprouve sur le banc du compte de recette, avec le faux courtier.

## 9. Pièces

| Pièce | Où | Contenu |
| --- | --- | --- |
| Statut | `control/recette.py`, neuf | type, conditions, aucune lecture |
| Règle | `control/risk/rules.py` et `engine.py` | une branche de plus ; l’intention et l’heure sont facultatives, et leur absence refuse un ordre de recette |
| Types reçus | `control/risk/assemble.py`, `control_service/ports.py` | le type s'ajoute à la liste admise |
| Lecture | `control_service/recette_entries.py`, neuf | plan, rangs consommés et arrêts, lus en base ; rend le statut **et** l'horizon du même plan |
| Assemblage | service XM | un seul module construit ces pièces ; un essai garde la liste fermée |

**Il faut d’abord** : le contrat du plan fusionné, son registre, le choix du § 13, puis la consommation des rangs au point d’envoi, avec le refus par la base. Ni le registre ni la
consommation ne sont écrits.

## 10. Essais rouges, écrits avant le code

Faux courtier et données simulées seulement.

| N° | Cas | Attendu |
| --- | --- | --- |
| 1 | Tout est vrai | Statut accepté ; détail « recette, aucune admission », campagne, phase et rang |
| 2 | Approche autre qu'`ACCEPTANCE_TEST` ; autre identifiant de stratégie | Refus |
| 3 | Intention en réel ; provenance externe ou réelle | Refus |
| 4 | Compte A ; compte de session ; mandat qui cite un second compte | Refus |
| 5 | Mandat absent, échu, ou d'un autre identifiant que celui du plan | Refus |
| 6 | Mandat qui permet aussi une autre approche | Refus |
| 7 | Mandat offensif | Refus |
| 8 | Plan absent, pas encore valide, échu, version remplacée, campagne remplacée | Refus, un essai par cas |
| 9 | Signature du plan fausse, ou d'une clé qui n'est pas celle du propriétaire | Refus |
| 10 | Aucun rang ne correspond : symbole, sens, type, stop, objectif, une seconde avant et après la fenêtre | Refus, un essai par champ |
| 11 | Rang consommé ; arrêt de la phase ; arrêt de la campagne | Refus |
| 12 | Journal illisible, plan illisible | Refus de l'entrée, sans jugement favorable |
| 13 | Horizon de l'intention différent de celui du plan ; horizon non permis par le mandat | Refus par la règle d'horizon |
| 14 | Recette avec un statut `DEMO_ADMITTED`, `OFFENSIVE_QUALIFIED` ou de simulation | Refus |
| 15 | Rang consommé, puis plan échu, entre le jugement et l'envoi | Rien n'est inscrit ni envoyé |
| 16 | Fermeture d'une position de recette avec plan échu, rang consommé, journal du plan illisible | Fermeture envoyée |
| 17 | Statut de recette présenté au journal des statuts, à un certificat, à une campagne | Refus par le type |
| 18 | Contrat du plan : horizon absent, `SWING` ou `POSITION` ; horizon changé dans une version | Refus |
| 19 | Pire prix, spread non mesuré, calendrier absent, avec un statut de recette valable | Toujours refusé, par sa propre règle |
| 20 | Liste fermée des modules qui construisent le statut | Égale à celle du § 9 |
| 21 | Deux rangs qui ne diffèrent que par le volume, fenêtres communes | Jamais deux rangs possibles : le volume minimal désigne le bon, sinon refus |
| 22 | Plan d’une phase suivante, d’un autre horizon, enregistré entre la lecture du statut et celle de l’horizon ; nombre de lectures compté | Refus ; une lecture du statut par jugement |
| 23 | Appel direct de `tia.move_command` pour une entrée de recette, sans consommation du rang ; deux envois du même rang en même temps (PostgreSQL) | La base refuse ; un seul passe |
| 24 | Règle appelée sans intention ou sans heure | Ordre de recette refusé ; les autres approches comme aujourd’hui |
| 25 | En base : approche absente ou illisible dans l'intention ; autre approche sur le compte de recette ; consommation sans rang (PostgreSQL) | La base refuse l'entrée ; une sortie part |
| 26 | Réponse perdue après l'envoi, puis reprise ; sortie partie entre la lecture et l'envoi (PostgreSQL) | Même numéro rendu, rang consommé une fois ; entrée refusée |

**Preuve par retrait**, sur une copie, jamais dans l'arbre de travail : chacune des huit conditions du § 3, retirée seule, fait tomber au moins un essai ;
de même pour les points 4 et 5 du § 2, et pour la revérification au point d'envoi. Le compte rendu nomme l'essai tombé pour chaque retrait.

## 11. Essais existants touchés

Liste établie par lecture, à confirmer par une exécution. **Chaque diff exact sera soumis au propriétaire avant tout commit.**

| Fichier | Pourquoi |
| --- | --- |
| `tests/unit/test_strategies_acceptance_path.py` | fabrique `DEMO_ADMITTED` ; son mandat permet deux approches |
| `tests/unit/test_strategies_acceptance_t1.py` | même banc ; sur A, il attend un seul refus, il y en aurait deux |
| `tests/integration/test_recette_verticale_fakebroker.py` | même banc |
| `tests/unit/test_control_path_account.py` | ordre de recette accepté avec le statut du banc et deux approches |
| `tests/unit/test_risk_acceptance_size.py` | même raison, au niveau du moteur |
| `tests/contract/test_phase_plan_contracts.py`, `tests/phase_plan_support.py` | le champ `horizon`, si le contrat est déjà fusionné |
| Essais PostgreSQL qui comptent les tables, les droits ou la tête des migrations | la migration du § 7, point 3 |

`test_risk_rules.py` et `test_simulation_status.py` appellent la règle directement : ils ne changent pas, puisque les paramètres neufs sont facultatifs. Aucune séance simulée n’emploie
`ACCEPTANCE_TEST`.

**Aucun n'est affaibli :** leurs vérifications restent, et le banc reçoit un vrai plan signé d'essai au lieu d'un statut fabriqué.

## 12. Choix écartés

- **Admettre la recette comme une stratégie** : elle citerait des expériences qui n'existent pas, et brouillerait les statistiques.
- **Dispenser la recette des règles de statut et d'horizon** : une exception dans le moteur, sans document signé derrière elle.
- **Étendre le statut de simulation à XM** : il est lié à une base et à un courtier simulés, et l'ADR 0058 l'interdit.
- **Tirer l'horizon du mandat** : un mandat peut en permettre plusieurs ; le plan nomme celui de la phase.

## 13. À trancher avant le code : ce que signe un rang

Le programme de recette calcule ses prix sur les barres, alors que le plan signe des prix exacts : ils ne seraient égaux que par hasard. La condition 7 s’écrit autrement selon que le
rang signe des prix ou des distances. Les chantiers 1, 5 et 6 conseillent des **distances**. Détail : `chantier-6-rang-signe-annexe-v2.md`.
