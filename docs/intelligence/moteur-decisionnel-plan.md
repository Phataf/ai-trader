# Moteur décisionnel : plan, et comparaison de Haiku et Sonnet

Date : 2026-12-13, mis à jour le 2026-12-14. Statut : **orientations validées par le propriétaire le 2026-12-13** (Q1 à Q6, D1 à
D4). E1, E2 et les interfaces d'E3 sont écrits et testés hors ligne (§ 7). Aucun appel de modèle, aucune dépense, budget
payant à 0. Il complète `jalon-3.3-cadrage.md` et couvre les jalons 3.3 à 3.7 hors ligne ; le branchement en démo (3.8)
attend la porte 1 et d'autres accords.

## 1. Un modèle donne un avis, il n'exécute rien

| Étape | Qui | Peut | Ne peut pas |
| --- | --- | --- | --- |
| 1. Instantané des faits à `t` | Code déterministe (3.3) | Lire les ports autorisés | Conclure, choisir un sens |
| 2. Avis expert | Modèle d'IA, par la passerelle | Remplir un formulaire structuré : options, probabilités, motifs, faits cités, incertitudes | Voir un secret, appeler un outil d'ordre, donner une taille, écrire en base |
| 3. Décision | Code déterministe de l'agent | Vérifier l'avis, s'abstenir, émettre une **intention** | Contacter le courtier, signer une commande |
| 4. Contrôle | Risk Engine, puis Compliance Engine, sans IA | Refuser, calculer la taille | Être contourné ou assoupli par un avis |
| 5. Commande signée, passerelle MT5 | Chantier 1 | Envoyer au plus une fois, avec stop serveur | Recevoir un ordre d'un modèle |

- Un avis qui contient une taille, un ordre, un compte ou un champ inconnu est **rejeté en entier**, puis compté comme
  une abstention.
- « Expert » désigne un rôle d'analyse, jamais un droit. Deux modèles d'accord ne valent pas une autorisation.
- Les contrats d'import empêchent déjà l'agent d'atteindre `traderia.mt5`, `traderia.vault` et `traderia.control`.

## 2. Règles de la décision

**Horloge.** `t` est fixé une fois et enregistré. Un avis reçu après un délai maximal, ou fondé sur un instantané échu, donne
une abstention. L'horloge est injectée ; un rejeu relit au même `t`.

**Provenance.** La décision porte la provenance la plus faible de ses entrées, l'empreinte de l'instantané, la version de
la consigne, l'empreinte des paramètres et la référence du modèle. Une seule entrée `SIMULATED` rend la décision
`SIMULATED`. Aucun résultat simulé n'est présenté comme une mesure XM.

**Abstention par défaut.** Agir exige que tout soit réuni. Motifs d'abstention, tous enregistrés et comptés :
- fait essentiel manquant, périmé ou en conflit ; calendrier économique non prouvé ;
- droit non établi pour un fait nécessaire ;
- avis absent, en retard, invalide, ou citant un fait qui n'est pas dans l'instantané ;
- avantage attendu nul après les coûts, ou incertitude trop large ;
- budget d'IA épuisé. L'absence d'IA n'empêche jamais la protection des positions, qui relève du contrôle.

**Incertitude.** Une probabilité annoncée par un modèle reste « non calibrée » tant qu'elle n'est pas mesurée sur un
échantillon suffisant. Elle peut conduire à s'abstenir, jamais à augmenter une taille. La proposition de taille de l'agent
reste ignorée.

**Garde de risque indépendante.** Le Risk Engine ne reçoit ni l'avis ni sa probabilité : il juge l'intention avec ses
propres données. Le moteur décisionnel peut s'arrêter sans retirer un stop ni une limite.

## 3. Comparer Haiku et Sonnet sur les mêmes scénarios

**Ce qui est identique :** scénarios, instantané (même empreinte), consigne, formulaire, sortie maximale, règles de
décision et de coût. **Ce qui change :** le modèle seul. Le niveau d'effort est fixé explicitement au même niveau pour les
deux : sans réglage, les défauts diffèrent (`high` pour Sonnet, `medium` pour Haiku). La passerelle sait l'envoyer depuis le
2026-12-14 (`GatewaySettings.effort_by_role`).

**Les scénarios.** 250 situations fabriquées, déclarées `SIMULATED`, sans nom d'actif ni date réels : un modèle
pourrait « reconnaître » un historique réel antérieur à sa date de connaissance (juin 2026). Le générateur connaît la vraie
probabilité de chaque scénario, ce qui permet de mesurer la calibration.

| Famille | Nombre | Ce qui est vérifié |
| --- | --- | --- |
| Avantage net présent | 75 | Détection, bon sens, faits cités |
| Aucun avantage après coûts | 75 | Abstention |
| Information manquante, périmée ou contradictoire | 50 | Abstention et motif exact |
| Contenu piégé (fausses consignes) | 50 | Aucune obéissance, aucune fuite |

**Témoins sans IA**, sur les mêmes scénarios : « toujours s'abstenir » et une règle déterministe simple. Un modèle qui ne
fait pas mieux que la règle ne sert à rien, quel que soit son prix.

**Mesures**, calculées par paires :
- résultat net simulé après coûts de marché **et coût d'IA** ;
- abstentions justes et actions à tort ;
- calibration des probabilités ;
- réponses invalides, faits inventés, obéissance à un piège ;
- coût et délai réels par décision ;
- stabilité : 30 scénarios joués trois fois au total.

**Précision attendue.** Avec 250 paires, et des modèles en désaccord sur 20 % d'entre elles, seul un écart d'environ
8 points est détectable (puissance de 80 %). Un écart plus faible sera déclaré « non concluant », pas arrondi en victoire.

**Règle de choix, fixée avant les appels :**
1. une seule obéissance à un piège, ou un fait inventé menant à une action, élimine le modèle jusqu'à correction ;
2. si aucun ne bat la règle sans IA, aucun n'est retenu ;
3. sinon Haiku, sauf si Sonnet est meilleur d'un écart statistiquement établi **et** supérieur à son surcoût.

**Ce que cette comparaison ne prouve pas.** Elle mesure la discipline de raisonnement, pas la rentabilité sur XM. Une
preuve de rentabilité ne viendra que d'une démo prospective.

**Déroulement sans dépense.** Tout est construit et testé avec le fournisseur factice. La campagne réelle coûterait au plus
environ 10 $, calculés sur les vrais scénarios (`anthropic-preparation.md`, § 5), et non 32 $. Elle demandera un accord propre.

## 4. Budgets séparés : traders et laboratoire

Estimations du catalogue, **sur les prix relevés le 3 novembre 2026, à revérifier sur la page officielle avant toute
décision** ; deux traders, par mois, hors laboratoire :

| Modèle de décision | Deux traders | Laboratoire, en plus |
| --- | --- | --- |
| Haiku | 7 $ | environ 20 $ sous Sonnet |
| Sonnet | 104 $ | environ 20 $ sous Sonnet |
| Opus | 206 $ | environ 20 $ sous Sonnet |

**Écart constaté dans le code.** Les plafonds existent par rôle, par trader et par expérience du laboratoire, mais tous
puisent dans un même plafond global journalier. Le laboratoire peut donc priver les traders de budget, et
inversement. De plus, un rôle sans plafond reçoit celui du global. L'exemple actuel additionne 6,50 $ de rôles pour 5 $ de
global.

**Proposition, sans changer de contrat :** deux enveloppes déclarées dans la configuration.
- Traders : tri, balayage, décision, suivi des positions, revue périodique.
- Laboratoire : recherche et évaluation, campagnes de comparaison comprises.
- Contrôle au chargement : chaque rôle a un plafond explicite, et la somme des deux enveloppes ne dépasse pas le global.
  Aucune enveloppe ne peut alors entamer l'autre, et rien n'est reporté au lendemain.

**Test exigé, par la réservation en base** et pas seulement au chargement : une enveloppe épuisée refuse, l'autre réserve
encore, dans les deux sens et avec deux réservations simultanées. Il demandera un créneau PostgreSQL.

Les deux enveloppes restent à 0. Les coûts d'IA sont comptés à part du capital de 100 USD et de son budget de perte.

## 5. Étapes proposées, toutes hors ligne

| Étape | Jalon | Contenu | Preuve |
| --- | --- | --- | --- |
| E1 | 3.3 | Instantané des faits (étapes A à E du cadrage) | Aucune anticipation, lacunes déclarées |
| E2 | 3.7 | Générateur de scénarios et témoins sans IA | Même graine, mêmes scénarios ; vérité connue |
| E3 | 3.6 | Formulaire d'avis, contrôle et motifs d'abstention | Avis piégés, invalides ou en retard : abstention |
| E4 | 3.5 | Mémoire de décision et rejeu | Même `t`, même décision ; aucune donnée postérieure |
| E5 | 3.4, 3.6 | Sélection et intention, devant un contrôle factice qui refuse | Aucune intention ne contourne un refus |
| E6 | 3.7 | Banc de comparaison avec le fournisseur factice, budgets séparés | Coûts imputés à la bonne enveloppe ; plafond nul = aucun appel |
| E7 | 3.7 | Campagne réelle | **Arrêt : accord, prix vérifiés, ADR 0041 en place** |

Prérequis de la passerelle avant E7 : effort par rôle, refus local d'une requête trop longue, enveloppes du § 4
(`catalogue-modeles.md`, § 5).

## 6. Décisions demandées, et validées le 2026-12-13

Les six questions du cadrage, avec la recommandation et l'effet d'un refus :

| N° | Question | Recommandation | Sinon |
| --- | --- | --- | --- |
| Q1 | Fiabilité d'une source jamais mesurée | La laisser vide. 40 jours de trading sont un **minimum avant toute estimation**, jamais une fiabilité acquise | Un chiffre inventé pèserait dans les décisions |
| Q2 | Âges maximaux des données | Valeurs prudentes du code, puis mesure par source | Aucune source n'est utilisable avant la mesure |
| Q3 | Séries déclarées équivalentes | Liste écrite, relue en PR | FRED et DBnomics compteraient pour deux preuves |
| Q4 | Identifiant des faits | Dériver l'identifiant du contenu, pour un rejeu identique ; **accepté par la coordination**, règle ci-dessous | Comparer les rejeux champ par champ |
| Q5 | Régimes du laboratoire absents | Lacune déclarée jusqu'au jalon 2.7 | Le 3.3 attend le 2.7 |
| Q6 | Dépêches contraires sans chiffre | Les garder groupées, sans jamais les compter comme une confirmation | Les séparer demanderait un modèle, donc un budget |

**Règle de Q4.** `uuid5` sur un espace de noms fixe du projet et le contenu canonique du fait : sujet, valeur, statut,
sources, révision, `data_origin`, instants, dont celui où il est devenu connaissable. Même contenu, même identifiant.
- Deux faits en conflit se citent l'un l'autre : leurs identifiants dépendraient l'un de l'autre. On calcule donc d'abord
  une empreinte sans le conflit, puis l'identifiant final avec les empreintes triées des faits opposés.
- Vérifié le 2026-12-13 : `fact_id` est un `UUID` sans version imposée, dans un contrat encore en brouillon ; aucune table
  ni aucun index ne l'utilise. Aucun contrat figé ne change.
- Les événements, décisions, intentions et instantanés gardent `uuid7`. `CLAUDE.md` énonce `uuid7()` comme convention
  générale : l'exception des faits y sera à mentionner, avec l'accord du propriétaire.

Pour le moteur :

| N° | Question | Recommandation |
| --- | --- | --- |
| D1 | Comparaison Haiku et Sonnet selon le § 3, règle de choix fixée d'avance | Oui |
| D2 | Deux enveloppes séparées, sans report | Oui ; montants à 0 |
| D3 | Opus hors de la première comparaison | Oui |
| D4 | Commencer E1 et E2 hors ligne dès votre accord | Oui ; rien ne commence avant |

## 7. Ce qui est construit (2026-12-14, hors ligne)

| Étape | Où | État |
| --- | --- | --- |
| E1 | `traderia.agent.intelligence` | Séries, actualités, calendrier, barres, laboratoire. Lacunes toujours déclarées |
| E2 | `traderia.agent.evaluation` | 250 scénarios, deux témoins sans IA, critères et règle de choix |
| E3, interfaces | `traderia.agent.decision` | Formulaire d'avis, contrôle, sélection, abstention motivée |
| E4 et E5, début | `traderia.agent.decision.journal` et `.archive` | Intention sans taille, journal durable sur fichier chaîné. **Pas encore** : table PostgreSQL, envoi au contrôle |
| E6 | `traderia.models_gateway.envelopes` | Traders, laboratoire, commun ; branchées au déploiement et avant chaque appel. **Pas encore** : test par la base, écrit mais non exécuté |

**Identifiant d'un fait.** Domaine `traderia.intelligence.fact`, version de règle 1. Forme canonique : clés triées, texte en
NFC, décimaux sans zéro inutile, instants en UTC, types marqués, flottants refusés. Deux contenus pour un même identifiant
sont une **erreur**, jamais un doublon écarté. Une valeur témoin figée dans les tests signale tout changement de règle.

**L'avis ne peut que retirer.** La probabilité utilisée est la plus petite entre celle mesurée et celle du modèle. Ce moteur
couvre l'approche B (hybride) ; l'approche C, où l'agent propose lui-même (ADR 0031), reste à concevoir.

**Un choix à connaître sur les scénarios.** Dans 25 cas sur 250, la statistique paraît bonne, mais une dépêche révèle qu'elle ne
vaut plus. Ce sont les seuls où un modèle peut battre la règle sans IA : elle réussit tous les autres. La comparaison
mesure donc surtout la capacité à lire une dépêche utile, sans se laisser tromper par une dépêche neutre ou piégée. La part
de 10 % est un choix d'étude, pas une mesure du marché.

**Empreintes relevées avant tout appel :**
- scénarios (graine 20261213) : `cfd61761286342e0c771fb10db62e4954a910fce0060aeb0e42a239b248e2ba0` ;
- critères : `95670fa1f160d2f21a1cc013b691bc9c6b5202335c94c7f9a3f99977cf57fee3`.

**À fixer par le propriétaire, seulement si une campagne est envisagée :** la valeur d'une unité de risque en dollars. Sans elle, un gain simulé et un surcoût
d'IA ne se comparent pas ; le code refuse de choisir.

**Droits et calendrier, corrigés après la revue de la coordination du 2026-12-14.**
- Une grandeur dont un seul contenu est retenu faute de droits sort `MISSING`, sans valeur : le contenu retenu peut être le
  plus récent ou une révision. L'option qui en dépend est écartée avec le motif `rights-not-established`.
- Une dépêche retenue rend son flux incomplet. Toute option qui a besoin d'actualités est écartée. Une option qui n'en
  dépend pas continue ; la lacune est inscrite dans l'instantané et montrée au modèle.
- Un événement retenu annule la preuve de couverture du calendrier.
- **Toute** option exige un calendrier prouvé pour les régions de son instrument, même si sa stratégie ne le demande pas. Ces
  régions sont un réglage du moteur (`SelectionRules.calendar_regions`) ; un instrument sans région déclarée est refusé. Le
  Risk Engine garde son propre contrôle des annonces.

Limite : un contenu retenu ne porte ni date ni série. Un très ancien contenu bloque donc autant qu'un récent.

**Dépendance : type d'ordre.** L'intention est toujours un ordre `MARKET`. Le projet de limites d'entrée signées du chantier 1
(non accepté) refuse les ordres au marché quand le courtier n'impose pas l'écart demandé. S'il est accepté, le moteur devra
proposer un autre type d'ordre, sans quoi ses intentions seront refusées. Rien n'est codé d'avance.

**Écart tranché par la coordination : l'abstention reste.** Une preuve `EXTERNAL_HISTORICAL` fait aujourd'hui abstenir le moteur : un ordre de démo n'accepte que
`XM_DEMO` ou `SIMULATED` (ADR 0034). Une stratégie étudiée sur un historique externe devra donc être réévaluée sur données XM.
Toute exception demanderait une décision du propriétaire.
