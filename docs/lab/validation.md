# Validation statistique du laboratoire (jalon 2.4)

Paquet `traderia.lab.validation`. Plan validé par le propriétaire le 2026-12-07 : `docs/lab/jalon-2.4-plan.md`.
Document complété incrément par incrément ; la version finale accompagne la PR 2.4.

## 1. Fenêtres chronologiques (`splits.py`)

### Hypothèse H-VAL-01 : jours de trading

Un jour de trading est une **date UTC qui porte au moins une barre du jeu de données**. Le laboratoire n'invente
aucun calendrier de marché : il compte les jours que les données montrent. Conséquences connues :

- un jeu en barres intrajournalières dont la séance commence le dimanche soir UTC (forex) compte ce dimanche comme un
  jour de trading court ; l'embargo, compté en jours, est alors un peu plus court en durée. Construire le calendrier
  depuis des barres `D1` du même jeu évite ce cas ;
- un jour sans barre (jour férié, trou de données) ne compte pas.

Cette règle sera remplacée par le calendrier des séances XM quand le chantier 1 fournira des horaires mesurés, avec
leur provenance (rien n'est importé avant le reçu de provenance du jalon 1.5 et la validation du propriétaire).

### Règles

| Règle | Effet |
| --- | --- |
| Jours entiers | Une région `[start, end)` ne contient que les jours de trading entièrement compris entre ses bornes ; un jour coupé n'est jamais lu. |
| Embargo d'une séparation | `ChronologicalSplit.embargo_trading_days` retire les derniers jours de trading de chaque segment suivi d'un autre (entraînement, puis validation si elle existe). Le segment scellé reste tel que déclaré. |
| Walk-forward | `ANCHORED` (entraînement croissant depuis le début) ou `ROLLING` (longueur fixe) ; embargo en jours de trading entre entraînement et test ; pas au moins égal au test, donc fenêtres de test disjointes. |
| Segment scellé | Une région de walk-forward qui touche la période du segment scellé est refusée (`SealedSegmentOverlapError`), quels que soient ses jeux et instruments : refus prudent. Le walk-forward d'une séparation s'arrête un embargo avant le segment scellé. |
| Purge | Une observation n'appartient à un segment que si toute sa détention y tient (`start <= opened_at` et `closed_at < end`) ; celles qui chevauchent une borne sont retirées **et comptées**. |
| Sous-périodes | Années civiles UTC, ou périodes nommées déclarées avant lecture : libellés uniques, disjointes, dans la région. |
| Unités | Toutes les longueurs se comptent en jours de trading (`*_trading_days`) ; aucune fin de cycle financier ne touche une fenêtre (règle absolue 12). |

Tests : `tests/unit/test_lab_validation_splits.py`.
