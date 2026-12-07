# Jalon 3.2 — Cadrage : sources d'information financière et gestionnaire de sources

Date : 2026-12-07. Statut : **validé par le propriétaire le 2026-12-07** (réponses en section 10) ; gel des contrats
`sources` après revue de la coordination.
Branche : `lot3/jalon-3.2`, partie de `main` `c24b6ea` (après la fusion de la PR #19).

## 1. Compréhension

- Le 3.2 fige les contrats `sources` (ADR à rédiger) et livre `traderia.sources`. Chaque fournisseur y est un adaptateur
  déclaré, dont les droits sont vérifiés avec preuve. Tout contenu y est en quarantaine, marqué `untrusted`.
- Les budgets d'abonnement et de consommation alertent à 80 % et coupent à 100 %. Une source de secours est prévue par
  type de donnée.
- Le cadre de mesure d'apport travaille sur 40 jours de trading.
- Couverture : actualités, calendriers économiques, données macroéconomiques et fondamentales, sentiment quand il est
  utile. La normalisation, la déduplication, les révisions, la provenance, les contradictions et la fraîcheur sont
  traitées **dans le gestionnaire**, pas dans l'agent.
- Tant que tu n'autorises pas d'accès réel, tout fonctionne avec des **fournisseurs factices**. Ni appel payant, ni
  abonnement, ni appel réseau en CI.
- Le comparatif ci-dessous sert à décider des abonnements. Les prix y sont **relevés le 2026-12-07, souvent sur des
  pages secondaires qui se contredisent**, et restent à vérifier sur la page officielle avant toute souscription.
- Décisions maintenues :
  - option C : visibilité à `t` = `recorded_at <= t` et `usable_at(t)`, plus `visible_from <= t` avec la 0006 ;
  - enregistrement de l'instant `t` réellement interrogé ;
  - migration 0005 coordonnée avec la session principale (proposition envoyée,
    `docs/reports/2026-12-07-chantier-3-proposition-0005.md`).

## 2. Interface humaine ou usage automatisé : la distinction qui décide

Un abonnement donne soit un **accès humain** (site, terminal, application, voix), soit un **droit d'usage automatisé**
(API ou flux, avec une licence qui autorise la collecte par programme). Seul le second sert à notre agent.

Contrôler l'écran d'un service humain ou le moissonner reste interdit (règle absolue 9), même si l'abonnement est payé.

Pour chaque source, les six droits de `LicenceRights` doivent être prouvés, article des conditions à l'appui :
- collecte automatisée ;
- usage algorithmique ;
- décision de trading ;
- stockage ;
- **transmission à un fournisseur d'IA** ;
- apprentissage.

La transmission à un fournisseur d'IA est le droit le plus souvent absent. Une licence « personnelle » peut couvrir
notre cas, puisque tu trades ton propre capital, sans redistribution. Elle exclut en général tout usage par une
entreprise et toute redistribution, et elle se tait souvent sur l'envoi à un modèle d'IA. **Règle proposée : un droit
sans preuve écrite vaut « non ».**

## 3. Comparatif des fournisseurs

Légende de la fiabilité des chiffres :
- **O** : relevé sur une page officielle ;
- **S** : sources secondaires concordantes ;
- **?** : sources secondaires contradictoires ou anciennes.

Aucun droit n'est considéré comme acquis : les conditions sont à lire par toi avant toute souscription.

### 3.1 Sources primaires et gratuites (socle)

| Source | Contenu | Couverture | Fraîcheur et latence | Coût | Limites | Accès | Usage automatisé |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **FRED / ALFRED** (Fed de Saint-Louis) | Séries macroéconomiques ; **millésimes** : la valeur telle que publiée à chaque date | États-Unis surtout, une partie internationale | Quelques minutes à quelques heures après la publication officielle | Gratuit (O) | Clé d'API ; conditions d'usage à lire (le moissonnage massif est interdit) | API REST | Prévu par l'API ; droits « décision de trading » et « transmission IA » à confirmer dans les conditions |
| **DBnomics** | Agrégat de plus de 90 producteurs officiels (Eurostat, BCE, FMI, OCDE, instituts nationaux) | Mondiale | Selon le producteur ; flux des dernières mises à jour | Gratuit, sans clé (S) | Reprend les données sans modification : **les conditions de chaque producteur s'appliquent** | API REST | Ouvert ; droits hérités du producteur |
| **Producteurs directs** (BLS, BEA, Eurostat, BCE, banques centrales) | Publications, calendriers de publication, communiqués, discours | Leur juridiction | Instant de publication officiel : référence de vérité | Gratuit | BLS v2 : clé, environ 500 requêtes par jour (S) | API REST, RSS | Données publiques ; licence propre à chaque producteur |
| **CFTC — Commitments of Traders** | Positionnement des contrats à terme (devises, métaux, énergie, indices) | Marchés américains, proxy des CFD de XM | Vendredi 15 h 30 heure de New York pour les données du mardi. Passage annoncé le 27 octobre 2026 à **deux publications par semaine** d'ici fin 2026 (O), à vérifier | Gratuit | Hebdomadaire, décalé | Fichiers et portail de données | Données publiques |
| **SEC EDGAR** | Dépôts et faits comptables XBRL (fondamentaux) | Sociétés cotées américaines (CFD d'actions de XM) | Quelques minutes après le dépôt | Gratuit (O) | 10 requêtes par seconde ; en-tête `User-Agent` avec un contact obligatoire (O) | API JSON `data.sec.gov` | Accès libre ; le contact déclaré est une donnée personnelle, à fixer par toi |
| **Calendrier MetaTrader 5** (par le gardien MQL5) | Calendrier économique : prévision, précédent, réel, importance | Principales économies | Base locale du terminal mise à jour par le serveur. Retards rapportés de plus de 5 minutes sur les valeurs réelles (S, anecdotique) : **à mesurer en démo** | Inclus avec le terminal | Fonctions `Calendar*` à l'heure du serveur de trading ; dépend du courtier | MQL5 (gardien) | Droits à confirmer dans les conditions de MetaQuotes ; attend le gardien (chantier 1) |

### 3.2 Agrégateurs à abonnement (données structurées)

| Source | Contenu | Prix relevés | Limites | Licence | Remarque |
| --- | --- | --- | --- | --- | --- |
| **FMP** (Financial Modeling Prep), configuration Lancement | Fondamentaux, cours, actualités (à partir de Starter), calendriers | Basic 0 $ ; Starter 29 $/mois ; Premium 69 $ ; Ultimate 139 $, moins en paiement annuel (O, page du 6 novembre 2026) | Basic 250 appels par jour ; Starter 300 par minute (S) | Plans **personnels** ; affichage et redistribution sous licence commerciale séparée (S) | Calendrier économique non confirmé à Starter : **à vérifier avant souscription** |
| **EODHD** | Cours, fondamentaux, actualités et sentiment (inclus dans tous les plans), calendrier des sociétés | Personnel environ 20 à 100 $/mois ; option calendrier et actualités 19,99 $/mois ; interne commercial 499 $ ; entreprise 2 499 $ (O pour les deux derniers) | Selon le plan | Plans personnels sans redistribution ; usage interne d'entreprise à 499 $ | Doublon partiel de FMP |
| **Finnhub** | Actualités, calendriers, fondamentaux, sentiment | Gratuit : 60 appels par minute ; payant à partir de 49,99 $/mois par marché ; prix ensuite contradictoires (?) | — | **Plans personnels interdits à toute entreprise, même en interne** (S) | Fonctionnel, mais la licence et le prix sont flous |
| **Alpha Vantage** | Cours, indicateurs, **actualités et sentiment** (premium seulement) | 49,99 à 249,99 $/mois, de 75 à 1 200 requêtes par minute (S) ; licence commerciale non confirmée (?) | Gratuit : 25 requêtes par jour | À vérifier | Sentiment d'actualité intégré, qualité à mesurer |
| **Trading Economics** | Calendrier mondial, prévisions, indicateurs | Standard 149 à 199 $/mois ; Professional 299 à 399 $/mois (?) | **Calendrier par API réservé à Enterprise**, sur devis (S) | Commerciale selon le plan | Cher pour le calendrier ; à écarter au lancement |
| **FXMacroData** | Publications macroéconomiques des devises, horodatées à la seconde, avec historique | Individuel 50 $/mois (?, pages du vendeur seulement) | — | Vendeur seul : rien de vérifié de façon indépendante | Candidat intéressant pour la disponibilité temporelle exacte ; révisions non documentées |

### 3.3 Actualités financières

| Source | Contenu | Prix relevés | Licence | Remarque |
| --- | --- | --- | --- | --- |
| **Benzinga** (direct) | Dépêches en temps réel, calendriers, notations d'analystes | API sur devis seulement ; Benzinga Pro (interface humaine) 37 à 197 $/mois (S) | Sur devis | Benzinga Pro est une **interface humaine** : inutilisable par l'agent |
| **Massive** (ex-Polygon) + Benzinga | Dépêches Benzinga par API | **99 $/mois par jeu de données** pour un usage individuel ; usage d'entreprise sur devis (S) | Individuel | Accès le moins cher à une dépêche professionnelle par API |
| **FinancialJuice** | Titres « squawk » macro en temps réel, calendrier | API **bêta** : Trader 99 $/mois (un seul flux : titres ou calendrier), Startup 299 $, Professional 999 $ ; abonnement humain d'environ 23 à 33 $/mois (S) | Conditions grand public citées comme « usage personnel » (S, contradictoire) | Très pertinent pour le Forex ; **le droit d'usage automatisé est à confirmer par écrit** |
| **Tiingo** | Actualités tous actifs, dont les devises | 30 $/mois individuel ; 50 $/mois usage interne commercial (O) ; historique d'actualités de 3 mois | Usage interne ; redistribution sur devis | Peu coûteux ; qualité éditoriale à mesurer |
| **Marketaux** | Actualités avec entités et sentiment de -1 à 1 | Gratuit : 100 requêtes par jour ; de 29 à 199 $/mois (S) | Extraits et liens, pas le texte intégral ; droits de redistribution non publiés | Utile pour le sentiment par titre, pas pour la vitesse |
| **Dow Jones, Reuters, Bloomberg** | Dépêches institutionnelles lisibles par machine | Sur devis ; plusieurs milliers à dizaines de milliers de $ par mois ; terminal Bloomberg environ 24 000 à 27 000 $ par an et par utilisateur (S) | Entreprise | **Hors de proportion** avec un capital de 100 USD |

### 3.4 Sentiment et positionnement

| Source | Contenu | Coût | Usage automatisé | Remarque |
| --- | --- | --- | --- | --- |
| **Myfxbook** (configuration Lancement) | Sentiment des comptes de détail par paire (« community outlook »), calendrier | Gratuit | API documentée pour les **données personnelles** ; ouverture de session par identifiants, liée à l'adresse IP ; calendrier et flux RSS annoncés « non commerciaux » (S) | Identifiants dans le coffre-fort, saisis par toi ; conditions à lire avant tout usage |
| **CFTC** (ci-dessus) | Positionnement institutionnel | Gratuit | Oui | Complément lent du sentiment de détail |
| **Sentiment tiré des actualités** (Alpha Vantage, Marketaux, EODHD) | Score par titre | Inclus dans leurs plans | Selon le plan | Peut aussi être calculé par notre passerelle de modèles, si le droit de transmission à l'IA est prouvé |

### 3.5 À écarter

- **Forex Factory et Investing.com.**
  - Ni l'un ni l'autre n'offre d'API.
  - Forex Factory déclare son flux de calendrier protégé par le droit des bases de données et en interdit la copie
    (O).
  - Les extracteurs tiers violeraient la règle 9.
- **Interfaces humaines** (Benzinga Pro, abonnements FinancialJuice grand public, terminaux) : elles ne servent pas
  l'agent.
- **Revendeurs non officiels** et extracteurs, comme les acteurs Apify qui moissonnent FinancialJuice ou Forex
  Factory : interdits.

### 3.6 Vérification sur les pages officielles (2026-12-07)

Pages lues directement le 2026-12-07. Ces relevés priment sur les chiffres secondaires des tableaux ci-dessus.

| Fournisseur | Relevé officiel | Écart ou point notable |
| --- | --- | --- |
| **Massive** | Benzinga (dépêches et notations) à 99 $/mois par jeu de données ; Stocks Advanced 199 $/mois ; chaque plan affiché « Individual use only » | Confirmé. Les prix « Business » et les droits liés à l'IA ne sont pas affichés |
| **EODHD**, personnel | Gratuit (20 appels par jour) ; 19,99 $, 29,99 $, 59,99 $ et 99,99 $/mois ; actualités et sentiment dans tous les plans, gratuit compris ; calendrier des sociétés, données économiques et fondamentaux dans les plans Fundamentals et All-in-One | Confirmé ; aucune carte bancaire exigée pour l'offre gratuite |
| **EODHD**, commercial | Usage interne 499 $/mois ; Enterprise 2 499 $/mois ; « affichage ou partage hors de l'entreprise interdit » | Confirmé |
| **Tiingo** | Gratuit ; Power 30 $/mois pour un particulier ; 50 $/mois en usage interne commercial ; licence « Internal Use Only » ; actualités avec 3 mois d'historique | Les conditions interdisent d'afficher ou de partager les données avec une autre personne. **La transmission à un fournisseur d'IA est à clarifier par écrit** |
| **Marketaux** | Gratuit : **25** requêtes par jour (et non 100) ; Basic 29 $ ; Standard 49 $ ; Pro 99 $ ; Pro 50K 199 $/mois ; ni calendrier, ni fondamentaux, ni sentiment listés | Les sources secondaires surestimaient l'offre gratuite |
| **Alpha Vantage** | De 49,99 à 249,99 $/mois (75 à 1 200 requêtes par minute) ; une seconde grille de 499 à 2 499 $/mois, non étiquetée sur la page ; gratuit : 25 requêtes par jour ; carte exigée à la souscription | La nature de la seconde grille (commerciale ?) est à demander par écrit |
| **FXMacroData** | Individuel 50 $/mois ; Business 250 $/mois ; offre gratuite plafonnée à 100 requêtes par jour, publications retardées de 15 min ; outils d'IA inclus ; conservation après résiliation pour usage interne | **L'essai de 14 jours exige un moyen de paiement puis facture automatiquement : exclu par ta décision** (aucun essai à facturation automatique) |
| **FMP** | **Non lu** : accès refusé (403) | Les chiffres restent ceux des sources secondaires, **non vérifiés** |
| **FinancialJuice** | **Non lu** : prix chargés par JavaScript | Non vérifiés ; à demander par écrit (questions préparées) |
| **Finnhub** | **Non lu** : prix chargés par JavaScript | Non vérifiés |

Conséquences pour la recommandation :
- **Massive + Benzinga à 99 $/mois** reste le candidat confirmé pour une dépêche professionnelle par API.
- **FMP et FinancialJuice** restent candidats, mais leurs prix et leurs droits ne sont pas vérifiés. Il faut des
  réponses écrites avant toute fiche de décision.
- **EODHD** est un agrégateur personnel confirmé, plus large que FMP pour les actualités et le sentiment. Il peut le
  remplacer si FMP n'apporte pas le calendrier économique.

## 4. Recommandation : un ensemble complémentaire, sans doublon

**Palier 0, au lancement et gratuit** : il couvre la vérité de référence et les révisions.
- **Macroéconomie et révisions** : FRED/ALFRED, dont les millésimes donnent la valeur « telle que connue à t », et
  DBnomics pour le reste du monde.
- **Calendrier** : calendrier MetaTrader par le gardien, quand il existera, contrôlé par les calendriers des
  producteurs.
- **Positionnement** : CFTC.
- **Fondamentaux** : SEC EDGAR, pour les CFD d'actions américaines.
- **Communiqués des banques centrales** : RSS officiels.
- **Sentiment de détail** : Myfxbook, si ses conditions le permettent.

**Palier 1, premier abonnement**, seulement si le palier 0 laisse un manque mesuré :
- **une seule** dépêche rapide par API : FinancialJuice API Trader (99 $/mois) pour le Forex macro, ou
  Massive + Benzinga (99 $/mois) pour les actions et les indices, selon l'univers que l'agent trade vraiment ;
- **un seul** agrégateur structuré : FMP Starter (29 $/mois), déjà prévu dans la configuration Lancement, si le
  calendrier et les fondamentaux qu'il apporte ne doublonnent pas le palier 0.

Budget indicatif : de 0 à environ 130 $/mois, chaque ligne soumise à la mesure d'apport sur 40 jours de trading.

**Palier 2, plus tard, sur preuve** : sentiment d'actualité (Alpha Vantage ou Marketaux) ou macro horodatée
(FXMacroData), seulement si la mesure d'apport du palier 1 est positive.

## 5. Architecture de `traderia.sources`

```
SourceAdapter (port)     → déclare un SourceDescriptor et rend des contenus bruts dans ses limites
SourceManager            → droits, quotas, intervalles, budgets, secours, quarantaine, journal de collecte
Normaliseurs par type    → NEWS, CALENDAR, MACRO, FUNDAMENTAL, SENTIMENT, POSITIONING → enregistrements typés
Déduplication            → empreinte exacte, puis proximité des titres (grappe d'histoire)
Révisions                → chaîne en ajout seul : une révision ne remplace jamais, elle succède
Contradictions           → les valeurs divergentes coexistent, signalées, jamais tranchées en silence
Fraîcheur et fiabilité   → âge maximal par type, cadence attendue, score de fiabilité par source
Budgets de source        → abonnement mensuel, quota par jour, intervalle minimal ; 80 % alerte, 100 % coupure
```

Les points de conception, un par sujet :

- **Disponibilité temporelle.** Chaque élément porte trois instants :
  - `published_at`, déclaré par la source, non fiable ;
  - `fetched_at`, notre horloge ;
  - `available_at`, l'instant où le système le savait vraiment, soit `fetched_at` en direct.

  En rétrospective, un `published_at` sans millésime (ALFRED) ou sans preuve de latence est **suspect
  d'anticipation** : il est marqué et ne sert jamais à une évaluation confirmatoire. La règle rejoint celle du
  laboratoire et celle de la mémoire de décision : on enregistre le `t` interrogé, jamais « maintenant ».
- **Révisions.**
  - Macroéconomie : une valeur par millésime (`vintage`), pour savoir ce qui était connu à `t`.
  - Calendrier : prévision, puis première publication, puis révisions, chaque étape datée.
  - Actualités : un correctif est une nouvelle révision liée à l'original.
- **Déduplication.** Une même information reprise par plusieurs sources forme une grappe. La première source datée
  fixe la disponibilité, et les reprises augmentent la confirmation sans compter comme des preuves indépendantes.
- **Contradictions.** Deux sources en désaccord donnent un fait `CONFLICTING` (contrat `intelligence`), qui cite les
  deux. La résolution revient au Market Intelligence Engine (3.3), pondérée par la fiabilité : jamais par un écrasement
  silencieux.
- **Fraîcheur.** Chaque type a un âge maximal et une cadence attendue. Une publication attendue et absente devient un
  fait `MISSING` ; une donnée trop ancienne, `STALE`.
- **Fiabilité.** Le score par source est mis à jour à partir de l'écart avec la source primaire, de la latence mesurée
  et des contradictions perdues.
- **Quarantaine.** Le contenu brut n'est jamais une consigne. La passerelle le balise `<donnees_non_fiables>` avant
  tout modèle. L'envoi à un modèle exige le droit `send_to_ai_provider`, vérifié **avant** la passerelle.
- **Secrets.** Les clés passent par le `SecretStore`, injecté par l'amorçage, sous la référence `secret_ref` du
  descripteur. Aucun adaptateur ne lit l'environnement.
- **Réseau.** Le client `httpx` est injecté, comme pour la passerelle de modèles : sans proxy ni redirection
  implicites, sans reprise automatique hors politique, avec `User-Agent` déclaré. La CI se contente de fixtures
  synthétiques (`httpx.MockTransport`).

## 6. Contrats `sources` : changements proposés avant le gel (ADR 0038)

Le brouillon v0 compte `SourceDescriptor`, `SourceItem`, `LicenceRights` et `SourceContribution`. Changements proposés :

1. **`SourceDescriptor`.**
   - `data_kinds` : plusieurs types par source.
   - `access` : ajout de `RSS` et `FILE`, déjà présents ; `TERMINAL` réservé au gardien.
   - `licence_kind` : `PUBLIC`, `PERSONAL`, `INTERNAL_COMMERCIAL` ou `ENTERPRISE`.
   - `licence_reviewed_at` et `terms_url`.
   - Budgets : `cost_monthly_usd` existe déjà ; ajout de `quota_per_month`.
   - `fallback_source_id` par type plutôt qu'unique.
   - `reliability_prior`.
2. **`SourceItem`.**
   - `available_at` explicite.
   - `data_origin`.
   - `revision` et `supersedes`.
   - `cluster_id` pour la déduplication.
   - `rights_snapshot` : les droits en vigueur à la collecte.
   - `latency_suspect` : vrai si `published_at` n'est pas prouvé.
3. **Nouveaux enregistrements normalisés**, à geler ou à garder en brouillon selon ta préférence :
   - `EconomicEvent` (le nom `CalendarEvent` est déjà pris par le calendrier MetaTrader, figé) : instant prévu, importance, prévision, précédent, réel, révisions ;
   - `MacroObservation` : série, période, valeur, millésime ;
   - `FundamentalFact` : société, période, concept, valeur, dépôt ;
   - `SentimentReading` et `PositioningReport`.
4. **Provenance.** `DataOrigin` (figé) n'a pas de valeur « externe en direct ». Deux options :
   - **(a), recommandée** : toute donnée externe non XM est `EXTERNAL_HISTORICAL`, au sens de « externe, jamais une
     mesure XM ». Le contrat ne change pas, et la règle 8 reste respectée.
   - **(b)** : ajouter `EXTERNAL_LIVE` par ADR et montée de version. Plus précis, mais l'énumération est transversale.

## 7. Persistance

- Les contenus en quarantaine, leurs révisions et le journal de collecte demandent une table en ajout seul, avec
  `recorded_at`, et la même règle de visibilité que le laboratoire.
- Je demande un numéro de migration à la coordination (0007 demandé le 2026-12-07, non encore attribué ; le numéro
  définitif suit l'ordre d'arrivée sur `main`).
- Le 3.2 livre d'abord les ports et une implémentation en mémoire. La migration s'écrit sur accord, après 0005 et 0006.

## 8. Plan par incréments

1. ADR 0038 et contrats `sources` figés, puis export des schémas.
2. `SourceAdapter`, `SourceManager` (droits, quotas, budgets, secours) et fournisseurs factices pour chaque type,
   avec des tests d'abord sur les droits et les budgets.
3. Normaliseurs, révisions, déduplication, contradictions et fraîcheur, avec des tests d'anticipation : rien n'est
   visible avant `available_at`.
4. Adaptateurs réels écrits contre leur documentation officielle et testés sur fixtures synthétiques, **sans aucun
   appel réseau** : FRED/ALFRED, DBnomics, CFTC, SEC EDGAR, RSS des banques centrales, puis FMP.
5. Cadre de mesure d'apport (`SourceContribution`) sur données `SIMULATED`. La vraie mesure attend la démo.
6. CLI `traderia sources list|check`, documentation, runbook, état du chantier.

Critères de fin :
- les quatre contrôles passent ;
- aucun secret ni appel réseau en CI ;
- un test prouve qu'un contenu piégé reste une donnée ;
- un test prouve qu'un droit absent bloque l'envoi à l'IA ;
- un test prouve la coupure à 100 % et le passage à la source de secours.

## 9. Questions au propriétaire

- **Q1.** Valides-tu les changements de contrat de la section 6 et le gel de `sources` par l'ADR 0038 ? Faut-il geler
  aussi les enregistrements normalisés, ou les garder en brouillon jusqu'au 3.3 ?
- **Q2.** Provenance des données externes en direct : option (a), sans changer le contrat, ou option (b),
  `EXTERNAL_LIVE` par ADR ?
- **Q3.** Appels réels aux sources **gratuites** (FRED, DBnomics, CFTC, SEC, RSS officiels) : interdits pendant le 3.2,
  ou autorisés plus tard, hors CI, sur ton accord explicite ?
  - FRED demande une clé, que tu saisirais dans le coffre-fort.
  - La SEC demande un contact dans l'en-tête : lequel ?
- **Q4.** Règle « un droit sans preuve écrite vaut non », en particulier pour la transmission à un fournisseur d'IA :
  l'adoptes-tu ?
- **Q5.** Pour le palier 1, préfères-tu attendre la mesure du palier 0, ou que je prépare dès maintenant la grille de
  questions à poser par écrit à FinancialJuice, Massive et FMP sur l'usage automatisé, la décision de trading et la
  transmission à l'IA ? Aucun contact ne serait pris sans toi.

## 10. Décisions du propriétaire (2026-12-07)

- **Q1.** Gel des contrats `sources` par l'ADR 0038, **après revue de la coordination**.
- **Q2.** L'étiquette `DataOrigin` est conservée, si ses métadonnées permettent de distinguer :
  - l'information externe reçue en direct ;
  - l'historique téléchargé ;
  - la donnée révisée ;
  - la simulation ;
  - l'observation XM.

  Les métadonnées d'acquisition et de révision de `SourceItem` (mode d'acquisition, millésime, révision) portent
  cette distinction.
- **Q3.** Premiers appels réels aux sources **gratuites** autorisés, hors CI, après vérification des conditions
  d'utilisation, de la configuration et des limites de requêtes. Aucune offre payante ni période d'essai avec
  facturation automatique.
- **Q4.** Refus par défaut quand un droit n'est pas établi. Droits distincts : collecte, conservation,
  transformation, affichage et transmission à un modèle d'IA, en plus de l'usage algorithmique, de la décision de
  trading et de l'apprentissage.
- **Q5.** Les questions aux fournisseurs payants sont préparées ; aucun contact sans accord du propriétaire.
- Les tarifs sont à vérifier auprès des sources officielles. Approche en trois paliers validée, **sans budget payant
  autorisé pour le moment**.
- **Nouvelle situation XM.** Comptes de démonstration A, B et C créés, 100 USD virtuels chacun ; compte A connecté
  dans MetaTrader 5 (mode Hedging, serveur XMGlobal-MT5 9) ; le chantier 1 prépare les premiers tests en lecture seule.
  À préparer : l'articulation entre données du courtier, sources, connaissances du laboratoire et décisions de l'AI
  Trader (`docs/intelligence/articulation-donnees.md`).

## Sources consultées le 2026-12-07

- FMP : [page des prix](https://site.financialmodelingprep.com/pricing-plans), [revue Edgrapi](https://edgrapi.com/blog/financial-modeling-prep-api-pricing)
- Finnhub : [page des prix](https://finnhub.io/pricing-stock-api-market-data), [revue Edgrapi](https://edgrapi.com/blog/finnhub-api)
- Trading Economics : [apis.io](https://apis.io/plans/tradingeconomics/tradingeconomics-plans-pricing/), [comparatif FXMacroData](https://fxmacrodata.com/articles/fxmacrodata-vs-trading-economics)
- Myfxbook : [API](https://www.myfxbook.com/api), [comparatif FXMacroData](https://fxmacrodata.com/articles/fxmacrodata-vs-myfxbook-economic-calendar)
- CFTC : [calendrier COT](https://cftc.gov/MarketReports/CommitmentsofTraders/ReleaseSchedule/index.htm), [communiqué 9316-26](https://www.cftc.gov/PressRoom/PressReleases/9316-26)
- FRED : [conditions de l'API](https://fred.stlouisfed.org/docs/api/terms_of_use.html), [périodes réelles](https://fred.stlouisfed.org/docs/api/fred/realtime_period.html)
- DBnomics : [site](https://db.nomics.world/), [à propos](https://db.nomics.world/about)
- SEC : [accès à EDGAR](https://www.sec.gov/os/accessing-edgar-data)
- MetaTrader 5 : [CalendarValueHistory](https://Mql5.com/en/docs/calendar/calendarvaluehistory), [forum sur la latence](https://mql5.com/en/forum/2231)
- Benzinga : [Benzinga Pro](https://www.benzinga.com/pro/pricing), [actualités par Massive](https://massive.com/docs/rest/partners/benzinga/news)
- Massive : [partenaires](https://polygon.io/partners)
- EODHD : [prix commerciaux](https://eodhd.com/commercial-pricing), [prix](https://eodhd.com/pricing)
- Alpha Vantage : [revue Narwhal](https://narwhalapi.com/compare/alpha-vantage-review)
- Tiingo : [prix](https://www.tiingo.com/about/pricing)
- Marketaux : [comparatif Gloom](https://gloom.sh/alternatives/marketaux)
- FinancialJuice : [page développeurs](https://beta.financialjuice.com/developers), [comparatif Newsquawk](https://www.newsquawk.com/compare/newsquawk-vs-financialjuice)
- FXMacroData : [site](https://fxmacrodata.com/?amp=)
- Forex Factory : [avis juridiques](https://www.forexfactory.com/notices)
- Dow Jones, Reuters et Bloomberg : [Vendr, Dow Jones](https://www.vendr.com/marketplace/dow-jones), [apis.io, Bloomberg](https://apis.io/plans/bloomberg/bloomberg-plans-pricing/)
