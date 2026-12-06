# ADR 0028 — Comportement à l'objectif atteint et aux limites de perte

Statut : proposée, 2026-12-06. Principe validé par le propriétaire le 2026-12-06 ; acceptation au point d'arrêt du jalon 1.0
(gel des contrats).

Numérotation reconstituée : le texte d'origine d'une ADR 0026 évoquée dans l'audit en ligne n'a jamais été transmis ;
cette ADR ne prétend pas le reproduire (voir `docs/reports/2026-12-06-audit-claude-code-online.md`, C.3).

Précise les ADR 0020 et 0021.

## Contexte

Le propriétaire veut un comportement configurable à l'atteinte d'un objectif, sans que l'agent reste bloqué jusqu'à
son intervention ; à l'inverse, la limite globale de perte ne doit permettre aucune reprise automatique. Objectifs,
cycles, reporting, horizons, durées de détention et fenêtres de qualification sont des notions distinctes.

## Décision

- **Objectif atteint** (`ProfitTargets.on_target`) : `CONTINUE`, `REDUCE_EXPOSURE`, `SECURE_PART`, `KEEP_GAINS`,
  `PAUSE_NEW_ENTRIES` (reprise automatique après `pause_hours`, de 1 à 168), `WAIT_NEXT_PERIOD` (reprise au début
  du cycle suivant ; refusé avec un fonctionnement continu). `PROPOSE_WITHDRAWAL` n'est jamais automatique : le
  système notifie, le propriétaire décide et agit lui-même. Aucune option ne bloque l'agent jusqu'à une intervention.
- L'objectif est détecté sur l'équité valorisée au marché, mais le `TargetEvent` distingue solde et latent ; seul le
  solde au-dessus de la référence peut être présenté comme retirable (`withdrawable_at_most`).
- **Limite de perte du cycle** : `FinancialCycle.resume_after_loss_limit`, par défaut `OWNER` (reprise sur décision
  du propriétaire) ; `NEXT_CYCLE` permet la reprise au cycle suivant et n'existe pas en fonctionnement continu.
- **Budget global de perte** : une fois atteint, aucune reprise automatique, quel que soit le réglage du cycle ; seul
  un nouveau mandat signé, soumis au délai de 24 heures (ADR 0023), rouvre les entrées. Il n'est remis à zéro ni par
  une fin de cycle, ni par une remise à niveau virtuelle, ni par un dépôt (ADR 0025).
- Aucune échéance de cycle ne ferme une position ni n'augmente le risque (ADR 0020, règle absolue 12).

## Conséquences

Le gestionnaire de cycles applique ces options aux jalons 1.6 et suivants ; les contrats refusent dès maintenant les
combinaisons incohérentes (`tests/contract/test_cycles.py`).

## Alternatives écartées

Arrêt obligatoire à l'objectif (bloquerait l'agent) ; reprise automatique après la limite globale (contraire à la
décision du propriétaire).
