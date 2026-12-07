# ADR 0034 — Provenance stricte : étiquetage honnête et cloisonnement des données simulées

Statut : **acceptée** le 2026-12-06 par le propriétaire (principe validé, exigences complémentaires intégrées au § 7
et tracées au § 8). Proposée le même jour par la session de coordination. Précision du § 4 validée par le propriétaire
le 2026-12-07 (données de marché simulées et exécution simulée d'un backtest).

Complète les ADR 0006 (séparation démo et réel), 0010 (provenance obligatoire), 0022 (évolution des contrats) et 0026
(double verrou du réel).

## Contexte

Le propriétaire exige une séparation stricte entre quatre provenances : données simulées (`SIMULATED`), historiques
externes (`EXTERNAL_HISTORICAL`), observées sur XM en démonstration (`XM_DEMO`) et observées sur XM en réel
(`XM_REAL`). Une donnée simulée ne doit jamais pouvoir être enregistrée ou exploitée comme une mesure XM. Les objets
synthétiques qui reproduisent les contrats XM restent dans les environnements de test et ne peuvent atteindre ni les
données opérationnelles, ni les statistiques prospectives, ni les certificats de qualification.

Constat de la revue du jalon 1.3 (2026-12-06) :

1. **Au niveau du port courtier, l'exigence est tenue.** Les types de valeur de `BrokerPort` et `MarketDataPort`
   (`core/ports.py`) ne portent aucune provenance ; seul le port la déclare (`data_origin`), et `FakeBroker` rend
   toujours `SIMULATED` (test `test_broker_port.py`).
2. **Au niveau des contrats figés, elle ne l'est pas.** Huit contrats v1 n'admettent qu'une provenance XM :
   `TradeIntent`, `ExecutionReport`, `AccountSnapshot`, `DealRecord`, `TradeRecord`, `LedgerEntry`, `SymbolSpec` (XM
   seulement), et `QualificationCertificate` (XM seulement, à conserver tel quel). Pour éprouver la traduction du
   connecteur (1.4, 1.5, 1.7), le contrôle (1.6), l'agent (lot 3) ou un rejeu du laboratoire sur des données
   simulées, il faut donc **étiqueter `XM_DEMO` des objets synthétiques**. C'est déjà le cas dans
   `tests/factories.py` et sept fichiers de tests. La protection repose alors sur une convention, et une étiquette
   fausse est la pire forme de fuite : rien ne la distingue ensuite d'une vraie mesure.
3. La base accepte déjà `SIMULATED` dans toutes ses tables (contrainte `ORIGIN` de la migration `0001`) mais ne sait
   pas si elle est opérationnelle ou de simulation.

Les types du port ne suffisent donc pas sans évolution contractuelle : l'étiquette doit dire la vérité à chaque
étape, et le cloisonnement doit être vérifié par la machine, pas par convention.

## Décision

### 1. Étiquetage honnête (contrats, version 2 des sept contrats concernés)

- `TradeIntent`, `ExecutionReport`, `AccountSnapshot`, `DealRecord`, `TradeRecord`, `LedgerEntry` : en mode `DEMO`,
  `data_origin` ∈ {`XM_DEMO`, `SIMULATED`} ; en mode `REAL`, `XM_REAL` seulement (inchangé). `EXTERNAL_HISTORICAL`
  reste refusé dans la chaîne d'exécution.
- `SymbolSpec` : `XM_DEMO`, `XM_REAL` ou `SIMULATED` ; jamais `EXTERNAL_HISTORICAL`.
- `QualificationCertificate` reste limité aux provenances XM ; `ExperimentCampaign` reste `XM_DEMO`.
- Ces sept modèles passent en **version 2** (ADR 0022) : relâchement compatible, toutes les données v1 restent
  valides. Les schémas sont réexportés et les tests de contrat couvrent chaque combinaison mode × provenance.

### 2. La provenance vient du port, jamais d'un paramètre

- Le connecteur et la collecte tirent `data_origin` du port (`MarketDataPort.data_origin`), jamais d'un argument ni
  d'une configuration.
- L'adaptateur MetaTrader5 ne déclare `XM_DEMO` qu'après la vérification du compte (`ACCOUNT_TRADE_MODE` = démo,
  numéro et serveur conformes à la configuration de démo) ; sinon il refuse de servir.
- `FakeBroker` et tout générateur rendent `SIMULATED`, sans option pour déclarer autre chose (test).
- Un seul passage vers les contrats opérationnels : `operational_origin(port, mode)` (proposé par le chantier 1 au
  jalon 1.3) refuse une source non XM et une source XM d'un autre mode que celui configuré. Il vit dans le noyau
  (`traderia.core`), et non dans `traderia.mt5`, pour que la collecte puisse l'appeler sans enfreindre ses contrats
  d'import ; au jalon 1.4, il tient aussi compte du type d'environnement de la base (§ 3).
- L'adaptateur MetaTrader5 vérifie en outre l'identité du module chargé (le paquet officiel `MetaTrader5`, et non un
  double de test) avant de déclarer une provenance XM.

### 3. Cloisonnement des environnements, vérifié par la base (migration `0003`)

- Chaque base porte un **type d'environnement** inscrit à sa création et jamais modifiable : `OPERATIONAL` (base
  des services) ou `SIMULATION` (tests, rejeux, essais de l'agent et du contrôle).
- Des déclencheurs refusent :
  - en base `OPERATIONAL`, toute ligne `SIMULATED` dans les tables de la chaîne d'exécution, du compte et du registre
    comptable (intentions, décisions, commandes, comptes rendus, transactions, trades, registre, photographies,
    caractéristiques des symboles) ;
  - en base `SIMULATION`, toute ligne `XM_DEMO` ou `XM_REAL` dans ces mêmes tables.
- Au démarrage, un service compare la provenance de son port au type de sa base : port `SIMULATED` avec une base
  `OPERATIONAL`, ou port XM avec une base `SIMULATION`, est un refus de démarrer.
- Les bases jetables des tests (`tests/pg_support.py`) sont créées `SIMULATION`.
- Les données de marché Parquet restent rangées par provenance (`origin=SIMULATED` à part) ; `MarketStore.as_of`
  exige des provenances nommées (inchangé).

### 4. Statistiques et certificats

- Seules les provenances XM alimentent les statistiques prospectives, la porte technique, la porte statistique et les
  certificats ; l'évaluateur (lot 5) ne lit que la base `OPERATIONAL`.
- Laboratoire : un résultat hérite de la provenance la plus faible de ses entrées ; un résultat, une connaissance ou un
  état de régime dont une entrée est `SIMULATED` ne peut pas conclure (`SUPPORTED`, `VALIDATED`).
- Un test d'intégration (PostgreSQL) prouve qu'une ligne `SIMULATED` n'entre ni dans les statistiques prospectives
  ni dans les preuves d'un certificat, même lorsqu'elle partage symbole, stratégie et période avec des lignes XM.
- **Précision du 2026-12-07 (propriétaire)** : les données de marché simulées ne peuvent pas soutenir une conclusion
  sur les marchés réels ; l'exécution simulée inhérente à un backtest reste autorisée. La règle « une entrée
  `SIMULATED` ne conclut pas » vise donc les **données de marché** (jeux de données d'entrée), pas l'exécution
  simulée. Conséquences :
  - les intentions et comptes rendus produits dans un backtest sont étiquetés `SIMULATED` (provenance du port
    d'exécution simulé, § 2), restent en mémoire ou dans une base `SIMULATION`, et n'entrent jamais dans les
    provenances d'un résultat ;
  - un résultat de backtest distingue explicitement la provenance de ses données de marché (la plus faible des jeux
    de données d'entrée) et la nature simulée de son exécution ;
  - un backtest historique, quelle que soit la provenance de ses données, ne constitue jamais une qualification
    prospective : seules les mesures XM prospectives alimentent la porte statistique et les certificats.

### 5. Tests

- Les nouveaux tests construisent des objets `SIMULATED` ; `XM_DEMO` n'est construit en test que pour éprouver les
  validateurs de contrats ou le stockage, dans une liste fermée de fichiers vérifiée par un test de garde.
- Les fabriques existantes (`tests/factories.py`) passent à `SIMULATED` lorsque le test ne porte pas sur la
  provenance elle-même.

### 6. Mise en œuvre (après acceptation)

| Partie | Responsable | Quand |
| --- | --- | --- |
| Contrats v2, schémas, tests de contrat, test de garde des tests | Coordination (fichiers transversaux), PR dédiée | Avant le code de traduction du jalon 1.4 |
| Migration `0003` (type d'environnement, déclencheurs), `pg_support` | Coordination | Après la migration `0002` du laboratoire |
| `operational_origin` déplacé dans le noyau, provenance tirée du port, refus de démarrage, adaptateur MT5 et son contrôle d'identité | Chantier 1 | Jalons 1.3 ou 1.4, puis 1.5, 1.7, 1.10 |
| Test d'intégration statistiques et certificats sans `SIMULATED` | Chantier 1 avec la coordination | Jalon 1.10 (ou dès que les statistiques existent) |
| Règle de la provenance la plus faible dans les contrats `lab` | Chantier 2 | Gel des contrats `lab` (ADR 0035) |
| Intentions de l'agent sur données simulées étiquetées `SIMULATED` | Chantier 3 | Jalon 3.6 |

### 7. Versions, compatibilité et preuves historiques

- **Montée de version explicite** : les sept contrats passent à `CONTRACT_VERSION = 2`. Leur forme ne change pas
  (mêmes champs, mêmes types, même sérialisation canonique) ; seul l'ensemble des provenances admises en mode `DEMO`
  s'élargit à `SIMULATED`.
- **Compatibilité documentée** (tableau publié dans `docs/contracts/README.md` avec la PR des contrats v2) :

  | Document | Lu par le code v2 | Équivalent v1 |
  | --- | --- | --- |
  | v1, toute provenance admise en v1 | Valide, contenu identique | Lui-même |
  | v2, provenance XM | Valide | Identique, à l'en-tête de version près |
  | v2, `SIMULATED` | Valide en mode `DEMO` seulement | Aucun : n'existe jamais dans une base `OPERATIONAL` |

- **Aucune modification silencieuse des documents signés** : un document signé (enveloppe Ed25519 ou HMAC) n'est
  jamais réécrit, re-signé, ni converti en v2. Son en-tête garde la version sous laquelle il a été signé.
  - La vérification d'un document archivé se fait contre la version de sa signature, sur une liste fermée de versions
    connues, en lecture seule.
  - L'acceptation opérationnelle d'un nouveau document exige la version courante (ADR 0023, inchangée).
  - Un test prouve qu'un document v1 signé reste vérifiable après le passage en v2, et qu'il n'est ni modifié ni
    re-signé.
- **Préservation des données et des preuves de provenance** :
  - la migration `0003` ne réécrit aucune ligne existante et ne change la provenance d'aucune ligne ;
  - le type d'environnement d'une base existante est choisi explicitement par son exploitant ;
  - la migration refuse de typer une base dont des lignes existantes contrediraient le type demandé, et n'en corrige
    aucune automatiquement : l'écart est exposé, la décision revient au propriétaire ;
  - la migration est réversible sur une base de développement ; sur une base persistante, elle suit la procédure de
    migration (sauvegarde vérifiée, puis application, puis contrôle), et aucune migration déjà appliquée n'y est
    modifiée.
- **Tests anti-contamination** :
  - contrats : chaque combinaison mode × provenance est éprouvée ;
  - base : les déclencheurs sont éprouvés dans les deux types de base ;
  - garde des tests : la construction de `XM_DEMO` est limitée à une liste fermée de fichiers ;
  - intégration (§ 4) : une ligne `SIMULATED` n'entre ni dans les statistiques prospectives, ni dans la porte
    statistique, ni dans les preuves d'un certificat.

### 8. Exigences du propriétaire (2026-12-06) et leur traduction

| Exigence | Où elle est tenue |
| --- | --- |
| Séparation stricte simulation, historique externe, XM démo, XM réel | § 1 (contrats), § 2 (port), § 3 (base) |
| Aucune donnée simulée enregistrée comme observation XM | § 2 (provenance tirée du port seul), § 3 (déclencheurs et refus de démarrer) |
| Évolution versionnée des contrats existants | § 1 et § 7 (version 2, ADR 0022) |
| Compatibilité documentée entre versions | § 7 (tableau, publié avec les contrats v2) |
| Aucune modification silencieuse des documents signés | § 7 (ni réécriture, ni re-signature, ni conversion) |
| Préservation des données historiques et des preuves de provenance | § 7 (migration sans réécriture, écarts exposés) |
| Tests contre la contamination des statistiques et de la qualification prospective | § 4, § 5 et § 7 |

## Conséquences

- Une donnée simulée dit toujours ce qu'elle est, du port à la base, et la base opérationnelle la refuse.
- Plus aucun test n'a besoin d'étiqueter faussement `XM_DEMO` pour exercer la chaîne.
- Le relâchement des sept contrats ne touche ni le mode réel, ni les certificats, ni la provenance obligatoire.
- Coût : une PR de contrats et une migration, toutes deux à la charge de la coordination ; aucun changement pour le
  jalon 1.3, qui peut être intégré tel quel.

## Alternatives écartées

- **Garder les contrats et confiner les objets étiquetés `XM_DEMO` aux tests par convention** : aucune garantie
  vérifiable ; une étiquette fausse qui fuit est indiscernable d'une mesure.
- **Ajouter une provenance `XM_SIMULATED`** : change l'énumération figée partout, et une étiquette qui commence par
  `XM` reste trompeuse.
- **Un champ supplémentaire « synthétique » à côté de `data_origin`** : deux sources de vérité pour la même
  information.
