# Données du laboratoire (jalon 2.1)

Version du 2026-12-06, chantier 2. Code : `src/traderia/lab/data/` ; tests : `tests/unit/test_lab_data.py` (données
fictives uniquement).

## 1. Catalogue et instantanés

Chaque jeu de données est une version immuable : `<racine>/<dataset_id>/<version>/dataset.json`
(`DatasetDescriptor`), `quality.json` (`DataQualityReport`) et `data/` (Parquet au format de
`traderia.storage.market`, un fichier par symbole, unité de temps et jour). `DatasetCatalog` :

- chaque version déclare sa source de prix (`price_source` : `ext-…` pour un historique externe,
  `sim-<générateur>-seed-<graine>` pour un jeu simulé, `xm-demo…` pour la collecte XM), qui identifie les segments
  scellés au-delà des noms de jeux ;
- `register` vérifie que les fichiers sont exactement ceux du descripteur et que le rapport porte sur ce contenu ;
  une version enregistrée n'est jamais réécrite ; une écriture interrompue ne laisse rien (`discard_unregistered`) ;
- `verify` recalcule toutes les empreintes (fichier absent, inattendu ou altéré) ; un fichier altéré n'est jamais lu ;
- `market_store` ouvre un `MarketStore` sur l'instantané après vérification : lecture `as_of` avec provenances
  nommées, une barre n'étant visible qu'à sa clôture.

La racine du catalogue est hors du dépôt (`data/` et `*.parquet` sont ignorés par git).

## 2. Import d'un historique externe (`import_mt5_csv`)

Ordre, chaque étape bloquante : droits (licence vérifiée par le propriétaire, recherche et conservation) ; provenance
(`EXTERNAL_HISTORICAL` seulement, étiquette `ext-…` qui ne peut pas être un compte XM) ; intégrité (SHA-256 de
chaque fichier brut, comparée aux empreintes attendues) ; lecture et contrôle qualité ; instantané (tri, doublons
retirés, première occurrence conservée) ; enregistrement.

Format lu : `datetime,open,high,low,close` puis, facultatifs, `volume` ou `tick_volume`, `spread`, `real_volume` ;
toute autre colonne est refusée. Une ligne illisible ou incohérente est écartée et comptée, jamais corrigée.
Convention horaire déclarée (`TimeBasis`) : `UTC`, ou heure d'un serveur calée sur New York plus un décalage
(changements d'heure américains compris ; heure inexistante écartée).

## 3. Contrôle qualité (`check_bars`)

| Constat | Gravité | Règle (seuils dans `QualityThresholds`, copiés dans le rapport) |
| --- | --- | --- |
| `INVALID_ROW` | Erreur au-delà de 0,1 % des lignes, sinon avertissement | Lignes refusées par la lecture ou le contrat |
| `DUPLICATE` | Avertissement (identique) ; erreur (valeurs différentes) | Même instant d'ouverture |
| `NON_MONOTONIC` | Avertissement | Horodatages qui reculent dans le fichier |
| `MISALIGNED` | Erreur | Ouverture non alignée sur l'unité de temps ; pour une `D1`, minuit UTC, ou la journée que le jeu déclare |
| `MISALIGNED`, journée déclarée | Information | Nomme la journée utilisée, prise dans la liste fermée de `server_days.py` |
| `GAP` | Information (barres manquantes) ; avertissement au-delà de 120 min | Hors fermeture de fin de semaine |
| `GAP`, fermeture hebdomadaire | Avertissement, un constat daté par fermeture | Écart de plus d'une heure avec la fermeture habituelle du jeu (contrôle `1.1.0`) |
| `GAP`, habitude non établie | Information sous 4 fermetures ; avertissement sans majorité | Une panne collée à un week-end ne se voit alors pas, et le rapport le dit |
| `OUT_OF_SESSION` | Avertissement | Barres un samedi UTC |
| `TIMEZONE` | Avertissement | Moins de 80 % des ouvertures hebdomadaires le dimanche entre 20 h et 23 h UTC |
| `OUTLIER` | Avertissement | Variation ou amplitude au-delà de 15 écarts robustes |
| `STALE` | Avertissement | Au moins 30 barres figées consécutives |
| `SPREAD_ANOMALY` | Avertissement (nul, extrême) ; information (absent) | Au-delà de 10 fois la médiane |
| `VOLUME_ANOMALY` | Information | Volume nul, absent ou au-delà de 50 fois la médiane |
| `COVERAGE` | Avertissement ; erreur sans aucune barre | Période attendue non couverte à 7 jours près |

La seule journée admise commence à 17 h à New York. C'est une hypothèse, réservée aux jeux générés `SIMULATED` : une
série `XM_DEMO`, `XM_REAL` ou `EXTERNAL_HISTORICAL` jugée sur elle est refusée. La journée du serveur XM n'est pas
mesurée.

La journée déclarée n'a pas changé la version du contrôle, toujours `1.1.0` : sans elle, les constats sont les mêmes, et
une nouvelle version rendrait à refaire tous les rapports existants. Un rapport qui l'utilise la nomme.

La fermeture habituelle est la durée, à une heure près, de plus de la moitié des fermetures hebdomadaires du jeu. Le
constat donne les dates ; il ne distingue pas une panne d'un jour férié. Limites :

- une panne identique **toutes** les semaines passe pour l'habitude : le jeu seul ne peut pas la montrer. Si quelques
  semaines sont bonnes, elles apparaissent « plus courtes » ;
- une panne d'une heure au plus, collée au week-end, se confond avec un changement d'heure ;
- un jeu contrôlé avant la version `1.1.0` garde son ancien rapport : il est refusé tant qu'il n'est
  pas contrôlé de nouveau (`recheck_dataset`).

Verdict : `FAIL` dès une erreur, `WARN` dès un avertissement. Un jeu `FAIL` est enregistré (le constat est une
connaissance) mais ne sert aucune expérience : `open_run`, passage commun du backtest et du walk-forward (témoin
aléatoire compris), refuse avant tout effet (`DatasetQualityError`) un rapport absent, illisible, d'un autre contenu,
d'une autre version du contrôle, établi avec d'autres seuils que ceux par défaut ou `FAIL`. `WARN` passe. Limite : le
rapport est un fichier du catalogue, sans sceau ; une modification à la main qui reste cohérente n'est pas détectée.

Aucune exception pour un marché coté en continu (`expect_weekend_closure` à faux) : rien de ce qui est préenregistré
avec une expérience ne déclare un tel instrument, et le projet n'en utilise aucun. L'admettre demandera cette
déclaration d'abord.

### Défaut de données ouvert (`open_defects`)

Un constat n'est jamais une explication. Tant que rien ne l'explique, il reste **ouvert** et interdit de conclure :

- sont ouverts : tout avertissement, donc une panne d'un jour ou collée à un week-end, et une fermeture hebdomadaire
  habituelle non établie, même en simple information ;
- le backtest sur un historique réel (XM ou externe) tourne, mais son résultat porte
  `metrics["data_quality_resolved"] = false` et `metrics["data_defects"]` (rapport et nombre de constats par jeu).
  Le registre refuse alors toute conclusion `MARKET`, favorable ou non, et ce résultat ne sert jamais de preuve ;
- la clé est toujours écrite sur un résultat complet, vraie sans défaut ouvert ; une exécution interrompue ne l'écrit
  jamais vraie (fausse sur un défaut ouvert, sinon absente). Seule la valeur `true` vaut une résolution : une clé
  absente, nulle ou d'un autre type interdit toute conclusion `MARKET` (une valeur inconnue n'est jamais favorable).
  Un résultat enregistré avant cette règle, sans la clé, ne conclut donc rien avant un recalcul ;
- un jeu `FAIL` reste refusé avant l'exécution. Le défaut d'un jeu `SIMULATED` ne compte pas : il ne conclut jamais sur
  un marché, et sa clé reste vraie.

**Rien ne sait encore fermer un défaut.** Un jour férié compte donc comme une panne. Il faudra un calendrier de séances
par source de prix et par symbole, versionné, préenregistré et appuyé sur une source (proposition `premiere-experience-prealables.md`,
§ 2.1). Jusque-là, un historique réel assez long pour contenir un jour férié ne peut pas conclure.

Limites : une interruption de 120 minutes au plus reste une information et ne bloque rien ; la base n'impose pas la
marque, seul le code du registre le fait.

### Refaire un contrôle (`recheck_dataset`)

Quand la version ou les seuils du contrôle changent, `recheck_dataset(catalog, dataset_id, version, clock=...)` contrôle
de nouveau les barres enregistrées, toujours avec les seuils par défaut actuels. Il écrit, une seule fois,
`quality-<version du contrôle>.json`. Le jeu, son empreinte et les anciens rapports ne changent pas.

- **Constats repris** : l'import a retiré les lignes refusées et les doublons, et trié les barres. `INVALID_ROW`,
  `DUPLICATE`, `NON_MONOTONIC`, `COVERAGE` et l'absence d'une colonne sont donc repris de tous les anciens rapports,
  gravité comprise, avec l'identifiant du rapport d'origine. Tout constat qui n'est pas recalculé est repris.
- **Refus, sans rien écrire** : contrôle déjà à jour ; empreinte différente ; ancien rapport absent, illisible ou d'un
  autre contenu ; nom de constat absent du contrat ; ancien rapport établi avec un autre `max_invalid_rate` ou
  `coverage_tolerance_days`, car la gravité des constats repris en dépend. Il faut alors une nouvelle version du jeu,
  depuis sa source.
- Le rapport refait fait foi : s'il est illisible, d'un autre contenu ou `FAIL`, l'expérience est refusée, sans retour
  à `quality.json`.
- Fichiers seulement : rien n'est écrit dans une base.

## 4. Générateur simulé (`generate_simulated`)

Marche aléatoire log-normale à régimes de volatilité (chaîne de Markov), fermeture du vendredi 21 h au dimanche 21 h
UTC, prix arrondis au nombre de décimales demandé. Même générateur, version, graine et paramètres : mêmes barres, et
mêmes octets une fois écrites. Étiquette `sim-…`, provenance `SIMULATED` : outil de méthode (le laboratoire retrouve-t-il
un régime connu ?), de test et de témoin, jamais une preuve.

## 5. Historique FTMO de `research/sim_v2` : source abandonnée

Vérification documentaire des 2026-12-06 (pages et conditions lues, aucun fichier de données téléchargé ; ce n'est pas
un avis juridique).

**Décision du propriétaire du 2026-12-07 : source abandonnée.**
- Aucun téléchargement ni import de ces données ; `research/sim_v2/fetch_data.py` ne télécharge plus, il vérifie
  seulement une copie locale existante.
- Traçabilité : l'étude du cadrage (`research/sim_v2`, `research/sim_v3`) reste conservée telle quelle, avec un
  avertissement en tête de chaque dossier ; l'adresse d'origine et les empreintes restent consignées.
- Ses résultats ne sont jamais une preuve de qualification.
- Ses périodes et instruments (US500, EURUSD, XAUUSD, du 2025-01-02 au 2026-05-15) sont **déjà exposés** : le registre
  les enregistre comme exposition d'exploration, pour qu'aucune confirmation sur le marché ne les présente comme un
  échantillon vierge, quel que soit le courtier.
- Le laboratoire avance sans cette source : données fictives et générateurs reproductibles, puis l'historique XM du
  chantier 1, source prioritaire.

### 5.1 Droits

| Point | Constat |
| --- | --- |
| Dépôt d'origine | `github.com/Gianniskas/mt5-m1-bars-us500-eurusd-xauusd` : un seul commit, `c00b90394dbaf0e51bbe1a9097094075d5487b45` (24 mai 2026, auteur affiché « Atlas Data Export »), sans contact |
| Licence du dépôt | Aucun fichier `LICENSE` ; le README annonce MIT « pour le format et le code », sans fichier à l'appui |
| Droits sur les données | Le README dit que les données restent la propriété du fournisseur et ne relèvent que des conditions du courtier ; aucune licence de données |
| Conditions FTMO lues | « FTMO Challenge Terms and Conditions », mise à jour du 1er novembre 2026 (PDF lié depuis `ftmo.com/en/terms-and-conditions/`, section « Global ») |
| Nature des cotations (FTMO 5.2, 21.1) | Les cotations de marché viennent des fournisseurs de liquidité de FTMO et servent **seulement** à reproduire les conditions de marché de la simulation |
| Propriété (FTMO 9.1, 21.1) | Le « Contenu » couvre les données et informations des Services ; il est protégé et reste la propriété de FTMO ou de ses concédants ; permission limitée, personnelle, révocable, pour utiliser les Services |
| Interdictions (FTMO 9.3, 9.4.3, 9.4.5) | Aucun autre droit que ceux expressément accordés ; interdiction de faire des copies ou sauvegardes du Contenu ; interdiction de le distribuer, reproduire ou diffuser hors des usages permis |
| MetaQuotes (licence du terminal) | Le contenu de tiers reste la propriété de ses détenteurs |
| GitHub (conditions d'utilisation) | Sans licence, consultation et duplication sur GitHub seulement ; aucun droit sur le contenu lui-même |
| Redistribution | Exclue ; les données restent hors du dépôt |

**Conclusion.** Les droits ne sont **pas établis**, et les conditions de FTMO vont dans le sens contraire : les
cotations appartiennent à FTMO ou à ses fournisseurs de liquidité, ne servent qu'à la simulation, et leur copie comme
leur diffusion sont exclues du droit d'usage de ses clients. Le dépôt GitHub n'apporte aucune licence qui couvrirait
ces données. Recommandation : **ne pas télécharger ni importer cet historique**, ni enregistrer de `DatasetLicence`
permissive pour lui. Le seul chemin propre serait une autorisation écrite de FTMO, sans intérêt face à l'historique
XM à venir. L'adaptateur CSV reste utile pour tout historique externe dont les droits sont établis.

### 5.2 Contradictions documentées

| Sujet | Contradiction | Statut |
| --- | --- | --- |
| Fuseau horaire | Le README annonce des barres M1 en UTC (« datetime is UTC »), sans mention d'heure d'été. `research/sim_v2` a conclu à l'heure du serveur, New York + 7 h, d'après les ouvertures hebdomadaires et les pics d'activité de 9 h 30 à New York. Aucune page FTMO lue ne donne l'heure du serveur | **Hypothèse non confirmée.** Indices indirects seulement ; la convention `SERVER_NY_OFFSET` n'est pas une preuve. Si un jour ces données étaient importées, le contrôle `TIMEZONE` et une confrontation aux heures d'ouverture des marchés au comptant devraient la trancher |
| Origine des spreads | Le README décrit `spreads_summary.csv` comme capturé sur un « compte réel » (16 au 23 mai 2026, environ 184 000 relevés) ; les conditions FTMO (1, 5.2, 5.3) disent que tous les comptes sont simulés | **Contradiction non résolue.** Spreads d'origine inconnue : jamais utilisables comme coûts réels |
| Conditions de collecte | Barres M1 rééchantillonnées en prix moyens depuis les ticks ; M10 à D1 natifs (`copy_rates_range`) ; ni script d'export, ni version du terminal, ni type de compte des barres | **Non vérifiable** : chaîne de collecte non reproductible |
| Statut des données | Cotations destinées à une simulation, avec un délai annoncé jusqu'à 200 ms et des commissions simulées (FAQ FTMO) | Ni un flux XM, ni un flux de marché garanti |

**Différences connues avec XM** (raison pour laquelle ces données ne sont jamais assimilées à XM) : autre courtier et
autre flux de prix ; barres M1 en prix moyens alors que les barres MT5 de XM sont en prix acheteur (écart d'un
demi-spread) ; spreads absents des M1 et mesurés ailleurs ; noms de symboles (`US500.cash`), tailles de contrat,
swaps, séances et heure du serveur propres à FTMO ; profondeur et liquidité inconnues ; période limitée à seize mois.

Note : `research/sim_v2` (cadrage) a déjà utilisé une copie de ces fichiers ; ses résultats restent des simulations
exploratoires du cadrage, et cette question de droits est signalée à la coordination.
