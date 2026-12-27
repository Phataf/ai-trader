## [Non publié] — 2026-12-24, preuves d'une admission en démo (ADR 0036, amendement 1)

- ADR 0036, amendement 1, approuvé : une admission en démo repose sur des preuves recevables, porte 2 comprise, et ses
  entrées se bloquent si une preuve tombe.
- Laboratoire : un backtest terminé garde les valeurs exactes de la porte 2, jamais un verdict.
- Registre : une décision signée vers `DEMO_ADMITTED` ou `OFFENSIVE_QUALIFIED` est refusée si ses preuves ne sont pas
  recevables. Une migration (`0021`) applique les mêmes règles à une écriture directe.
- Risk Engine : une preuve d'admission retirée refuse les nouvelles entrées sous son propre motif, jamais une sortie.
- Base : la `0021` ne s'applique qu'aux bases jetables de la CI. Une session lancée depuis cette version demande une base
  en `0021`, et non plus en `0020`.
