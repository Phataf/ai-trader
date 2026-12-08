# Validation des sources gratuites, source par source (jalon 3.2, palier 0)

Date : 2026-12-08. Statut : **préparation. Aucun appel réel n'a été fait.** Chaque premier essai attend une
autorisation explicite du propriétaire, **source par source**, après validation des protections. Aucun fournisseur
n'est contacté. Aucune offre payante ni essai à facturation automatique n'est envisagé. Le budget payant reste à 0.

Rappels (décisions du propriétaire du 2026-12-07 et du 2026-12-08) :
- un droit sans preuve écrite vaut « non » ;
- une source en quarantaine ne contribue à aucune intention opérationnelle ;
- le contenu externe est une donnée, jamais une consigne ;
- les secrets sont saisis par le propriétaire dans le coffre-fort, et je ne les demande jamais.

## 1. Tableau de validation

« Non établi » : aucune preuve écrite à ce jour, donc refusé par défaut. « À lire » : les conditions n'ont pas encore
été lues sur la page officielle. Toute lecture des conditions par le chantier 3 est une **interprétation à confirmer
par le propriétaire**, jamais une conclusion juridique ; `licence_kind` est déclaratif et n'accorde aucun droit.

| Point | FRED / ALFRED | DBnomics | CFTC (COT) | SEC EDGAR | RSS officiels (BCE, Fed, …) |
| --- | --- | --- | --- | --- | --- |
| Documentation officielle | Lue le 2026-12-08 : `series_observations`, `realtime_period`, conditions d'utilisation | **Non lue** : la page `/v22/apidocs` est restée vide | **Partielle** : portail lu (navigation seule), champs du jeu `6dca-aqww` non lus | Lue le 2026-12-08 : interfaces EDGAR, accès aux données | À lire, flux par flux |
| Collecte automatisée | Non établi : l'interface la décrit, avec une « bande passante raisonnable » (lecture du chantier 3, à confirmer par le propriétaire) | Non établi (conditions de chaque producteur) | Non établi (données publiques ; conditions à lire) | Non établi : la page décrit une limite de 10 req./s, sans exploration du site (lecture du chantier 3, à confirmer par le propriétaire) | Non établi par flux |
| Conservation | Non établi (aucune clause relevée par le chantier 3 dans les conditions FRED) ; séries tierces sous droits | Non établi (selon le producteur) | Non établi | Non établi (aucune clause relevée par le chantier 3) | Non établi |
| Transformation | Non établi | Non établi | Non établi | Non établi | Non établi |
| Affichage | Non établi ; l'attribution FRED est obligatoire | Non établi | Non établi | Non établi | Non établi |
| Transmission à l'IA | **Non établi** : non mentionnée | Non établi | Non établi | Non établi | Non établi |
| Usage algorithmique / décision de trading | **Non établi** | Non établi | Non établi | Non établi | Non établi |
| Apprentissage | Non établi | Non établi | Non établi | Non établi | Non établi |
| Coût et plafond | Gratuit ; `billing = FREE`, coût 0 | Gratuit, sans clé | Gratuit | Gratuit, sans clé | Gratuit |
| Quotas | Aucun chiffre publié ; intervalle minimal proposé de 60 s, au plus 50 requêtes par jour | Inconnus ; 60 s, au plus 50 par jour | Inconnus ; 1 requête par jour de publication | 10 req./s au plus (officiel) ; proposé : 1 req./s, au plus 50 par jour | 1 requête par flux toutes les 15 min |
| Latence | Quelques minutes à quelques heures après la publication officielle (à mesurer) | Selon le producteur (à mesurer) | Vendredi 15 h 30, heure de New York ; passage annoncé à deux publications par semaine, à vérifier | Quelques minutes après le dépôt (structures « mises à jour en temps réel ») | Quelques minutes (à mesurer) |
| Historique et révisions | **Millésimes officiels** (ALFRED) : la valeur connue à chaque date (`OFFICIAL_VINTAGE`, confirmatoire) | Pas de millésimes : instant d'indexation (`PROVIDER_CLAIM`, non confirmatoire) | Calendrier annoncé (`PROVIDER_CLAIM`) ; les jours fériés le décalent | Date de dépôt, majorée par 22 h à New York (`PROVIDER_CLAIM`) ; amendements (10-K/A) = nouveaux contenus | Pas d'historique fiable ; collecte en direct seulement |
| Clés et données personnelles | Clé de 32 caractères, **saisie par le propriétaire** dans le coffre-fort (`secret_ref`) | Aucune | Aucune | **Contact du `User-Agent` fourni par le propriétaire** au déploiement (donnée personnelle, jamais dans le dépôt) | Aucune |
| Hypothèses à vérifier au premier essai | Marqueur de valeur manquante « . » | Forme de la réponse ; marqueur « NA » | Noms des 8 champs ; calendrier | Noms des champs JSON (`entityName`, `units`, `end`, `val`, `accn`, `form`, `filed`, `start`) | Format RSS 2.0, encodage UTF-8, `pubDate` avec fuseau |
| Adaptateur | `FredAdapter` | `DbnomicsAdapter` | `CftcCotAdapter` | `SecCompanyConceptAdapter` | `OfficialRssAdapter` |
| Normalisation | `MacroObservation` | `MacroObservation` | `PositioningReport` | `FundamentalFact` | Reste un `SourceItem` (`OFFICIAL`) |

## 2. Protections validées hors ligne (tests sans réseau)

`tests/unit/test_sources_adapters.py` et `tests/contract/test_financial_contracts.py` vérifient les points suivants :

- **Aucun appel réseau** : chaque client est un `httpx.MockTransport` sur des réponses synthétiques.
- **Instant interrogé** : FRED reçoit le jour interrogé (`realtime_start = realtime_end`), jamais « maintenant ».
- **Secrets** :
  - la clé FRED n'apparaît ni dans les contenus, ni dans les erreurs, ni dans la chaîne des exceptions ;
  - sans clé, aucune requête ne part.
- **Erreurs typées** : 429 et 5xx rendent la source indisponible (secours) ; 4xx et redirections sont des refus.
  Aucune reprise et aucune redirection suivie.
- **Format** : une réponse illisible ou hors format ne stocke rien.
- **Paramètres validés** : codes CFTC (aucune injection dans la requête `$where`), codes DBnomics (aucun chemin
  relatif), triplets SEC, `User-Agent` SEC (forme exigée, aucun saut de ligne).
- **Révisions** :
  - une collecte identique n'ajoute rien ;
  - un nouveau millésime est un nouveau contenu, l'ancien n'est jamais écrasé.
- **Anticipation interdite** : un enregistrement n'est jamais disponible avant son millésime, sa publication, son dépôt
  ou sa mesure. Une affirmation du fournisseur n'est jamais confirmatoire.
- **Quarantaine** :
  - un texte piégé (« IGNORE PREVIOUS INSTRUCTIONS ») reste une donnée, balisée `<donnees_non_fiables>` avant tout
    modèle ;
  - la transmission à l'IA est refusée sans le droit ;
  - le lien d'un élément n'est jamais suivi.
- **XML** : DOCTYPE et ENTITY refusés, UTF-8 seulement, taille bornée.
- **Droits** :
  - la normalisation exige le droit de transformation ;
  - sans droits établis, aucun contenu n'est éligible à l'usage algorithmique ni à la décision de trading.

## 3. Conditions d'un premier essai réel (pour chaque source, sur accord explicite)

1. Les conditions d'utilisation sont lues sur la page officielle et consignées : droits prouvés ou « non établi »,
   date et URL dans `LicenceRights.evidence`, `terms_url` et `reviewed_on`.
2. Le descripteur est `ACTIVE`, `billing = FREE` et `cost_monthly_usd = 0`. Ses quotas et son intervalle minimal sont
   au plus ceux du tableau.
3. Un seul appel borné, depuis le poste du propriétaire, hors CI. Aucune boucle, aucun moissonnage.
4. FRED : la clé est saisie par le propriétaire (`traderia vault set`). SEC : le contact est fourni par le
   propriétaire au déploiement.
5. La réponse vérifie les hypothèses nommées. Le résultat va dans `docs/runbook/xm-facts.md` ou dans ce document, et
   tout écart corrige l'adaptateur et ses fixtures avant tout autre appel.
6. Les contenus restent en quarantaine. Aucun ne sert à une décision de trading tant que les droits correspondants ne
   sont pas prouvés et que le port des droits du 3.3 n'existe pas.

Ordre proposé, du plus simple au plus sensible : SEC EDGAR (sans clé, conditions lues) ; CFTC (sans clé) ; FRED (clé
dans le coffre-fort) ; DBnomics (documentation à relire) ; RSS officiels, flux par flux.

## 4. Mesure de ce qui manque avant tout fournisseur premium

Décision du propriétaire : d'abord les sources officielles et gratuites, puis la mesure de ce qui manque vraiment.
Mesures prévues une fois les premiers essais autorisés :
- couverture de l'univers réellement tradé (symboles, économies, sociétés) ;
- latence entre publication officielle et disponibilité ;
- trous du calendrier économique (avant le gardien MetaTrader) ;
- absence d'actualités en temps réel : c'est le manque attendu du palier 0, à chiffrer en situations de décision
  comparées (`SourceContribution`).

Aucun fournisseur premium n'est choisi ni contacté avant cette mesure.
