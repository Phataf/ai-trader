# Objectif touché ou dépassé : ancienne et nouvelle règle côte à côte

Les deux stratégies au marché, sur les mêmes barres `SIMULATED`, avec la règle du moteur `1.0.0` (un objectif touché est
exécuté) puis celle de `1.3.0` (il faut un pas de cotation au-delà). Aucune donnée de marché, aucun registre, aucun
accès réseau.

```powershell
uv run python research/target_rule/run.py
```

`grid.json` fixe la grille et les mesures. Il est committé **avant** la première exécution et ne change plus.
`results.json` garde chaque essai.
