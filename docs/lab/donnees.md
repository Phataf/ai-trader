# Données du laboratoire (jalon 2.1)

Version du 2026-12-06, chantier 2. Code : `src/traderia/lab/data/` ; tests : `tests/unit/test_lab_data.py` (données
fictives uniquement).

## 1. Catalogue et instantanés

Chaque jeu de données est une version immuable : `<racine>/<dataset_id>/<version>/dataset.json`
(`DatasetDescriptor`), `quality.json` (`DataQualityReport`) et `data/` (Parquet au format de
`traderia.storage.market`, un fichier par symbole, unité de temps et jour). `DatasetCatalog` :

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
| `MISALIGNED` | Erreur | Ouverture non alignée sur l'unité de temps |
| `GAP` | Information (barres manquantes) ; avertissement au-delà de 120 min | Hors fermeture de fin de semaine |
| `OUT_OF_SESSION` | Avertissement | Barres un samedi UTC (désactivable pour les cryptomonnaies) |
| `TIMEZONE` | Avertissement | Moins de 80 % des ouvertures hebdomadaires le dimanche entre 20 h et 23 h UTC |
| `OUTLIER` | Avertissement | Variation ou amplitude au-delà de 15 écarts robustes |
| `STALE` | Avertissement | Au moins 30 barres figées consécutives |
| `SPREAD_ANOMALY` | Avertissement (nul, extrême) ; information (absent) | Au-delà de 10 fois la médiane |
| `VOLUME_ANOMALY` | Information | Volume nul, absent ou au-delà de 50 fois la médiane |
| `COVERAGE` | Avertissement ; erreur sans aucune barre | Période attendue non couverte à 7 jours près |

Verdict : `FAIL` dès une erreur, `WARN` dès un avertissement. Un jeu `FAIL` est enregistré (le constat est une
connaissance) mais ne pourra pas servir une expérience (règle du registre, jalon 2.2).

## 4. Générateur simulé (`generate_simulated`)

Marche aléatoire log-normale à régimes de volatilité (chaîne de Markov), fermeture du vendredi 21 h au dimanche 21 h
UTC, prix arrondis au nombre de décimales demandé. Même générateur, version, graine et paramètres : mêmes barres, et
mêmes octets une fois écrites. Étiquette `sim-…`, provenance `SIMULATED` : outil de méthode (le laboratoire retrouve-t-il
un régime connu ?), de test et de témoin, jamais une preuve.

## 5. Historique FTMO de `research/sim_v2` : état de la vérification des droits

Vérification documentaire du 2026-12-06 (pages lues, aucun fichier de données téléchargé ; ce n'est pas un avis
juridique). Décision du propriétaire et de la coordination : utilisable pour la recherche préliminaire **sous réserve
des droits** ; aucun téléchargement ni import définitif avant que les droits soient suffisamment établis.

| Point | Constat |
| --- | --- |
| Dépôt d'origine | `github.com/Gianniskas/mt5-m1-bars-us500-eurusd-xauusd` : un seul auteur, un seul commit, sans contact |
| Licence du dépôt | Aucun fichier `LICENSE` ; le README annonce MIT « pour le format et le code », sans fichier à l'appui |
| Droits sur les données | Le README dit que les données restent la propriété du fournisseur et ne sont soumises qu'aux conditions du courtier ; aucune licence de données |
| Conditions FTMO | Page lue : les comptes FTMO sont des comptes de démo. Conditions générales (PDF sur `cdn.ftmo.com`) **non lues** : c'est le principal point ouvert |
| MetaQuotes (licence du terminal) | Le contenu de tiers reste la propriété de ses détenteurs ; sa distribution sans licence est exclue |
| GitHub (conditions d'utilisation) | Sans licence, les autres utilisateurs peuvent consulter et dupliquer le dépôt sur GitHub ; la copie locale n'est pas explicitement couverte, l'accès licite aux dépôts publics n'est pas restreint |
| Version exacte | Commit à épingler avant tout téléchargement (empreintes déjà connues : `research/sim_v2/CHECKSUMS.sha256`) |
| Provenance | Terminal MT5 connecté à FTMO-Server4 ; du 2025-01-02 au 2026-05-15 |
| Contenu | M1 : prix moyens (bid + ask) / 2, rééchantillonnés depuis les ticks ; colonnes `datetime, open, high, low, close, volume` (nombre de ticks), sans spread ; M10 à D1 natifs, avec spread ; `symbol_specs.csv` et `spreads_summary.csv` |
| Incohérences | Horodatage annoncé « UTC », mais `sim_v2` a établi l'heure du serveur (New York + 7 h) : le contrôle `TIMEZONE` le tranchera ; `spreads_summary.csv` décrit comme mesuré sur « compte réel » alors que FTMO n'offre que des comptes de démo |
| Redistribution | Exclue (aucune licence ne l'accorde) ; les données restent hors du dépôt |

**Différences connues avec XM** (raison pour laquelle ces données ne sont jamais assimilées à XM) : autre courtier et
autre flux de prix ; barres M1 en prix moyens alors que les barres MT5 de XM sont en prix acheteur (écart d'un
demi-spread) ; spreads absents des M1 et mesurés ailleurs ; noms de symboles (`US500.cash`), tailles de contrat,
swaps, séances et heure du serveur propres à FTMO ; profondeur et liquidité inconnues ; période limitée à seize mois.

**Conclusion provisoire.** Les droits ne sont pas encore suffisamment établis : il manque la lecture des conditions
générales de FTMO et il n'existe aucune licence explicite sur les données. Le risque d'une copie privée pour la
recherche paraît faible mais n'est pas démontré ; la redistribution est exclue. Suite proposée : lire les conditions
générales de FTMO (PDF, accord du propriétaire requis pour l'ouvrir), épingler le commit, puis, si le propriétaire
l'accepte, consigner sa décision dans une `DatasetLicence` (`checked_by = OWNER`, preuve citée) et importer avec les
empreintes de `CHECKSUMS.sha256` et `TimeBasis("SERVER_NY_OFFSET", 7)`.
