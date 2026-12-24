# Producteur de stratégie en simulation (ADR 0044, amendement 1)

Le lancement de `traderia-strategy-sim`, ce qu'il vérifie avant sa première passe, ce qu'il écrit et comment
l'arrêter. Code : `traderia.strategy_runtime` (racine), `traderia.strategies.producer` (pas du producteur),
`traderia.storage.shifted_bars` (jeu rejoué à l'heure réelle), configuration `config/ops/strategy-sim.yaml`,
`config/ops/simulation-market.yaml` et un fichier par session, `config/ops/sessions/sim-sNN.yaml`.

**État.** Le marché simulé nomme les deux séries que lit la stratégie livrée, `trend-breakout` 1.1.0 : M15 et D1. Le
démarrage sous `tia_strategy` est éprouvé sur une base jetable (`tests/integration/test_pg_strategy_start.py`) ;
aucune séance continue n'a encore eu lieu. Une série absente **refuse** le démarrage : sinon, le producteur tournerait
sans rien signaler, puis s'arrêterait à la première cassure, le seul moment où la stratégie lit la D1.

Rien ici n'autorise un lancement. Toute exécution, même courte, se fait sur accord explicite, et la première séance est
suivie.

## Ce que fait le producteur

À chaque barre M15 close, il décide une fois et publie ses intentions dans `control.intents`, sous le rôle
`tia_strategy`. Une intention n'est jamais un ordre : elle passe ensuite par le Risk Engine, le Compliance Engine et
une commande signée. Le producteur ne lit ni le coffre, ni une commande, ni le compte du courtier.

- Provenance `SIMULATED` et mode `DEMO` seulement, par construction : aucune configuration ne les change.
- Une barre manquée pendant un arrêt n'est jamais rejouée.
- Livre prudent : une intention publiée et non expirée compte comme une exposition sur son symbole. Ce livre n'est pas
  celui du courtier ; le Risk Engine reste seul juge de l'exposition réelle.

## Prérequis

- Une copie de `main` à jour, dépendances installées (`uv sync --locked --all-extras --group dev`). Toutes les
  commandes se lancent depuis sa racine.
- **DEV-SIM** démarrée : PostgreSQL 16 en conteneur, `127.0.0.1:5436`, base `traderia_sim`, type `SIMULATION`,
  migrée à la tête du code. Les rôles de service y ont `SELECT` sur `public.alembic_version`, un droit posé par
  l'administrateur de DEV-SIM et qu'aucune migration ne donne.
- **Le jeu M15** dans `data/sim/sim-mvp-eurusd-m15-direct/1.0.0/` (dossier non versionné), copié tel quel depuis la
  copie où il a été généré. Son `dataset.json` porte le générateur, sa version, la graine et tous les paramètres. Son
  empreinte est celle de `simulation-market.yaml` ; une autre est refusée.
- **La série D1** dans `data/sim/sim-mvp-eurusd-d1-direct/1.0.0/`, copiée de même. Elle est agrégée de ce jeu M15
  (`lab/backtest/daily_export.py`), sur une journée qui commence à 17 h à New York : 652 journées. Une nouvelle
  agrégation donnerait les mêmes barres, mais une autre empreinte, car les fichiers portent l'instant d'écriture.

## Lancement

```powershell
uv run traderia-strategy-sim config/ops/sessions/sim-s01.yaml
```

Le premier argument est **obligatoire** : le fichier de la session, qui nomme le compte des intentions, de `sim-s01` à
`sim-s99`. Le service de contrôle lit le même fichier. Pour une nouvelle session, créer un fichier de plus, dont le nom
est celui du compte. Le compte `sim-fake` est celui qui a généré les barres ; il ne porte jamais une session.

La configuration est `config/ops/strategy-sim.yaml`, et `simulation-market.yaml` dans le même dossier. Un autre chemin
peut être passé en second argument : le fichier du marché est toujours lu à côté de lui.

### Ce qu'il vérifie, dans l'ordre, avant sa première passe

1. **Configuration** : le fichier de la session, dont le nom est celui du compte, puis les deux autres, champs inconnus
   refusés. Le fichier de la stratégie ne répète rien du marché.
2. **Base** (`storage/db/simulation.py`) : hôte, port, nom et `sslmode` de DEV-SIM ; puis, connecté : nom de la base,
   rôle, type `SIMULATION` et révision du schéma égale à la tête du code. Le refus nomme chaque écart, jamais la
   valeur lue.
3. **Intentions encore valables** du compte, relues dans `tia.trade_intents` seulement. Le rôle de la stratégie ne
   lit pas les commandes (migration 0014).
4. **Jeux** : descripteur conforme, provenance `SIMULATED`, fichiers et empreintes du descripteur, empreinte du
   contenu égale à celle de la configuration.
5. **Séries** : chaque unité lue par la stratégie a au moins une barre close, de provenance `SIMULATED`, pour chaque
   symbole.

Le moindre échec arrête le processus avant toute intention.

## Ce qu'il écrit

- `tia.trade_intents` et la file `control.intents` : chaque intention et son message, dans une seule transaction.
- Journal structuré (JSON) : `producer_started` (stratégie, compte), puis `intent_published` (identifiant, symbole,
  sens, provenance).

Aucun secret, aucun montant, aucune donnée de XM.

## Arrêt et reprise

- Arrêt : Ctrl+C dans sa fenêtre, avant de demander l'arrêt du service de contrôle. Une publication en cours est
  atomique : l'intention et son message sont écrits ensemble, ou pas du tout.
- Reprise dans la même session : il relit les intentions encore valables de ce compte et repart de la dernière barre
  close. Les barres manquées pendant l'arrêt ne sont pas rejouées.
- Une erreur de publication arrête le processus : aucune reprise silencieuse.

## Refus au démarrage

- `the following arguments are required: session` : fichier de la session non donné.
- `… non conforme à SimulationSession` ou `nom du fichier différent de la session` : compte hors de `sim-s01` à
  `sim-s99`, ou fichier au nom d'une autre session.
- `base de simulation refusée : …` : la cible n'est pas DEV-SIM, ou sa révision n'est pas la tête du code. Ne rien
  forcer : vérifier la base et la copie de `main`.
- `lecture impossible (…)` : DEV-SIM arrêtée, ou droit `SELECT` absent sur `public.alembic_version`. Voir
  l'administrateur de DEV-SIM.
- `jeu M15 : descripteur absent ou non conforme` : dossier du jeu absent sous `data/sim`. Copier le jeu (prérequis).
- `empreinte d'un jeu différente de celle de la configuration` : autre version du jeu. Reprendre le jeu nommé, jamais
  changer l'empreinte.
- `aucun jeu pour l'unité …` : série absente de la configuration. Reprendre `simulation-market.yaml` tel que livré.
- `aucune barre close … : la stratégie lit cette série` : série vide pour ce symbole, ou instant hors du jeu. Vérifier
  le jeu et le décalage.

## Limites

- **Heures.** Le jeu est rejoué décalé de `shift_weeks` semaines : jour de semaine et heure UTC gardés. L'heure du
  serveur ne l'est pas les semaines où New York n'a pas changé d'heure aux mêmes dates les deux années (une heure
  d'écart, non corrigée).
- **Journée.** 17 h à New York est une hypothèse, admise pour des jeux `SIMULATED` seulement. La journée du serveur XM
  n'est pas mesurée.
- **Résultats.** Prix inventés : un gain ou une perte n'est pas un résultat de marché. `SIMULATED` reste visible sur
  chaque ligne.
- **Fin de semaine.** Le marché simulé ferme comme le vrai : aucune barre close, donc aucune intention, du vendredi
  soir au dimanche soir (UTC).
- **Fin du jeu.** Il couvre jusqu'au 31/12/2024, soit le 28/12/2027 une fois décalé de 156 semaines. Au-delà, plus
  aucune barre.
