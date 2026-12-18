# ADR 0047 — Déclaration structurée du témoin aléatoire dans `ExperimentSpec` (critère R7)

Statut : **proposée** le 2026-12-18. Le propriétaire a donné son accord le 2026-12-18 à 07:10 (« ADR 0047 : OUI pour
l'adoption de la solution structurée, après les vérifications prévues », texte SHA-256
`d9cf251f46edd2979035f504d3cc356f352a8f70800952022d3c29f0055a899e`). Sa fusion par le propriétaire vaut adoption.

- **Origine :** texte du propriétaire du 2026-12-17 à 23:51 : « Pour R7, conserver la solution actuelle pendant le
  développement, mais prévoir une représentation structurée avant son utilisation dans une décision statistique
  scellée. »
- **Relations :** complète les ADR 0035 (gel des contrats du laboratoire) et 0022 (évolution des contrats), ainsi que
  le protocole de validation v2 approuvé par le propriétaire (`docs/lab/validation.md`, version 2). Modifie le contrat
  figé `ExperimentSpec`.

## Contexte

- **R7 en v2 :** le critère de rejet R7 exige que les paramètres du témoin aléatoire soient fixés dans la
  spécification avant l'essai. Le témoin employé doit ensuite avoir exactement cette configuration.
- **Le contrat n'a pas de champ pour eux.** `ExperimentSpec` est figé par l'ADR 0035.
- **Solution intérimaire.** Depuis l'incrément A de la validation v2, la déclaration est une ligne unique de
  `failure_criteria`, au format fermé :
  `R7 témoin : {"lookback": 20, "probability": "0.05", "stop_ranges": "2", "target_ranges": "2", "timeframe": "M15"}`.
  - Code : `lab/validation/declaration.py`.
  - Elle est scellée, parce que `failure_criteria` entre dans `spec_sha256`.
  - Mais c'est du texte dans un champ libre : sa structure ne se lit pas dans le contrat ni dans les schémas, seulement
    dans le code du laboratoire.
- **Le propriétaire demande une forme structurée** avant que R7 ne serve une décision statistique scellée (séance du
  segment final, R8).
- **Faits techniques qui guident la décision :**
  - `spec_sha256` est l'empreinte de la forme canonique non signée de `ExperimentSpec.model_dump()`, sans ce champ
    (`lab/registry/canonical.py`, `spec_digest`). Tout champ présent dans `model_dump()` entre dans l'empreinte, même
    à `None`.
  - Le registre conserve la spécification entière dans `lab.experiments.payload` (jsonb) et son empreinte dans
    `payload_sha256`. Les déclencheurs de la base ne lisent dans `payload` que `datasets` et `spec_sha256`.
  - `ExperimentSpec` n'est pas un document signé. Son `CONTRACT_VERSION` n'entre dans aucune enveloppe de signature
    (`core/signing.py` ne l'emploie que pour les documents signés).
  - Pydantic 2.14 (épinglé) offre `Field(exclude_if=...)`, qui retire un champ de `model_dump()` selon sa valeur.

## Décision

### 1. Un nouveau contrat `RandomWitnessDeclaration`

Il vit dans `core/contracts/lab.py`. C'est un `ContractModel` : immuable, champs inconnus refusés.

| Champ | Type | Règle |
| --- | --- | --- |
| `timeframe` | `Timeframe` | unité de `core/contracts/market.py` |
| `lookback` | `int` | au moins 1 ; un booléen est refusé |
| `probability` | `Decimal` | dans ]0, 1] |
| `stop_ranges` | `Decimal` | strictement positif |
| `target_ranges` | `Decimal \| None` | strictement positif, ou absent (pas d'objectif) |

- Une méthode du laboratoire (pas du contrat) rend la configuration du `RandomWitness` correspondant, au même format
  que la ligne actuelle (`DeclaredWitness.config()`) : une configuration déclarée a la même empreinte quelle que soit
  la forme qui la porte.
- Il entre dans la liste des contrats figés `FROZEN_V1`, qui alimente l'export des schémas.

### 2. Un champ facultatif `ExperimentSpec.random_witness`

- Déclaration : `random_witness: RandomWitnessDeclaration | None = Field(default=None, exclude_if=lambda v: v is None)`.
- **Omis de toute forme sérialisée quand il vaut `None`.** `model_dump()`, la forme canonique, `payload` et
  `spec_sha256` d'une spécification sans témoin restent identiques, octet pour octet, à ce qu'ils sont aujourd'hui.
  Aucune empreinte enregistrée ne bouge, et `check_request`, qui recalcule `spec_sha256`, accepte toujours une
  spécification existante.
- **Présent, il entre dans `spec_sha256`** à l'enregistrement, comme tout autre champ : la déclaration est gelée avant
  l'essai, sans dispositif nouveau.
- Il ne s'applique qu'à un `STRATEGY_BACKTEST`. Pour un autre type d'expérience, le contrat le refuse.

### 3. Montée de version

- `ExperimentSpec.CONTRACT_VERSION` passe de 1 à 2, avec un commentaire qui cite cette ADR. Le contrat n'étant pas
  signé, la montée ne casse aucune signature : elle marque l'évolution de la forme, comme l'exige l'ADR 0035.
- `RandomWitnessDeclaration` naît en version 1.
- Schémas régénérés (`scripts/export_schemas.py`) :
  - `schemas/ExperimentSpec.schema.json` gagne la propriété facultative `random_witness` ;
  - `schemas/RandomWitnessDeclaration.schema.json` est nouveau.

### 4. Aucune migration

- Le champ vit dans `payload` (jsonb), qu'aucun déclencheur ne lit pour lui.
- Un `payload` enregistré sans le champ se relit tel quel : `random_witness` vaut `None`.
- Aucune table, aucune colonne, aucun déclencheur ne change.

### 5. Règles de lecture de R7

| Spécification | Exploration (R7 dans la décision, incrément A) | Décision scellée (confirmation, R8) |
| --- | --- | --- |
| `random_witness` seul | R7 se juge sur le champ structuré | admise |
| Ligne de `failure_criteria` seule | R7 se juge sur la ligne, comme aujourd'hui, pendant le développement | **non admise** : la confirmation reste `INCONCLUSIVE`, « R7 : déclaration du témoin non structurée » ; jamais `SUPPORTED` ni `NOT_SUPPORTED` sur la foi de la ligne |
| Les deux | elles doivent être identiques (même configuration du témoin), sinon R7 **rejette** : un témoin déclaré deux fois différemment n'est pas déclaré | admise si elles sont identiques |
| Aucune | R7 rejette (« paramètres du témoin absents »), comme aujourd'hui | non admise |

- **« Admise » s'entend de la finaliste.** R7 se juge à l'exploration. Une finaliste n'entre dans une décision scellée
  que si sa décision d'exploration est `SUPPORTED` et que R7 y a été jugé sur la forme structurée. La décision
  d'exploration consigne la forme lue dans ses métriques (`witness_declaration` : `random_witness` ou
  `failure_criteria`).
- **Avant l'adoption,** aucune spécification ne peut porter le champ. Toute confirmation v2 reste donc `INCONCLUSIVE`
  avec cette raison ; c'est ce que fait l'incrément B de la validation v2.
- **Levée de ce verrou : deux conditions.** Le code de cette ADR ne suffit pas. Le propriétaire exige aussi qu'aucune
  lecture du segment scellé ne puisse réutiliser un ancien lot d'exposition (`batch_id`), y compris après cette ADR
  (texte du 2026-12-18 à 07:10). Le verrou ne se lève qu'avec les deux : le code de cette ADR, et une garde du
  registre qui refuse une exposition sous un lot déjà employé.
- **Le retrait de la ligne** (refus de la ligne seule, même en exploration) n'est pas décidé ici. Ce serait une
  décision distincte du propriétaire.

### 6. Tests exigés

- **Empreinte épinglée, avant et après.** Une spécification de référence sans témoin a plusieurs valeurs épinglées
  en dur dans le test, toutes calculées sur `main` avant le changement puis vérifiées identiques après :
  - son `spec_sha256` ;
  - sa forme canonique (`unsigned_canonical_json`), qui est le texte exact écrit dans `lab.experiments.payload`, et
    son empreinte (`payload_sha256`) ;
  - ses formes `model_dump(mode="python")`, dont la forme canonique est tirée, et `model_dump(mode="json")` /
    `model_dump_json()`, la forme JSON du modèle : aucune ne contient la clé `random_witness`.
- **Champ présent :** il change l'empreinte, entre dans la forme canonique et survit à un aller-retour JSON.
- **Ancien `payload` sans la clé :** il se relit, avec `random_witness` à `None`.
- **Contrat :**
  - chaque règle du tableau du § 1 a un cas de refus ;
  - un champ inconnu est refusé ;
  - le champ est refusé hors d'un `STRATEGY_BACKTEST`.
- **Équivalence :** la configuration tirée du champ est égale à celle d'un `RandomWitness` construit avec les mêmes
  paramètres, et à celle de la ligne équivalente.
- **Lecture de R7 :** les quatre lignes du tableau du § 5, en exploration et pour l'admission à la décision scellée.
- **Contrats et schémas :**
  - les tests de `tests/contract` sur les contrats figés incluent `RandomWitnessDeclaration` ;
  - l'export des schémas est à jour ;
  - `CONTRACT_VERSION` de `ExperimentSpec` vaut 2.
- **Preuves :** suite complète sur jeton (contrat figé et schémas, exception de la règle « une preuve par SHA »),
  plus la CI.

### 7. Ordre

1. Cette ADR, dans une PR de documentation seule. Sa fusion par le propriétaire vaut adoption.
2. Après l'adoption, le code dans une PR distincte : contrat, schémas, lecture de R7. Tests d'abord, suite complète
   sur jeton.
3. La levée du verrou des décisions scellées attend aussi la garde du registre contre la réutilisation d'un lot
   (§ 5).

## Conséquences

- R7 repose sur un champ typé, visible dans le contrat et dans les schémas, scellé par `spec_sha256`.
- Aucune empreinte existante ne change, aucune migration n'est nécessaire, aucune donnée enregistrée n'est réécrite.
- Les décisions scellées de la validation v2 deviennent possibles, et seulement pour une finaliste dont R7 a été jugé
  sur la forme structurée.
- Le laboratoire garde, pendant le développement, deux formes de déclaration, avec une règle de concordance.
- Toute autre évolution de `ExperimentSpec` passera encore par une ADR.

## Alternatives écartées

- **Une déclaration typée à part** (contrat `WitnessDeclaration` citant `experiment_id` et `spec_sha256`, sans
  toucher `ExperimentSpec`).
  - La spécification ne cite pas la déclaration. Pour garantir qu'elle précède l'essai, il faudrait une table et un
    déclencheur d'ordre temporel, donc une migration, ou bien remettre l'empreinte de la déclaration dans une ligne de
    texte.
  - R7 devrait en plus rapprocher deux objets.
  - Le nouveau contrat demanderait de toute façon une ADR.
- **Garder la ligne de texte pour les décisions scellées.** C'est contraire à la demande du propriétaire : la
  structure ne serait connue que du code, pas du contrat.
- **Un champ présent à `None` dans la forme canonique.** Il changerait le `spec_sha256` et le `payload_sha256` de
  toute spécification existante. Le registre et `check_request` refuseraient alors les expériences déjà
  préenregistrées.
