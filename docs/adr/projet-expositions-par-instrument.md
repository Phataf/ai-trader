# ADR NNNN — Expositions comparées par instrument canonique, et non par nom MT5

Statut : **proposée**, version 4, 2026-12-22. Le numéro est donné à l'arrivée sur `main`. Le principe est validé par le
propriétaire (2.1 à 2.3) ; ce texte attend son accord écrit avant toute fusion.

Remplace la version 3. Trois changements : les réponses du propriétaire sont écrites (§ 2), les comptes simulés
déclarent aussi leur instrument (§ 1), et la livraison se fait en deux parties (§ 6).

Principe décidé par le propriétaire le 2026-12-22 : « Avant le trading simultané sur plusieurs comptes démo, prévoir la
comparaison des expositions par instrument canonique, notamment pour les positions opposées et les limites de risque
globales. »

Précise les ADR 0024 et 0040. L'ADR 0030 ne change pas : aucun plafond commun n'est créé en démo.

## Contexte

Le même instrument peut porter deux noms : `EURUSD` et `EURUSD#`. Toutes les règles qui comparent des positions lisent
aujourd'hui le nom exact du symbole MT5 :

| Règle | Où | Ce qui échappe |
| --- | --- | --- |
| Couverture dans un même compte (ADR 0040) | `compliance/rules.py`, `check_same_account_hedging` | un achat `EURUSD` et une vente `EURUSD#` dans le même compte |
| Moyenne à la baisse | `compliance/rules.py`, `check_averaging_down` | un ajout sur `EURUSD#` à une position `EURUSD` perdante |
| Positions opposées entre comptes | `compliance/rules.py`, `check_inter_account_opposite` | un achat sur A et une vente sur B, sous deux noms |
| Intention en double, 30 secondes | `compliance/rules.py`, `check_duplicate` | la même intention sur `EURUSD`, puis sur `EURUSD#` |

- Aucune règle ne regarde la moyenne à la baisse **entre** comptes, ni un risque total par instrument tous comptes
  confondus. Chaque compte a ses propres plafonds.
- Le 22/12, le propriétaire a constaté à l'œil `EURUSD#` négociable et `EURUSD` désactivé sur A, B et C. Tant que cela
  dure, les trois comptes emploient le même nom et la règle entre comptes voit juste.
- Aucun service ne lit encore les positions de deux comptes. Le seul service ouvert aux entrées est le service simulé,
  avec un seul compte par session.

## Décision

### 1. L'instrument vient d'une déclaration, jamais du nom

- **Comptes de démo** : `config/demo/symbols.yaml` déclare, pour chaque compte, le symbole MT5 exact d'un instrument
  canonique, par exemple `fx:EUR/USD`. Le contrôle le lit dans l'autre sens : pour un couple (compte, symbole),
  l'instrument.
- **Comptes simulés** : `config/ops/simulation-market.yaml` déclare l'instrument à côté du symbole. Ce fichier est
  commun au producteur et au courtier factice. Le champ est obligatoire.
- **Aucune exemption.** Un compte simulé suit la même règle qu'un compte de démo : un symbole non déclaré n'ouvre
  aucune position.
- Les deux déclarations ne se mélangent jamais : un compte `sim-*` n'est pas admis dans la première, ni un compte
  `xm-demo-*` dans la seconde.
- Le vocabulaire est celui du laboratoire (ADR 0035). Les imports d'historiques et le contrôle emploient le même.
- Un même symbole déclaré pour deux instruments d'un même compte refuse le chargement du fichier.
- Les deux fichiers n'admettent qu'**un nom par instrument** et par compte. Une position tenue sous un second nom a donc
  un instrument inconnu, et refuse les entrées du compte (§ 3).
- Aucune ressemblance de noms ne sert de preuve. Retirer un `#` ou un suffixe pour rapprocher deux noms est interdit.
- Un symbole non déclaré donne un **instrument inconnu**. Un inconnu n'est jamais « aucun lien » : voir le § 3.
- Le nom MT5 exact reste seul employé pour lire un prix, envoyer un ordre et suivre une position.

### 2. Ce que chaque règle compare

| Règle | Portée | Effet en démo | Effet en réel (verrouillé) |
| --- | --- | --- | --- |
| **Instrument connu, nouveau** | symbole demandé, positions et ordres en attente du même compte | refus si inconnu | refus |
| Couverture : positions et ordres en attente | même compte, même instrument | refus, inchangé | refus |
| Entrée signée sans issue | même compte, **tout** instrument et tout sens | refus, inchangé | refus |
| Intention en double, 30 secondes | même compte, même instrument, même sens, même stratégie | refus, inchangé | refus |
| Moyenne à la baisse | même compte, même instrument | refus, inchangé | refus |
| Positions opposées | autres comptes, même instrument | avertissement, inchangé | refus, inchangé |
| Moyenne à la baisse, **nouveau** | autres comptes, même instrument, même sens, position perdante | **avertissement** | refus |
| Risque ouvert total par instrument, **nouveau** | tous les comptes suivis | **montré, sans blocage** | refus au-delà du plafond |

- **Réponses du propriétaire, le 2026-12-22** : entre comptes de démo indépendants, avertir, « sans affaiblissement des
  protections individuelles » ; risque consolidé en démo, l'afficher, « avec maintien des plafonds existants ».
- L'effet de la moyenne à la baisse entre comptes est fixé par le code selon le mode. Aucun réglage nouveau ne
  l'atténue. Un mode qui n'est pas la démo refuse.
- Aucun plafond commun n'existe en démo : l'écran dira « aucun plafond fixé ». En réel, le montant sera demandé avec le
  lot du réel. Sans montant, le réel refuse.
- Le risque ouvert se calcule comme aujourd'hui, position par position : perte si le stop est touché, coûts compris,
  avec les caractéristiques du symbole **de son compte**. Additionner des lots serait faux si deux symboles n'ont pas
  la même taille de contrat.
- Une position sans stop a un risque inconnu, jamais nul.
- Ces règles ne concernent que les entrées. Une fermeture, une réduction, un stop resserré ou une annulation ne les lit
  jamais.

### 3. L'inconnu

| Ce qui manque | Même compte | Entre comptes, en démo | Entre comptes, en réel |
| --- | --- | --- | --- |
| Instrument du symbole demandé | refus | refus | refus |
| Instrument d'une position, ou d'un ordre en attente | refus | avertissement « inconnu » | refus |
| Positions d'un autre compte | sans objet | avertissement, inchangé | refus, inchangé |

- Un compte dont le symbole n'est pas déclaré ne peut donc pas ouvrir de position.
- Une déclaration retirée ou changée pendant qu'une position est ouverte rend son instrument inconnu : les entrées du
  compte sont refusées, les sorties restent libres.
- Une lecture absente des positions ou des ordres en attente est refusée par la règle de couverture, et par celle de la
  moyenne à la baisse pour les positions. La règle de l'instrument juge ce qui a été lu, même si l'autre lecture manque.

### 4. Préalables au trading simultané

- **La déclaration est un argument obligatoire du jugement des entrées.** Un service qui l'oublie échoue à sa
  construction. Il ne revient jamais à la comparaison par nom sans le dire.
  Les règles appelées seules gardent la comparaison par nom exact par défaut ; un essai refuse tout appelant du code
  qui ne transmettrait pas la déclaration.
- **La garde commune entre processus reste un préalable** à toute ouverture simultanée sur plusieurs comptes de démo
  XM. Elle n'existe pas encore et ce travail ne la remplace pas : deux services lancés séparément ne se verraient pas.
- D'ici là, **un seul compte de démo XM à la fois peut recevoir des ouvertures**. Le premier service XM ouvert aux
  entrées refusera son démarrage s'il en trouve deux dans sa configuration. Entre deux processus, le propriétaire tient
  lui-même cette règle.
- Observer plusieurs comptes reste permis.

### 5. Séparations conservées

- Les comptes simulés ne sont jamais comparés aux comptes XM : bases, provenances et déclarations différentes.
- Le compte réel du propriétaire n'est ni lu, ni déclaré, ni compté.
- Chaque expérience garde son capital et son budget de perte (ADR 0030) : comparer des expositions ne les mélange pas.

### 6. Livraison

1. **Première partie** : les déclarations, les règles comparées par instrument, l'avertissement nouveau entre comptes.
2. **Seconde partie** : le risque ouvert total par instrument. Il faut lire les caractéristiques et les coûts des
   autres comptes, ce qu'aucun service ne fait. L'affichage vient après.

## Tests

Première partie :

1. Achat `EURUSD` tenu, vente `EURUSD#` demandée, même compte, même instrument : refusée.
2. Même cas avec un ordre en attente au lieu d'une position : refusée.
3. Ajout sur `EURUSD#` à une position `EURUSD` perdante, même compte : refusé ; position gagnante : accepté.
4. Achat sur A et vente sur B, sous deux noms, même instrument : avertissement en démo ; refus sous la politique du
   réel.
5. Deux noms proches, déclarés comme deux instruments différents : aucun lien.
6. Deux noms proches, dont un non déclaré : inconnu, selon le tableau du § 3 ; jamais rapprochés par le nom.
7. Symbole demandé non déclaré pour ce compte : refus, même s'il l'est pour un autre compte.
8. Même nom MT5, instruments différents selon le compte : la déclaration du compte de la position l'emporte.
9. Moyenne à la baisse entre comptes : avertissement en démo, avec le motif écrit ; refus en réel.
10. Même intention sur `EURUSD`, puis sur `EURUSD#`, en moins de 30 secondes : la seconde est refusée comme double.
11. Entrée sans issue sur `EURUSD`, nouvelle entrée sur `EURUSD#`, même compte : refusée. Déjà vrai ; test de garde.
12. Déclaration retirée pendant qu'une position est ouverte : entrées refusées, fermeture acceptée.
13. Chaque session simulée déclarée ouvre encore une position ; un symbole non déclaré n'en ouvre aucune.
14. Jugement construit sans déclaration : échec à la construction.
15. Un même symbole pour deux instruments d'un compte : fichier refusé.

Seconde partie :

16. Risque total : somme de positions aux tailles de contrat différentes ; position sans stop donne « inconnu ».
17. Position d'un compte `sim-*` : jamais comptée avec un compte XM.

Avec le premier service XM ouvert aux entrées :

18. Deux comptes de démo ouverts aux entrées : démarrage refusé.

## Conséquences

- Aucun contrat figé, aucun schéma et aucune migration ne changent : les déclarations sont des configurations, et le
  contexte du Compliance Engine n'est pas un contrat figé. Le Risk Engine et ses plafonds ne changent pas.
- `config/compliance.yaml` ne change pas.
- Une décision de conformité porte deux contrôles de plus : l'instrument, et la moyenne à la baisse entre comptes.
- Sous un nom déclaré, aucune entrée acceptée aujourd'hui ne devient refusée. Un symbole **non déclaré** n'ouvre plus
  rien : l'or, par exemple, tant que son nom n'est pas constaté sur le compte.
- La liste des symboles permis par un mandat reste en noms MT5. La comparaison contrôlée exige des mandats identiques :
  un compte dont le symbole aurait un autre nom demanderait une décision à part.
- Tant qu'aucun service ne lit deux comptes, les avertissements entre comptes sont prouvés par des essais seulement.

## Limites

- **Deux jugements au même instant.** Chaque compte est jugé séparément. Deux entrées opposées, au même instant sur deux
  comptes, peuvent se croiser sans se voir. En démo, seul un avertissement est perdu. **Avant le réel**, il faudra un
  verrou commun ou une réservation en base.
- Un ordre en attente échappe à la moyenne à la baisse, dans un compte comme entre comptes : elle ne lit que les
  positions. Déjà vrai aujourd'hui.
- Une entrée sans issue, ou un ordre en attente, sur un autre compte n'est pas vu par les règles entre comptes. À
  ajouter avant le réel.
- Deux instruments liés, par exemple `fx:EUR/USD` et `fx:EUR/JPY`, restent deux instruments. Le risque par devise
  n'est pas traité ici.
- Une déclaration fausse fausse la règle. Elle est relue, puis confirmée par la machine à la première lecture du compte.

## Alternatives écartées

- **Rapprocher les noms par une règle d'écriture** : contraire à l'ADR 0035, et faux dès qu'un suffixe change le
  contrat.
- **Remplacer le nom MT5 par l'instrument partout** : un ordre part avec le nom exact du terminal, jamais avec un autre.
- **Exempter les comptes simulés** : la simulation ne prouverait plus la règle qui servira en démo.
- **Rendre la déclaration facultative dans le jugement** : un oubli de câblage ramènerait la comparaison par nom sans
  rien dire.
- **Attendre le passage au réel** : le propriétaire demande de corriger ces règles avant.
