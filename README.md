# Trader IA autonome sur XM

Trader IA autonome sur XM (MetaTrader 5) : un AI Trader qui décide dans un mandat signé, des moteurs de contrôle
déterministes qui vérifient chaque ordre, un AI Research Lab qui cherche en permanence de nouveaux avantages.
Capital expérimental de référence : 100 USD, démo d'abord ; cycles financiers configurables (hebdomadaires,
mensuels, de durée personnalisée ou continus), sans échéance imposée au trading.

| Pour | Lire |
| --- | --- |
| Comprendre le projet | `docs/REFERENCE.md` |
| Travailler avec Claude Code | `CLAUDE.md`, puis `prompts/LOT-1.md` |
| Les décisions d'architecture | `docs/adr/` |
| Les interfaces entre composants | `docs/contracts/` et `src/traderia/core/contracts/` |
| Les règles | `docs/DEV_RULES.md` |
| Les tests et la recette | `docs/TESTING.md`, `docs/ACCEPTANCE.md` |
| Le séquencement | `docs/ROADMAP.md` |
| Reproduire les simulations du cadrage | `research/sim_v2/README.md` |

## Démarrer

```bash
uv sync --all-extras --group dev
uv run pytest -m "not demo"
```

Le dépôt contient déjà les contrats d'interface v1 (testés), les schémas JSON, les exemples de configuration et la
structure des paquets. Le lot 1 commence par `prompts/LOT-1.md`.
