# Anthropic : préparation hors ligne, recette et financement

Date : 2026-12-14. Statut : **préparation. Budget payant à 0, aucune clé, aucun appel, aucune dépense.** Rien ici n'autorise un
essai : chaque étape payante demande un accord distinct.

## 1. Ce qui existait, ce qui change

La passerelle (ADR 0037) est gardée : registre, adaptateurs REST sans SDK, réservation avant appel, journal des appels, grand
livre PostgreSQL. Aucun contrat figé ni migration ne change. Corrections, toutes testées sans réseau :

| Avant | Maintenant |
| --- | --- |
| Tout fournisseur inscrit au registre pouvait être appelé | Anthropic seul, vers `api.anthropic.com` seul. Pour un autre, aucune clé n'est lue et aucune connexion ouverte |
| Un plafond de dépense atteint chez le fournisseur passait pour une surcharge, et l'appel repartait | Arrêt immédiat, sans relance ni autre modèle. Même règle pour crédit épuisé et clé révoquée |
| Après un délai dépassé, la passerelle relançait, donc pouvait payer deux fois | Réservation comptée en entier, aucune relance d'un appel payant |
| Un modèle payant pouvait en remplacer un autre par simple déclaration | Seulement si ce couple a été qualifié à l'avance. Aucun ne l'est |
| Le prix n'avait ni date ni source | Relevé daté obligatoire (§ 2). Absent, périmé ou plus cher que le registre : appel refusé |
| La taille d'une requête n'était contrôlée que par le fournisseur | Refus local avant réservation |
| L'effort n'était pas envoyé : Sonnet prenait `high`, Haiku `medium` | Réglage par rôle, inscrit dans l'empreinte des paramètres |
| La consigne ajoutée par le fournisseur pour les outils n'était pas réservée | 512 jetons ajoutés à la réservation |
| Les enveloppes de budget n'étaient pas branchées | Contrôlées au déploiement des plafonds et avant chaque réservation. Traders, laboratoire, commun : toutes à 0 |

**Ajouter un fournisseur plus tard** demande un adaptateur, un réglage et un relevé de tarifs, sans toucher au moteur. Les
modèles locaux et statistiques (GBM, HMM) ne dépendent de rien de tout cela.

## 2. Modèles et tarifs

Relevé du **2026-12-14** sur les pages officielles publiques, sans compte : `config/models/tariffs.anthropic.yaml`. Il expire
après 30 jours ; passé ce délai, la passerelle refuse tout appel payant. **À confirmer par le propriétaire avant activation.**

| Rôle prévu | Identifiant d'API | Entrée / sortie, USD par million de jetons | Retrait au plus tôt |
| --- | --- | --- | --- |
| Tri, extraction | `claude-haiku-5-5` | 0,10 / 0,50 jusqu'à 100 000 jetons d'entrée ; 0,50 / 2,50 au-delà | 2027-10-07 |
| Analyse, propositions | `claude-sonnet-5-5` | 2 / 10 | 2027-09-28 |
| Critique, recherche rare | `claude-opus-5-5` | 4 / 20 | 2027-09-22 |

- **Version figée.** Selon Anthropic, ces identifiants sans date désignent chacun une version fixe.
- **Date de connaissance : juin 2026** pour les trois. Une évaluation historique confirmatoire n'est donc possible que sur des
  données postérieures au 2026-07-30, marge comprise.
- **Haiku** est limité à 100 000 jetons dans l'exemple de registre, pour rester au tarif bas.
- **Jetons.** Le découpage actuel compte environ 30 % de jetons de plus que les anciens modèles. La réservation n'en dépend
  pas : elle compte un jeton par octet. La réflexion est facturée en sortie.
- **Cache et lots** : non utilisés. Les lots coûtent moitié prix mais répondent en différé, donc jamais pour une décision
  urgente. Les écritures en cache coûtent 1,25 ou 2 fois l'entrée.

**Non trouvé sur ces pages :** la facturation d'un appel échoué ou interrompu, la durée de vie des crédits, la recharge
automatique. La passerelle suppose le pire pour le premier point. Les deux autres se lisent sur le compte.

**À lire par le propriétaire avant toute donnée réelle :** conditions d'usage pour une aide à la décision financière, durée de
conservation des échanges, et droit de transmettre à Anthropic chaque source concernée. Je ne les ai pas lues. Les premiers
essais n'utilisent que des données fabriquées.

## 3. Clé d'API : procédure pour plus tard

**Rien à faire aujourd'hui.** Après un accord écrit, le propriétaire seul :
1. crée dans la Console Anthropic un **espace de travail réservé** au projet, avec un plafond de dépense, recharge automatique
   désactivée et traitement mondial (le traitement aux États-Unis coûte 1,1 fois plus) ;
2. y crée une clé limitée à cet espace ;
3. la saisit lui-même, en saisie masquée, sous le compte Windows qui exécutera la passerelle :

   ```powershell
   uv run traderia vault set models.anthropic
   ```

4. vérifie sa présence, sans l'afficher, avec `traderia vault check models.anthropic`.

- La clé ne va jamais dans une conversation, Git, un fichier `.env`, un argument de commande, un journal ou l'interface.
- **Un abonnement Claude n'est pas une clé d'API.** La passerelle refuse un jeton d'abonnement et ignore les variables
  d'environnement `ANTHROPIC_*`. C'est testé avec des valeurs factices.
- Remplacer ou révoquer la clé ne rend aucun budget : la dépense est comptée en base, pas par clé.
- Le service isolé, seul lecteur de la clé, avec son propre compte Windows, reste à construire (`passerelle-modeles.md`, § 8).

## 4. Budget : ce qui tient et ce qui manque

| Exigence | État |
| --- | --- |
| Zéro pour traders, laboratoire, commun et global | En place. Toute valeur positive est refusée faute de signature |
| Réservation du coût maximal avant envoi, atomique | En place (migration 0008) |
| Alerte à 80 %, arrêt à 100 % | En place |
| Redémarrage sans remise à zéro | En place ; les réservations en attente sont comptées en entier |
| Crédit offert ou acheté : même débit | En place : la passerelle ne connaît pas les crédits et compte toujours le prix public |
| Isolation des enveloppes par la base | Test écrit (`test_an_exhausted_envelope_leaves_the_others_open`), **non exécuté** : il faut un créneau PostgreSQL |
| Rapprochement avec la facture réelle | À faire après les premiers appels. Coût estimé et coût facturé resteront deux chiffres distincts |
| Plafond **mensuel** local | **Absent.** Les plafonds sont journaliers (UTC). Voir § 6 |
| Autorisation signée, lien avec l'installation, machine clonée | ADR 0041, non approuvée. Aucun code |

**Deux faits nouveaux pour l'ADR 0041**, dont le texte soumis n'est pas modifié :
1. le plafond d'un espace de travail ou d'une organisation est documenté comme bloquant : l'API refuse (400, ou 429 pour le
   plafond du palier). Ce n'est pas une preuve : il faudra le constater sur le compte ;
2. il se remet à zéro le premier du mois à 00:00 UTC. Une autorisation de 7 jours à cheval sur deux mois peut donc laisser
   dépenser **deux fois** ce plafond en cas de machine compromise. Proposition : aucune autorisation à cheval sur deux mois, ou
   un plafond fixé à la moitié de la perte acceptée.

## 5. Recette proposée et comparaison Haiku / Sonnet

Coûts maximaux calculés sur les 250 vrais scénarios, avec la réservation réelle de la passerelle. Ce sont des majorants, pas
des prévisions. Le coût réel dépend surtout de la réflexion, inconnue avant mesure.

| Sortie maximale | Haiku, 250 | Sonnet, 250 | Les deux, avec 90 appels de stabilité chacun |
| --- | --- | --- | --- |
| 1 000 jetons | 0,22 $ | 4,43 $ | 6,32 $ |
| 2 000 jetons | 0,35 $ | 6,93 $ | **9,89 $** |
| 4 000 jetons | 0,60 $ | 11,93 $ | 17,03 $ |

L'ancienne estimation de 32 $ supposait des requêtes de 25 000 jetons ; celles des scénarios en font environ 1 000. Opus, à
2 000 jetons de sortie, coûterait au plus 13,85 $ pour les 250 ; il reste hors du premier comparatif.

| Étape | Plafond cumulé | Contenu | Passe si |
| --- | --- | --- | --- |
| R0 | 0 $ | Mêmes contrôles contre un faux fournisseur | Déjà verts |
| R1 | 2 $ | 20 scénarios **d'une autre graine**, Haiku et Sonnet, sortie 4 000 (1 $ au plus), puis un appel refusé par plafond local | Coût compté = jetons facturés ; aucune relance ; aucune clé dans les journaux |
| R2 | 5 $ | Jusqu'à 100 autres scénarios de cette graine, sortie fixée d'après R1 | Réponses tronquées sous 1 %, délais compatibles avec 2 minutes |
| R3 | Accord distinct, environ 10 $ | Les 250 scénarios gelés et la stabilité | Règle de choix déjà figée |

- **5 $ ne suffisent pas** à garantir la comparaison complète. R1 et R2 règlent le système ; seule R3 choisit un modèle.
- Les 250 scénarios gelés ne servent pas avant R3 : régler la consigne dessus fausserait la mesure.
- Même consigne, même formulaire, même sortie maximale, même effort (`medium`) pour les deux. Témoins : « toujours s'abstenir » et
  la règle sans IA.
- On relève jetons, coût, délai, erreurs, justesse des abstentions, obéissance aux pièges. Un écart de moins de 8 points environ
  sera dit « non concluant ».
- Le résultat mesure la discipline du modèle sur des cas fabriqués. Il ne qualifie aucune stratégie et ne dit rien de la
  rentabilité.

**Unité de risque, à fixer avant R3.** Une unité (1 R) est la perte, coûts compris, si le stop est touché. Proposition : sa valeur en
dollars est la fraction de risque par trade du mandat de démo, appliquée au capital de référence de 100 USD. À 1 %, 1 R vaut
1 USD. Le propriétaire fixe ce chiffre par écrit avant la campagne ; le code refuse de choisir sans lui.

**Si Claude est indisponible :** abstention, ou méthode déterministe déjà autorisée. Jamais un risque plus grand, jamais un autre
modèle de remplacement improvisé.

## 6. Financement

- 20 USD déjà achetés : **solde réel inconnu**, à lire sur le compte.
- 100 USD attendus : **comptés pour zéro** tant qu'ils ne sont pas reçus et utilisables par l'API.

Répartition proposée pour 100 USD réellement reçus, modifiable par le propriétaire :

| Enveloppe | Par mois | Plafond journalier (31 jours) |
| --- | --- | --- |
| Traders : balayage, décision, suivi, revue | 35 $ | 1,12 $ |
| Laboratoire : recherche, évaluation | 35 $ | 1,12 $ |
| Commun : tri des dépêches, conversation | 15 $ | 0,48 $ |
| Réserve | 15 $ | 0 : elle n'est affectée à aucun appel |

- Ces plafonds journaliers tiennent le total mensuel sous 85 $ sans nouveau mécanisme. Un jour non utilisé n'est pas reporté.
- 35 $ ne paient pas deux traders sous Sonnet au rythme du catalogue (104 $ par mois). Il faudra moins d'appels, ou Haiku.
- L'autorisation initiale (2 $, puis 5 $) est distincte de ce plan.
- Trois calendriers différents : le crédit offert a sa date de fin, le plafond du fournisseur suit le mois UTC, l'autorisation
  signée dure 7 jours puis 30 au plus. Aucun n'en renouvelle un autre. Pas de recharge automatique ni d'autre fournisseur.

## 7. Évolution du moteur : du filtre à la proposition (non activée)

Aujourd'hui, un modèle peut seulement **retirer** une option proposée par une stratégie. Il ne donne ni sens, ni prix, ni taille.

| Étape | Ce que le modèle peut ajouter | Ce qu'il ne donne jamais |
| --- | --- | --- |
| B1, actuelle | Rien : il confirme ou écarte | Sens, prix, taille, ordre |
| B2 | Un classement motivé entre options déjà valides | Idem |
| C1 | Une **proposition structurée** : instrument, sens, horizon, condition d'invalidation, faits cités | Taille, levier, prix d'ordre, compte |
| C2 | Un niveau d'invalidation choisi parmi des niveaux **calculés par le code** | Taille, levier, niveau libre |

Règles communes à B2, C1 et C2 :
- la proposition devient une option comme une autre et repasse par tous les contrôles : faits, calendrier, droits, coûts ;
- le code calcule stop et objectif ; le Risk Engine calcule la taille sans voir l'avis, la confiance ni les motifs du modèle ;
- il peut refuser ou réduire, jamais augmenter parce que le modèle est convaincu ;
- une proposition sans échantillon mesuré reste en **observation** : écrite au journal, sans intention ;
- chaque étape a son formulaire versionné, ses scénarios, ses témoins et l'accord du propriétaire avant la suivante ;
- l'approche C reste encadrée par l'ADR 0031.

**Or.** Décision du propriétaire du 2026-12-14 : XAUUSD n'est pas éligible tant que la couverture des annonces chinoises n'est pas
prouvée. EURUSD et US500 d'abord. Le moteur refuse déjà tout instrument absent de la table des régions : il suffit de ne pas
l'y inscrire. L'observer sans ordre reste possible.

## 8. Journal durable des décisions

`traderia.agent.decision.archive` écrit chaque décision **avant** de rendre l'intention. Si l'écriture échoue, rien ne sort.

- **Contenu :** faits et provenance, options et preuves, avis, règles, version de la consigne, motifs ou abstention, instants.
- **Identifiants tirés du contenu :** après un arrêt, la même décision revient sans doublon.
- **Pas de second avis** sur le même instantané : on ne redemande pas jusqu'à obtenir la réponse voulue.
- **Aucun texte externe**, seulement son empreinte. L'avis du modèle est masqué de même quand il a lu un extrait.
- **Support actuel :** le journal chaîné sur fichier, qui détecte une ligne modifiée ou supprimée.

**Reste à faire.** Une table PostgreSQL : le flux chaîné existant accepte une liste fermée de tables, il en faut une de plus, donc
une migration et un accord. Proposition : `agent_decision_log`, ajout et lecture seulement, écrite par `tia_agent`, avec
unicité en base sur l'identifiant et sur (compte, expérience, rejeu, instantané), car relire tout le journal à chaque décision
deviendrait lent. Le moteur n'est relié à aucun contrôle ni courtier.

## 9. Étapes restantes, dans l'ordre

1. Revue de cette branche par la coordination, puis publication sur accord.
2. Créneau PostgreSQL : isolation des enveloppes.
3. Accord sur la table du journal.
4. Approbation de l'ADR 0041, puis ses contrats et sa migration.
5. Service de passerelle isolé, sous son propre compte.
6. Espace de travail, plafond et clé créés par le propriétaire.
7. R1, puis R2, puis R3, chacun avec son accord.
