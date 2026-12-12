# Fiches de droits des sources gratuites et proposition d'un premier essai borné (jalon 3.2, palier 0)

Date : 2026-12-08. Statut : **préparation. Aucun appel réel, aucun contact fournisseur, aucun droit accordé.** Les
fiches complètent le tableau de `validation-sources.md`. L'essai proposé en section 6 attend une autorisation
explicite du propriétaire, **source par source**, et, pour FRED, la clé saisie par le propriétaire dans le
coffre-fort.

Règles appliquées à chaque fiche :
- toute lecture de conditions d'utilisation ci-dessous est celle du chantier 3 : **interprétation à confirmer par le
  propriétaire**, jamais une conclusion juridique ; `licence_kind` est déclaratif et n'accorde aucun droit ;
- un droit sans preuve écrite vaut « non établi », donc refusé ;
- une preuve cite la page officielle, la date de lecture et le passage ; une page non lue est notée « à lire » ;
- les dates de publication déclarées par un fournisseur sont des affirmations (`PROVIDER_CLAIM`), jamais une preuve
  de disponibilité, sauf millésime officiel ;
- une source sans droits établis ne contribue à aucune décision (port `SourceReadPort`) et reste `CANDIDATE`
  (`config/sources/registry.example.yaml`).

## 1. SEC EDGAR, `sec-edgar` (données fondamentales)

| Rubrique | Contenu |
| --- | --- |
| Preuves lues | Page « Accessing EDGAR Data » de sec.gov, lue le 2026-12-08 par le chantier 3 (interprétation à confirmer par le propriétaire) : la page décrit un accès programmatique limité à 10 requêtes par seconde, avec un User-Agent déclarant un contact, et sans exploration du site. |
| Droits | Tous **non établis** tant que le propriétaire n'a pas confirmé sa lecture : collecte automatisée comprise. Aucun passage lu ne traite de la conservation, de la transformation, de l'affichage, de l'IA, de l'usage algorithmique, de la décision de trading ni de l'apprentissage. |
| Coût | Gratuit, sans clé. `billing = FREE`, coût 0. |
| Horodatage | `filed` (date de dépôt) déclaré ; disponibilité retenue : dépôt majoré à 22 h, heure de New York (`edgar_known_by`, `PROVIDER_CLAIM`). Amendements (10-K/A) : nouveaux contenus, jamais un écrasement. |
| Limitations | Contact du User-Agent : donnée personnelle fournie par le propriétaire, jamais dans le dépôt. Noms des champs JSON : hypothèses (`HYPOTHESIS_*`). |
| Couverture | Sociétés déposant à la SEC (actions américaines). Utile aux CFD sur actions et indices américains ; sans intérêt direct pour le forex. |

## 2. CFTC Commitments of Traders, `cftc-cot` (positionnement)

| Rubrique | Contenu |
| --- | --- |
| Preuves lues | Portail publicreporting.cftc.gov parcouru (navigation seule) ; champs du jeu `6dca-aqww` et conditions **à lire**. |
| Droits | Tous **non établis**. Données publiques d'une agence fédérale, mais sans conditions lues aucun droit n'est retenu. |
| Coût | Gratuit, sans clé. |
| Horodatage | Positions au mardi (`as_of`) ; publication annoncée le vendredi à 15 h 30, heure de New York (`cot_scheduled_release`, `PROVIDER_CLAIM`) ; les jours fériés la décalent. Rythme annoncé de deux publications par semaine à vérifier. |
| Limitations | Noms des 8 champs utilisés : hypothèses. Codes de marché validés avant toute requête (aucune injection dans `$where`). |
| Couverture | Contrats à terme américains : devises, indices, matières premières, taux. Utile au forex majeur, à l'or, au pétrole et aux indices, en positionnement hebdomadaire seulement. |

## 3. FRED / ALFRED, `fred` (macroéconomie)

| Rubrique | Contenu |
| --- | --- |
| Preuves lues | « FRED API Terms of Use » et documentation `series/observations`, `realtime_period`, lues le 2026-12-08 par le chantier 3 (interprétation à confirmer par le propriétaire) : les conditions demandent un usage raisonnable de la bande passante et une attribution, et renvoient certaines séries aux droits de leurs producteurs. |
| Droits | Tous **non établis** tant que le propriétaire n'a pas confirmé sa lecture, collecte automatisée comprise ; série par série pour les séries de tiers. |
| Coût | Gratuit, **clé obligatoire** (32 caractères) saisie par le propriétaire dans le coffre-fort sous `sources.fred`. |
| Horodatage | **Millésimes officiels** (ALFRED) : la valeur connue à chaque date (`OFFICIAL_VINTAGE`, confirmatoire) ; disponibilité retenue : fin du jour du millésime, heure de New York (`vintage_known_by`). |
| Limitations | Aucun quota chiffré publié : 60 s minimum entre requêtes et 50 par jour proposés. Marqueur de valeur manquante « . » : hypothèse. |
| Couverture | Séries américaines surtout (emploi, inflation, taux, activité), quelques séries internationales. Utile au dollar, aux indices américains et à l'or. |

## 4. DBnomics, `dbnomics` (macroéconomie agrégée)

| Rubrique | Contenu |
| --- | --- |
| Preuves lues | **Aucune** : la page de documentation de l'API est restée vide à la lecture. Licence de chaque producteur (FMI, OCDE, Eurostat, BCE…) **à lire**, producteur par producteur. |
| Droits | Tous **non établis**. |
| Coût | Gratuit, sans clé. |
| Horodatage | Pas de millésimes : instant d'indexation déclaré (`PROVIDER_CLAIM`, non confirmatoire). Inutilisable pour un rejeu sans biais d'anticipation tant que la date de publication réelle n'est pas prouvée. |
| Limitations | Forme de la réponse et marqueur « NA » : hypothèses. Quotas inconnus. |
| Couverture | Économies hors États-Unis (zone euro, Royaume-Uni, Japon, émergents) : complément de FRED pour l'euro, la livre, le yen. Secours de `fred` pour le type `MACRO`. |

## 5. Flux RSS officiels, `ecb-press-rss` (communiqués)

| Rubrique | Contenu |
| --- | --- |
| Preuves lues | Avis juridique et droits d'auteur de la BCE **à lire** ; flux exact **à choisir** par le propriétaire. Les autres banques centrales (Fed, BoE, BoJ) suivront la même fiche, flux par flux. |
| Droits | Tous **non établis**. |
| Coût | Gratuit, sans clé. |
| Horodatage | Collecte en direct seulement : disponibilité = instant de collecte (`OBSERVED_FETCH`). `pubDate` déclaré, non fiable. Pas d'historique fiable. |
| Limitations | UTF-8 seulement ; DOCTYPE et ENTITY refusés ; liens jamais suivis ; texte balisé comme donnée non fiable avant tout modèle. |
| Couverture | Décisions et discours de politique monétaire : l'euro et les indices européens. Reste un `SourceItem` (`OFFICIAL`), sans normalisation chiffrée. |

## 6. Proposition d'un premier essai borné (à autoriser séparément, source par source)

Rien ne part avant l'autorisation écrite du propriétaire pour **la** source concernée. Une autorisation ne vaut que
pour l'essai décrit, une fois.

Conditions communes :
1. Le propriétaire lit la page des conditions nommée dans la fiche et confirme, par écrit, les droits qu'il retient
   (collecte et conservation au minimum ; aucun droit de décision n'est demandé pour l'essai).
2. Exécution depuis le poste du propriétaire, hors CI, par une commande dédiée qui fait **une seule requête**, sans
   boucle ni reprise automatique, avec le client borné de l'adaptateur (aucune redirection, réponse plafonnée à 8 Mo).
3. Les contenus vont dans une quarantaine **en mémoire** ou un fichier local de l'essai, jamais dans une base
   persistante (la migration de quarantaine n'est pas encore écrite).
4. Le résultat compare la réponse aux hypothèses nommées (`HYPOTHESIS_*`) ; tout écart corrige l'adaptateur et ses
   fixtures avant toute autre requête. Le compte rendu va dans `validation-sources.md` : date, requête (sans clé ni
   contact), statut HTTP, taille, hypothèses confirmées ou infirmées.
5. Aucun contenu de l'essai ne sert à une décision ni n'est transmis à un modèle d'IA.

| Ordre | Source | Requête unique proposée | Prérequis du propriétaire | Ce que l'essai vérifie |
| --- | --- | --- | --- | --- |
| 1 | SEC EDGAR | `companyconcept` d'une société et d'un concept (par exemple Apple, `us-gaap/Revenues`) | Contact du User-Agent fourni au lancement, jamais écrit dans le dépôt | Noms des champs, unités, `filed`, amendements |
| 2 | CFTC COT | Jeu `6dca-aqww`, un code de marché (par exemple l'euro), les 4 dernières semaines | Aucun | Noms des 8 champs, `as_of`, jour de publication |
| 3 | FRED / ALFRED | Une série (par exemple `CPIAUCSL`) à un jour interrogé, `realtime_start = realtime_end` | Clé saisie par lui-même : `traderia vault set sources.fred` | Marqueur « . », millésimes, absence de lookahead |
| 4 | DBnomics | Une série d'un producteur dont la licence est lue (par exemple Eurostat) | Licence du producteur lue | Forme de la réponse, marqueur « NA », date d'indexation |
| 5 | RSS officiel | Un flux choisi par le propriétaire | Choix du flux | RSS 2.0, UTF-8, `pubDate` avec fuseau |

Ce qui reste fermé, même après un essai réussi : le passage de la source à `ACTIVE` (décision séparée, avec les
droits prouvés et le contrôle `traderia sources check` sans refus), toute collecte récurrente, toute contribution à une
décision de trading.
