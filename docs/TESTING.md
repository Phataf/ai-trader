# Stratégie de tests

Objectif : prouver, avant chaque porte, que le système ne peut pas faire ce qui lui est interdit, qu'il fait
correctement ce qu'on lui demande, et qu'il se rétablit des pannes sans ordre en double ni position sans stop.

## 1. Niveaux

| Niveau | Marqueur | Ce qui est prouvé | Outils | Où |
| --- | --- | --- | --- | --- |
| Contrats | `contract` | Invariants des messages, signatures, provenance, schémas publiés, exemples de configuration valides | pytest, Pydantic, schémas JSON | Partout, CI |
| Unitaires | `unit` | Logique pure : taille, arrondi, marge, registre virtuel, débits, règles de conformité, machines à états | pytest, horloge figée | Partout, CI |
| Propriétés | `property` | Pour des milliers de cas générés : le risque ne dépasse jamais le mandat, le volume est un multiple du pas, une commande ne donne jamais deux ordres, le capital de dimensionnement reste plafonné, aucune fin de cycle ne ferme de position | Hypothesis | Partout, CI |
| Intégration | `integration` | Chaîne complète avec `FakeBroker` et une base PostgreSQL de test : intention, décisions, commande, exécution, réconciliation, audit | pytest, PostgreSQL éphémère | Partout, CI |
| Pannes | `fault` | Coupure réseau, arrêt brutal à chaque étape, redémarrage avec positions ouvertes, rejet du courtier, latence, base indisponible | FakeBroker programmable, arrêts injectés | Partout, CI |
| Sécurité | `unit`, `integration` | Refus du réel, signatures, rôles de base, secrets absents des journaux, frontières de modules, injections | lint-imports, gitleaks, tests dédiés | Partout, CI |
| Démo | `demo` | Comportement réel de MT5 et de XM : noms de symboles, modes de remplissage, codes de retour, latences, recette de la porte 1 | Terminal MT5 réel, compte de démo XM | VPS uniquement |
| Gardien | manuel + testeur | Battement de cœur, verrou, fermeture, export du calendrier | Testeur de stratégies MT5, procédure écrite | VPS |
| IA (lots 2 et 3) | `integration` + expériences | Validité des sorties, refus hors mandat, résistance aux injections, coûts et latences, calibration | Modèle factice en CI ; évaluations réelles par le laboratoire, sous budget | CI et VPS |
| Interface (lot 4) | `integration` + bout en bout | Authentification par passkey, réauthentification, CSRF, absence d'opération sensible hors interface | Playwright | CI et VPS |

## 2. Règles

- Le réseau est coupé dans les tests (pytest-socket), sauf la boucle locale.
- Aucun test ne vise un compte réel ; les tests `demo` exigent `--demo-account=xm-demo-...` et Windows.
- Aucun appel à un vrai modèle d'IA dans les tests automatiques ; modèle factice déterministe.
- Horloge figée ou injectée ; aucune dépendance à l'heure réelle ni au fuseau de la machine.
- Données fictives réservées aux tests techniques ; aucune conclusion de rentabilité n'en est tirée.
- Un test qui échoue est corrigé à la cause ; le désactiver exige l'accord écrit du propriétaire dans la PR.
- Couverture : au moins 85 % au global (`fail_under`), 95 % des branches sur `traderia.control` et sur la machine à
  états de la passerelle (`src/traderia/mt5/gateway*`), vérifiés en CI par `scripts/check_branch_coverage.py` à partir
  de `coverage.json`. Tant qu'un composant critique ne contient aucune branche (avant son jalon), le script le signale
  « en attente » sans échouer ; dès qu'il en contient, le seuil s'applique. Tests de mutation (mutmut) sur le
  dimensionnement du Risk Engine avant la porte technique.
- Typage : mypy strict sur `src/traderia`, `tests` et `scripts`. Les tests de contrat construisent leurs objets par
  `tests/factories.py` (typé) ; les propriétés de forme canonique et de signature sont vérifiées avec Hypothesis.
- Cohérence de l'outillage, vérifiée par `tests/contract/test_versioning.py` : version du paquet, CHANGELOG, version de
  ruff identique dans `uv.lock` et `.pre-commit-config.yaml`, actions GitHub épinglées par empreinte de commit et
  `uv sync --locked` en CI.

## 3. Cycles et notions de temps (ADR 0020 et 0021)

Le gestionnaire de cycles se teste avec une horloge injectée qui fait défiler des semaines, des mois et des années :

- pour chaque type de cycle (hebdomadaire, mensuel, personnalisé, continu) et des durées générées, les fenêtres
  d'évaluation (`EvaluationWindows`) restent identiques : une porte technique de 20 jours de marché ne devient jamais
  « 4 mois » parce que le cycle est mensuel ;
- une position ouverte à la fin d'un cycle, d'une semaine ou d'un mois reste ouverte ; seuls la stratégie, le stop, le
  mandat, les horaires de marché, les règles de détention et l'arrêt d'urgence la ferment ;
- fin anticipée à l'objectif ou à la limite de perte : nouvelles entrées suspendues, positions gérées, `TargetEvent` et
  proposition émis, aucun mouvement de fonds ;
- en réel simulé, aucune remise à niveau automatique ; en démo, remise à niveau du registre virtuel seulement si le
  mandat signé la prévoit ;
- le risque par trade, la fréquence et l'exposition ne dépendent ni de la distance à un objectif ni du temps restant
  avant la fin d'un cycle (tests de propriétés : mêmes décisions à 1 jour ou à 20 jours de l'échéance) ;
- les changements d'heure, les jours fériés et les fins de mois tombant un week-end sont couverts par des cas dédiés.

## 4. Le faux terminal (`FakeBroker`)

Implémente le port courtier du connecteur avec un état en mémoire : comptes (démo ou réel simulé, pour tester les
refus), symboles avec caractéristiques réalistes (tailles minimales, pas, niveaux de stop, modes de remplissage),
prix rejoués depuis des fichiers de test, exécution au marché avec glissement paramétrable, ordres en attente,
positions, historique. Scénarios programmables : codes de retour (requote, prix changé, marché fermé, volume
invalide, mode de remplissage non supporté, trading automatique désactivé, délai dépassé), déconnexion à un instant
donné, réponse perdue après exécution, exécution partielle, latence. Il sert aux tests d'intégration et de pannes, et
reste fidèle aux comportements observés en démo (les écarts découverts en démo deviennent des scénarios).

## 5. Tests de pannes du lot 1

| Panne | Attendu |
| --- | --- |
| Arrêt du connecteur juste après `SENDING` | Au redémarrage : réconciliation, ordre retrouvé ou commande `FAILED` ; jamais deux ordres |
| Réponse perdue après exécution | `UNKNOWN`, puis ordre retrouvé par commentaire ; compte rendu `FILLED` |
| Coupure réseau de 10 minutes | Reconnexion avec attente croissante ; pause et alerte après 5 reconnexions en 10 minutes ; rattrapage de collecte |
| Redémarrage du VPS avec positions ouvertes | Services relancés ; réconciliation complète avant tout nouvel ordre ; positions intactes avec leurs stops |
| Terminal fermé | Alerte ; aucune commande envoyée ; reprise propre |
| Base indisponible | Plus aucune entrée ; positions protégées par leurs stops et le gardien ; alerte |
| Signature de commande invalide | Commande refusée, alerte de sécurité |
| Mode du compte différent de la configuration | Démarrage refusé, alerte critique |
| Position sans stop découverte | Fermeture, alerte critique |
| Arrêt d'urgence pendant un envoi | Aucune nouvelle entrée après l'arrêt ; état cohérent |

## 6. Recette en démo (porte 1)

Campagne d'au moins 300 ordres de recette à la taille minimale, sur au moins cinq jours de marché, dans les limites
de débit, avec les pannes du tableau précédent provoquées sur le vrai terminal. Rapport : `docs/reports/gate-1.md`
(commandes exécutées, résultats, journaux, écarts, faits XM relevés). Critères : `docs/ACCEPTANCE.md`.

## 7. Reproductibilité de la recherche

`research/sim_v2/run_all.py` et `research/sim_v3/run_all.py` doivent reproduire les résultats publiés à l'identique
(empreintes des données vérifiées, graines fixes). Un test du laboratoire (lot 2) relance une version réduite et
compare les empreintes des résultats.

## 8. Commandes

```bash
uv run pytest -m "not demo"                         # tout sauf la démo
uv run pytest -m "contract or unit or property"     # rapide
uv run pytest -m fault                              # pannes
# Essais demo (-m demo) : jamais sans un accord distinct du propriétaire pour cet essai-là, compte de DÉMO seulement
uv run lint-imports && uv run mypy && uv run ruff check .
```

Un essai de démo nomme toujours le fichier que le propriétaire a accordé : sans nom, `-m demo` lance tous les essais sur
terminal, dont `tests/demo/test_mt5_timestamps.py`, qui demande un accord distinct.
