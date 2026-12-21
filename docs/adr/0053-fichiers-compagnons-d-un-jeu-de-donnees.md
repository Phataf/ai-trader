# ADR 0053 — Fichiers compagnons d'un jeu de données (`companion_files`)

Statut : Approuvée le 2026-12-21, texte-proprietaire-1135.txt. **Option B retenue** :
l'empreinte de contenu nomme tout ce que le jeu garantit, compagnons compris. Texte v3.1 ; numéro 0053, attribué par la
coordination. Amende l'ADR 0035 (gel du contrat `DatasetDescriptor`), qui exige une ADR et une montée de
version pour toute évolution de ses contrats ; précédent exact : l'ADR 0047 (champ facultatif de `ExperimentSpec`,
version 1 → 2).

## Contexte

Un import HISTO-XM garde, à côté de chaque barre en UTC, l'heure brute écrite par le serveur MT5. Elle sert à refaire
la preuve de la base horaire (garde H1) sans relire le fichier source, et à montrer d'où vient l'heure UTC. Elle vit
dans un fichier compagnon, `<version>/server_times/<symbole>_<unité>.parquet`, hors du dossier `data/`.

Ce choix était imposé par le contrat figé. Lister le compagnon dans `DatasetDescriptor.files` aurait :
- doublé `row_count`, qui doit égaler la somme des `rows` des fichiers ;
- fait relire ses lignes comme des barres par `recheck` (le nombre de barres doit égaler `row_count`) ;
- mis le fichier dans le dossier que `MarketStore` parcourt pour servir les barres.

**Le problème.** Le compagnon n'est pas couvert par l'intégrité du jeu :
- il n'entre pas dans `content_sha256`, calculé sur `files` seul (`dataset_content_digest`) ;
- `catalog.verify` ne contrôle que `data/` : un compagnon altéré, remplacé ou supprimé ne produit aucun écart ;
- seule son empreinte SHA-256, écrite dans le texte libre `notes`, le relie au jeu. Ce texte est limité à 4 000
  caractères. D'après le format de la phrase de preuve (`H1Result.sentence`), une semaine d'écart concordante y prend
  24 caractères au printemps et 22 en automne, et le décompte par année (« 2024 : 4, ») environ 10 de plus : trois à
  quatre semaines donnent donc 80 à 100 caractères par année, décompte compris, avec la phrase fixe en plus. C'est un
  calcul sur le format, non une mesure sur des données réelles.
Deux jeux de mêmes barres, l'un avec un compagnon et l'autre sans, ont aujourd'hui la même empreinte de contenu.

Le risque reste borné : le compagnon ne sert jamais à un calcul de marché, et la preuve H1 a été faite à l'import. Mais
une preuve que personne ne peut revérifier n'est pas une preuve durable, et rien ne détecte une altération.

## La question posée au propriétaire

L'empreinte de contenu d'un jeu, `content_sha256`, doit-elle nommer les seules données de marché, ou tout ce que le jeu
garantit, compagnons compris ?

- Les seules données de marché : option F. Deux imports des mêmes barres restent le même contenu pour les rapports de
  qualité, les expériences et le rejeu, avec ou sans compagnon.
- Tout ce que le jeu garantit : option B. Deux imports des mêmes barres, dont un seul avec compagnon, ne sont plus le
  même contenu pour ces mêmes lecteurs.
- Côté protection : avec B, l'empreinte d'un compagnon est citée hors du jeu (rapports, expériences, registre) ; avec
  F, remplacer un compagnon et sa liste ensemble ne laisse aucune trace.

La réponse tranche entre B et F ; les deux sont décrites ci-dessous.

**Cette décision touche la PR n°162** (l'importateur HISTO-XM, qui écrit déjà `server_times/`). Avec B, un jeu importé
avant B n'est plus ouvert (voir les conséquences) ; l'importateur doit donc arriver sur `main` avec B ou après B, ou
les jeux qu'il produit doivent être réimportés. Avec A, rien ne change pour elle ; avec F, l'importateur écrit la
liste, et les règles de F, dont le sort des jeux antérieurs, s'écriront si F est retenue.

## Options

**A. Statu quo.** Compagnon hors de `data/`, empreinte dans `notes`.
- Effet sur les manifestes existants : aucun.
- Reste : pas de contrôle d'intégrité ; la limite des notes ; l'écart documenté dans `docs/runbook/xm-facts.md`.

**B. Champ `companion_files`.** Un champ facultatif de `DatasetDescriptor` :
`companion_files: tuple[DatasetFile, ...] = ()`, chemins relatifs à la racine de la version.
- Il entre dans `content_sha256` : l'empreinte est calculée sur `files` et `companion_files`, les lignes du compagnon
  portant un préfixe fixe `companion:`.
- Il ne compte pas dans `row_count`, que `recheck` et `MarketStore` ignorent.
- `catalog.verify` le vérifie : absent, inattendu ou altéré donne un écart nommé.
- Le validateur du contrat (`_files_coherence`) recalcule l'empreinte et doit recevoir les deux listes.
- Manifestes existants : un champ absent vaut `()`. L'empreinte d'un jeu sans compagnon reste identique, à l'octet, et
  tout ce qui est déjà enregistré garde sa valeur : `content_sha256` des descripteurs, rapports de qualité, références
  de jeux des expériences. En revanche, la forme sérialisée d'un descripteur écrit après le changement porte
  `"companion_files": []`, y compris dans la charge du registre et son `payload_sha256`.
- Un lecteur resté en version 1 (`extra="forbid"`) refuse tout `dataset.json` écrit après le changement, même sans
  compagnon.
- Un jeu importé avec compagnon a une empreinte différente d'un jeu sans.

**C. Compagnon dans `files` avec `rows = 0`.** Écartée : `rows` mentirait, le fichier entrerait dans le dossier des
données, et `row_count` ne dirait plus ce qu'il compte.

**D. Réutiliser `source_files`.** Écartée : il décrit les fichiers bruts reçus avant l'import, avec des chemins relatifs
à la source ; il n'entre pas dans l'empreinte et personne ne le vérifie.

**E. Étendre `content_sha256` à tout le dossier de la version.** Écartée : l'empreinte de tous les jeux existants
changerait, donc aussi celle des rapports de qualité, des références de jeux des expériences et du rejeu qui la
comparent.

**F. Un contrat séparé pour les compagnons.** Une liste (`companions.json`), liée au jeu par `dataset_id`, `version` et
`content_sha256`, que `catalog.verify` contrôle.
- `DatasetDescriptor` reste intact, sans montée de version, et `content_sha256` reste l'identité des seules données de
  marché : aucun lecteur existant n'est touché.
- Il demande aussi une ADR (un nouveau contrat du laboratoire) et l'export de son schéma.
- Son fichier n'est pas mieux ancré que `dataset.json` : remplacer un compagnon et sa liste ensemble ne laisserait
  aucune trace, alors que dans B l'empreinte du compagnon est citée par les références externes au jeu. Remplacer
  les barres, elles, change `content_sha256`, que les références externes voient dans F comme dans B.

## Décision proposée

Selon la réponse du propriétaire à la question ci-dessus. Si c'est B, qui est le plus petit changement du contrat
qui protège le compagnon, voici les règles :

1. `DatasetDescriptor` gagne `companion_files`, facultatif, vide par défaut. Aucun chemin en double dans la liste : le
   validateur le refuse, comme `_files_coherence` le fait pour `files` et `source_files`. Sans cette règle, deux
   entrées de même chemin et d'empreintes différentes entreraient toutes deux dans l'empreinte, alors que `verify`,
   construit comme celui de `data/` sur une table indexée par chemin, n'en garderait qu'une. Le croisement avec
   `files` n'a pas d'objet : les deux listes n'ont pas la même racine.
2. `dataset_content_digest(files, companions=())` : un paramètre nommé, vide par défaut. Les lignes des compagnons,
   `companion:<chemin><TAB><empreinte><LF>`, rejoignent la liste triée ; sans compagnon, rien ne s'ajoute (ni en-tête,
   ni séparateur, ni compte), et l'appel existant donne les mêmes octets. Le validateur du contrat passe les deux
   listes.
3. **Chemins.** Un compagnon doit se trouver sous `server_times/`, seule racine admise. Le contrat la définit comme une
   liste fermée : une autre famille de compagnons demandera une modification de cette ADR. Conséquences :
   - `data/`, `dataset.json` et `quality.json` sont exclus par construction ;
   - `catalog.verify` parcourt `server_times/` et compare le dossier à la liste, avec les mêmes écarts que pour
     `data/` (« fichier absent », « fichier inattendu », « empreinte différente ») ;
   - une racine ouverte aurait demandé de parcourir le dossier parent de chaque compagnon listé, sans pouvoir
     détecter un fichier étranger rangé dans un dossier qu'aucun compagnon ne cite.
4. **Préfixe.** `companion:` ne peut recouvrir aucun chemin de `files`, parce que le motif de `DatasetFile.path` refuse
   « : ». Cette garantie tient à ce seul motif : un test épingle qu'un chemin contenant « : » est refusé, pour qu'un
   élargissement futur du motif ne rouvre pas la collision sans bruit.
5. L'importateur HISTO-XM inscrit le compagnon dans `companion_files` et cesse d'en copier l'empreinte dans `notes`
   (il y garde une phrase d'explication, sans empreinte).
6. `DatasetDescriptor.CONTRACT_VERSION` passe de 1 à 2, avec un commentaire qui cite cette ADR. Le contrat n'étant pas
   signé, la montée ne casse aucune signature : elle marque l'évolution de la forme.
7. Schémas régénérés (`scripts/export_schemas.py`), puis contrats de l'interface régénérés (`npm run contracts:gen`,
   `ui/src/contracts/generated.ts`) et contrôlés (`npm run check`).
8. Aucune migration : `lab.check_payload` ne contrôle que l'empreinte et les colonnes listées, jamais la liste des clés.

## Conséquences

- L'altération d'un compagnon devient détectable, comme celle d'un fichier de barres.
- La preuve H1 d'un jeu peut être revérifiée plus tard à partir de l'heure brute, sans relire la source.
- Les notes retrouvent leur place : plus d'empreinte à y écrire, et la limite cesse de dépendre de la profondeur de la
  preuve.
- Le contrat change de forme : tout lecteur du schéma doit accepter le champ.
- **Les jeux déjà importés avec la forme actuelle cessent de s'ouvrir.** Un tel jeu (compagnon présent, empreinte dans
  `notes`) a un `server_times/` non listé : après B, `verify` signale « fichier inattendu » et `market_store` le
  refuse (`IntegrityError`). Le refus est fermé et sans danger. Deux voies : réimporter le jeu sous une nouvelle
  version, ou faire entrer la PR n°162 sur `main` avec B ou après B, pour qu'un tel jeu n'existe jamais hors d'un
  poste de travail. `verify` ne s'assouplit jamais pour un ancien jeu : ce serait affaiblir le contrôle. Aucun jeu XM
  réel n'est importé à ce jour.

## Appelants et lecteurs

Appelants de `dataset_content_digest` sur `main` 44041f0 :
- le contrat : `core/contracts/lab.py:228`, seul à recalculer l'empreinte pour la comparer ;
- les producteurs : `lab/data/importer.py:159`, `lab/data/simulated.py:187`, `lab/data/xm_snapshot.py:229` ;
- les tests : `tests/contract/test_lab_contracts.py:94` et `:112`, `tests/unit/test_lab_backtest_xm.py:281`.
Hors de `main`, sur la branche de la PR n°162 (b14dc6e) : `lab/data/external/histo_xm.py:410` et
`lab/data/external/importer.py:224`.

Lecteurs de `content_sha256` d'un jeu, qui le comparent ou le copient sans le recalculer : `DataQualityReport` et
`DatasetRef` (`lab.py`), les trois copies dans le rapport de qualité (`lab/data/importer.py:166`,
`lab/data/simulated.py:202`, `lab/data/xm_snapshot.py:236`), `lab/data/catalog.py:149-152` et `:258-259`,
`lab/data/recheck.py:88`, `lab/backtest/feed.py:231-232`, `lab/backtest/runner.py:433`, `lab/registry/store.py:90`,
`:100` et `:340-343`, puis, dans la migration 0002, l'unicité de `lab.datasets`, les clés étrangères de
`dataset_quality` et de `experiment_datasets`, et les déclencheurs `check_experiment_dataset` et du rejeu. Un segment
scellé ne cite pas `content_sha256` : `SealedSegment` porte `dataset_ids`, `price_sources`, `symbols` et la période.

## Ce qui reste à vérifier avant le code

- Aucun code de `main` ne compare un `payload_sha256` de jeu recalculé : à reconfirmer sur la base d'alors, car
  `companion_files: []` change la forme canonique de la charge.
- Le test de non-régression : un descripteur enregistré avant l'ADR se relit et se vérifie avec le même résultat.
- Le test du motif de chemin (« : » refusé) et celui de la racine `server_times/`.
- L'effet sur la fiche des contrats (`docs/contracts/`) et sur le schéma exporté.

## Alternatives écartées

C, D et E ci-dessus. A reste acceptable si le propriétaire préfère ne pas toucher un contrat figé : le risque résiduel
est alors inscrit dans le runbook et dans le corps de la PR n°162, sans autre changement. F reste ouverte si le
propriétaire veut que l'empreinte de contenu nomme les seules données de marché.

Fin du projet v3.1.
