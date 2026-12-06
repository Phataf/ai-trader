# ADR 0010 — Provenance obligatoire des données et des résultats

Statut : acceptée, 2026-12-05.

## Contexte

L'étude de cadrage repose sur un historique externe ; les décisions futures reposeront sur des mesures XM. Les confondre fausserait les décisions.

## Décision

- `DataOrigin` : `EXTERNAL_HISTORICAL`, `XM_DEMO`, `XM_REAL`, `SIMULATED`, présent sur toute donnée de marché, tout trade, toute expérience et tout résultat.
- Un résultat dérivé hérite de la provenance la plus faible de ses entrées ; `SIMULATED` n'est jamais une preuve.
- Les intentions en direct exigent la provenance XM du mode ; la porte statistique n'accepte que XM.
- Rapports et interface séparent visuellement historique externe et mesures XM.

## Conséquences

Chaque chiffre affiché peut être tracé jusqu'à sa source.

## Alternatives écartées

Étiquetage libre dans les rapports (incomplet et non vérifiable).
