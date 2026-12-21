# ADR 0044, amendement 1 — Seconde racine `traderia.strategy_runtime`, pour le producteur de stratégie

Statut : Approuvée le 2026-12-21, texte-proprietaire-1135.txt.
Projet v1.1, chantier 2, relu et corrigé par le chantier 1 (auteur de l'ADR 0044), à soumettre au
propriétaire.
L'ADR 0044 reste en vigueur ; cet amendement ajoute une racine et ne retire rien.

Change la carte du dépôt (`CLAUDE.md`) et ajoute ou modifie des contrats `import-linter`.

## Contexte

- Le propriétaire demande un producteur de stratégie en simulation : une stratégie existante, sans réécriture, lit des
  barres `SIMULATED` et dépose des `TradeIntent` dans la file `control.intents`, que lit le service de contrôle.
  Aucun import de `control`, `mt5` ni `vault`. Chaque intention porte sa provenance.
- Le texte commun des chantiers 1 et 2 (v1, `29e364af…`, accordé par la coordination) fixe :
  - la partie pure dans `strategies` ;
  - le port `IntentPublisher` dans `core` ;
  - un adaptateur `storage`, qui fait une transaction sous `tia_strategy` (`trade_intents` puis la file) ;
  - un port `BarSource` dans `core`, lu par un adaptateur `storage` sur un jeu documenté.
  Il manque le **processus** qui assemble ces pièces.
- Aucun paquet existant ne peut l'être sans affaiblir un contrat :
  - `traderia.runtime` n'importe pas `strategies` (contrat « La racine de composition ne touche ni à l'IA, ni aux
    stratégies, ni à l'interface ») ;
  - `strategies` ne dépend que du noyau ;
  - la CLI lit le coffre-fort et importe le contrôle. En faire le processus du producteur mettrait une stratégie et
    l'accès au coffre dans le même paquet, sans contrat pour les séparer : refusé par les chantiers 1 et 2 et par la
    coordination.
- L'ADR 0044 a écarté une seconde racine (candidat B) parce qu'elle ferait **deux lieux d'assemblage à auditer au
  lieu d'un**, partageant `mt5` et `storage`. Ce motif s'applique en partie ici, et il est réduit :
  - la seconde racine n'a accès ni à `mt5`, ni au contrôle, ni au coffre, et elle a un rôle de base distinct ;
  - elle reste un second lieu d'assemblage, autour de `storage`. Ce coût est accepté, parce que l'autre voie
    affaiblirait le contrat 2 de l'ADR 0044 et réunirait `tia_strategy` et `tia_control` dans un même processus ;
  - il est borné par un contrat plus étroit que celui de `traderia.runtime` (§ 2).

## Décision

### 1. Rôle

Un nouveau paquet, `src/traderia/strategy_runtime/`, est la **racine de composition du producteur de stratégie**.

- Il assemble la partie pure de `strategies`, l'adaptateur `IntentPublisher` et l'adaptateur `BarSource` de `storage`,
  avec l'horloge injectée et la configuration.
- **Adaptateurs seulement, aucune décision**, comme `traderia.runtime`. Aucun seuil, aucune règle de risque ni de
  stratégie ne s'y écrit. Une règle vit dans `strategies` (signal), `control` (risque et conformité) ou `storage`
  (transaction) et y est testée.
- Rôle de base : `tia_strategy`. La séparation d'avec le contrôle se fait par processus et par rôle : le producteur
  écrit des intentions, il ne lit ni ne signe jamais une commande.
- Il ne lit aucun secret et n'importe pas `vault`.
- **Accès à la base, simulation seulement** (DEV-SIM ou CI) : `make_engine(settings, role, secrets=None)`, soit
  l'authentification locale sans mot de passe d'une base jetable, que `role_password` (`storage/db/settings.py`)
  réserve à ce cas, « jamais en exploitation ». Aucun secret n'existe, donc aucun n'est lu. `traderia.runtime`
  suit la même règle en simulation (service de contrôle, chantier 1).
- Provenance : `SIMULATED` seulement. Une barre d'une autre provenance est refusée sans intention (partie pure), et une
  base de type SIMULATION refuse toute autre ligne dans `trade_intents` (migration 0003). Le mode est `DEMO`. Le mode
  réel reste inaccessible (ADR 0006).

### 2. Contrats `import-linter`

1. **Aucun paquet n'importe la racine du producteur** (nouveau, `forbidden`). Sources : tous les paquets du contrat
   « Aucun paquet n'importe la racine de composition », plus `traderia.runtime`. Interdit :
   `traderia.strategy_runtime`.
2. **La racine du producteur ne touche ni au contrôle, ni au connecteur, ni au coffre, ni à l'IA** (nouveau,
   `forbidden`). Source : `traderia.strategy_runtime`. Interdits : `control`, `control_service`, `mt5`, `vault`,
   `runtime`, `collect`, `cycles`, `notify`, `api`, `cli`, `agent`, `lab`, `models_gateway`, `sources`. Elle ne peut
   donc importer que `core`, `config`, `storage`, `observability` et `strategies`.
3. **Seul le connecteur importe MetaTrader5** (modifié) : `traderia.strategy_runtime` rejoint ses sources.
4. **Coffre-fort** (modifié) : `traderia.strategy_runtime` rejoint les sources du contrat qui interdit `traderia.vault`.
5. **Aucun paquet n'importe la racine de composition** (modifié) : `traderia.strategy_runtime` rejoint ses sources.

Dix-huit contrats actuels, dont trois modifiés, plus deux nouveaux : vingt.

Le contrat 5 est exigé par le test existant `test_no_package_may_import_the_root` (`tests/unit/test_runtime_root.py`),
qui compare ses sources à l'ensemble des paquets présents moins `traderia.runtime` : avec lui, ce test passe sans
modification. S'il fallait le modifier, ce serait un diff de test existant, soumis à la coordination.

### 3. Point d'entrée

- Une entrée dans `[project.scripts]` : `traderia-strategy-sim = "traderia.strategy_runtime:main"`, nom à confirmer.
- Elle n'ouvre aucune connexion par défaut. Elle ne vise que la base jetable de DEV-SIM ou la base de la CI, jamais
  la base actuelle du propriétaire. Toute exécution reste soumise à l'autorisation du propriétaire.
- **Garde de démarrage.** La racine lit le type de la base (`tia.environment_kind()`, migration 0003, par
  `storage/db/environment.py`) et refuse de démarrer si la base n'est pas de type SIMULATION, ou si la configuration
  vise un autre hôte que celui de DEV-SIM. Elle ne peut donc pas atteindre par erreur la base actuelle du
  propriétaire.
- La CLI ne l'importe pas (contrat 1). Le runbook décrit son lancement.

### 4. Tests exigés

- `lint-imports` vert avec les vingt contrats.
- Garde : `traderia.strategy_runtime` ne définit aucune constante de seuil ni de règle (comme la garde du § 4 de
  l'ADR 0044).
- Unitaires : l'assemblage contre des faux des ports ; intégration de l'adaptateur en CI seulement.
- Garde de démarrage : refus de démarrer sur une base qui n'est pas de type SIMULATION, contre un faux en unitaire
  et en CI ; refus d'un hôte autre que celui de DEV-SIM.
- Provenance : le producteur refuse toute barre qui n'est pas `SIMULATED` (règle 8), testé avec `EXTERNAL_HISTORICAL`
  et avec `XM_DEMO`, le refus qui compte le plus : le producteur n'émet jamais d'intention `XM_DEMO`. Le fichier de
  test rejoint la liste fermée de la garde `XM_DEMO` (aucune donnée `XM_DEMO` construite comme mesure) ; ce diff de
  test existant est soumis à la coordination avant le commit.
- Le pendant de `test_no_package_may_import_the_root` pour `traderia.strategy_runtime` : les sources du contrat 1
  égalent l'ensemble des paquets présents moins `traderia.strategy_runtime`, si bien qu'un paquet nouveau oublié fait
  échouer le test.

## Conséquences

- Deux racines, chacune avec un périmètre fermé : `traderia.runtime` (connecteur, contrôle, base, sous `tia_control`
  et `tia_exec`) et `traderia.strategy_runtime` (stratégies, base, sous `tia_strategy`). Elles ne s'importent pas
  l'une l'autre et ne partagent que `storage`.
- `CLAUDE.md` (carte du dépôt) gagne une ligne, sous celle de `traderia.runtime` ; cette modification revient au
  propriétaire ou à la coordination.
- Risques :
  - **Une décision glisse dans la racine du producteur.** Parade : la garde du § 4 et la règle « adaptateurs
    seulement ».
  - **Le producteur publie en rafale.** Parade : livre prudent fait de ses propres intentions non expirées, une passe
    par barre close, aucun rattrapage (texte commun v1). Le Risk Engine reste le seul juge.
  - **Un second chemin d'exécution.** Il ne produit que des intentions ; elles passent par la même chaîne
    (`TradeIntent` → Risk Engine → Compliance Engine → `OrderCommand` signée → passerelle). Aucun raccourci.

## Alternatives écartées

- **La CLI comme processus du producteur** : une stratégie et l'accès au coffre dans le même paquet ; refusée.
- **Le producteur dans `traderia.runtime`** : il faudrait retirer `strategies` des interdits du contrat 2 de l'ADR 0044,
  donc affaiblir un contrat, et réunir `tia_strategy` et `tia_control` dans un même processus.
- **Aucun processus** : c'est l'état actuel (voie iii du texte commun) ; la partie pure, le port et l'adaptateur sont
  livrés et testés, mais rien ne produit d'intentions hors des tests.

## Limites

- **Hors simulation, l'accès d'une racine à la base est ouvert et interdit pour l'instant.** Aucune racine n'obtient
  un moteur de base en exploitation par cet amendement. Un futur amendement, soumis au propriétaire, dira comment une
  racine obtient un moteur sans lire le coffre.

## Atterrissage

À fixer à l'acceptation. Comme pour l'ADR 0044, `import-linter` refuse un contrat qui nomme un module absent : le
paquet entrerait sur `main` avec l'amendement, réduit à un `__init__.py` fait d'une docstring, avec les contrats et
la garde du paquet vide.
