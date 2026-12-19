# ADR 0044 — Racine de composition `traderia.runtime`

Statut : **acceptée** le 2026-12-17 par le propriétaire (« ADR-R OUI », point de la coordination du 2026-12-17 à
07:45 UTC). Texte approuvé : projet v1 du chantier 1, SHA-256 `60afad1d…ea16b`. Seuls l'en-tête et la section
« Atterrissage » sont ajoutés ; la décision est inchangée.

Change la carte du dépôt (`CLAUDE.md`) et ajoute quatre contrats `import-linter`.

## Contexte

- `traderia.control_service` juge les entrées et tient le registre (jalon 1.7). Il lit le monde par des ports :
  `BrokerFactsPort`, `ControlFactsPort`, `RegisterFactsPort`, `RegisterPort`, `HorizonPort`, entre autres
  (`control_service/ports.py`). Sur `main` (e016c99), aucun de ces ports n'a d'implémentation réelle : seuls existent
  les faux des tests (`tests/control_service_support.py`, `tests/control_path_support.py`).
- Les contrats actuels interdisent toute implémentation dans un paquet existant :
  - `control_service` n'importe ni `mt5`, ni `storage`, ni `collect`, ni `vault` ;
  - `collect` n'importe pas `control`, et `control` n'importe pas `collect` ;
  - **aucun** paquet listé n'importe `control_service`, la CLI comprise (« Aucun paquet n'importe le service de
    contrôle »).
- `import-linter` suit aussi les imports **indirects**. Un paquet qui importerait une racine important elle-même
  `control_service` violerait donc ce dernier contrat. La CLI ne peut pas lancer la racine en l'important.
- Le producteur de `SymbolMeasures` (fonction pure, dans `traderia.control.risk.measures`, accepté par la coordination)
  a besoin d'un appelant. Cet appelant lit le résultat de la collecte (chantier 5) et les transactions du compte, puis
  passe des valeurs simples à la fonction pure.

## Décision

### 1. Rôle

Un nouveau paquet, `src/traderia/runtime/`, est la **racine de composition** du service.

- Il implémente les ports de `control_service` avec `mt5`, `storage`, `collect`, `control` et `cycles`, puis assemble
  `control_service`. Il pourra plus tard assembler aussi la passerelle et le gardien, dans la même racine.
- **Adaptateurs seulement, aucune décision.** Il convertit, lit et transmet. Aucune règle de risque, de conformité ni
  de comptabilité ne s'y écrit. Un seuil, un âge ou un refus vit dans `control` ou `control_service` et y est testé.
- Il ne lit aucun secret. `traderia.mt5` lit lui-même le coffre-fort ; la racine ne reçoit ni ne transmet de secret.

### 2. Contrats `import-linter` à ajouter ou modifier

1. **Aucun paquet n'importe la racine** (nouveau, `forbidden`). Sources : `core`, `config`, `vault`, `storage`,
   `observability`, `mt5`, `control`, `control_service`, `strategies`, `cycles`, `notify`, `api`, `cli`,
   `models_gateway`, `sources`, `agent`, `lab`, `collect`. Interdit : `traderia.runtime`.
2. **La racine ne touche pas à l'IA** (nouveau, `forbidden`). Source : `traderia.runtime`. Interdits : `agent`, `lab`,
   `models_gateway`, `sources`, `strategies`, `api`.
3. **Seul le connecteur importe MetaTrader5** (modifié) : `traderia.runtime` rejoint ses sources.
4. **Coffre-fort** (modifié) : `traderia.runtime` rejoint les sources du contrat qui interdit `traderia.vault`.

Les seize contrats actuels restent inchangés par ailleurs.

### 3. Point d'entrée

- Une entrée dans `[project.scripts]`, à côté de `traderia = "traderia.cli:main"` : `traderia-runtime =
  "traderia.runtime:main"`, nom à confirmer.
- La CLI ne l'importe pas (contrat 1). Le runbook décrit son lancement.
- Le point d'entrée n'ouvre aucune connexion par défaut. Toute connexion à un compte reste soumise à l'autorisation
  du propriétaire (`CLAUDE.md`, « Arrête-toi et demande avant »). Le mode réel reste inaccessible (ADR 0006).

### 4. Tests exigés

- Contrats : `lint-imports` vert avec les quatre contrats.
- Unitaires : chaque adaptateur est testé contre le `FakeBroker` et une base de test ; aucune décision n'est testée
  dans la racine, puisqu'il n'y en a pas.
- Une garde : un test vérifie que `traderia.runtime` ne définit aucune constante de seuil ni de règle.

## Conséquences

- Un seul endroit où les paquets se rejoignent : la lecture de la sécurité de l'assemblage se fait en un lieu.
- `CLAUDE.md` (carte du dépôt) et `docs/REFERENCE.md` gagnent une ligne. Ces modifications reviennent au propriétaire
  ou à la coordination, pas au chantier.
- Risques :
  - **La racine grossit** avec les lots. La règle « adaptateurs seulement » et la garde du § 4 la contiennent.
  - **Une décision glisse dans un adaptateur** (par exemple, un zéro mis à la place d'une mesure absente). Parade : un
    adaptateur rend `None` pour une lecture absente, jamais une valeur par défaut, comme les ports l'exigent.
  - **Le point d'entrée est un nouveau chemin d'exécution.** Il passe par la même chaîne (`TradeIntent` → Risk Engine
    → Compliance Engine → `OrderCommand` signée → passerelle). Aucun mode de contournement.

## Alternatives écartées

- **Candidat B : `traderia.control_wiring`**, limité aux adaptateurs du service de contrôle et à son point d'entrée,
  avec les mêmes contrats, plus l'interdiction de `notify` et de `cycles`. Son périmètre est plus étroit et facile à
  relire. Il est écarté parce que la passerelle et le gardien demanderaient une seconde racine, et que deux racines
  devraient partager l'accès à `mt5` et à `storage` : deux lieux d'assemblage à auditer au lieu d'un.
- **Un sous-paquet de `control_service`** (`control_service.wiring`) : impossible. Un contrat `forbidden` couvre aussi
  les sous-paquets de ses sources ; il faudrait affaiblir le contrat du service de contrôle.
- **La CLI comme racine** : impossible sans retirer la CLI du contrat « Aucun paquet n'importe le service de
  contrôle », donc sans affaiblir un contrat. La CLI reste un outil d'administration.
- **Un contrat du noyau `SpreadReference`** pour faire passer la mesure de la collecte au contrôle : écarté par la
  coordination le 2026-12-17. Il changerait un contrat figé ; des valeurs simples suffisent.

## Atterrissage (2026-12-17)

- import-linter refuse un contrat qui nomme un module absent (« Module 'traderia.runtime' does not exist »). Le paquet
  entre donc sur `main` avec cette ADR, réduit à `src/traderia/runtime/__init__.py` : une docstring, ni import, ni
  `main`, ni constante. Choix de la coordination, le 2026-12-17.
- Les quatre contrats du § 2 entrent avec lui : deux nouveaux et deux modifiés, soit dix-huit contrats au total.
- Aucun point d'entrée dans cette PR : `traderia-runtime` (§ 3) arrivera avec le premier adaptateur.
- `tests/unit/test_runtime_root.py` garde le paquet vide (un seul fichier, une docstring seule) et vérifie les quatre
  contrats. La garde du paquet vide se lève dans la première PR d'adaptateurs, avec l'accord de la coordination.
- `tests/unit/test_control_service_imports.py` exclut la racine de deux comparaisons : le service n'importe pas la
  racine (contrat 1), et la racine sera seule à l'importer.
- La ligne de la carte du dépôt (`CLAUDE.md`) est posée dans cette PR, sur la décision du propriétaire (point du
  2026-12-17 à 07:45 UTC, § 3). `docs/REFERENCE.md` n'est pas modifié.
- PR suivantes, séparées : d'abord les ports dont le premier ordre a besoin, puis le producteur de `SymbolMeasures`.
  L'âge maximal des mesures (86 400 s, `config/control/assembly_limits.yaml`) est une question présentée à part.
