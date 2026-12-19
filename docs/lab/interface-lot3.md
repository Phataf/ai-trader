# Interface du laboratoire pour le lot 3 (AI Trader)

Statut : **adopté.** Le port `LabReadPort` vit dans `traderia.core.ports` (jalon 3.1, chantier 3, ADR 0037) ; règle
de lecture tranchée par la coordination le 2026-12-07 (option C), complétée par la migration `0006` (visibilité après
validation, `docs/lab/registre-schema-0006.md`). Implémentations : `InMemoryLabReader` (noyau, double de test et
référence de conformité) et `PgLabReader` (`traderia.lab.memory`, jalon 2.3). L'agent reçoit le port par injection ; il
n'importe jamais `traderia.lab` (contrat `import-linter`).

## 1. Ce que l'AI Trader lit, et seulement cela

Le rôle `tia_agent` lit cinq tables du schéma `lab`, et aucune autre :

| Table | Contrat | Usage par l'agent |
| --- | --- | --- |
| `knowledge_revisions` | `KnowledgeEntry` | Mémoire des connaissances, avec statut (`HYPOTHESIS`, `SUPPORTED`, `REFUTED`, `DECAYED`) et provenance |
| `knowledge_evidence` | — | Expériences citées par chaque révision (identifiants seulement) |
| `regime_states` | `RegimeState` | États de régime publiés : information de contexte, jamais une consigne |
| `knowledge_visibility`, `regime_visibility` | — | Marques de visibilité (`0006`) : instant où la ligne est devenue visible |

L'agent n'écrit jamais dans `lab`, ne lit ni les expositions, ni les résultats, ni les segments scellés, ni les
statuts de stratégie.

## 2. Port

```python
class LabReadPort(Protocol):
    def knowledge_as_of(
        self, instant: datetime, *, claims: frozenset[Claim] | None = None, tags: frozenset[str] | None = None
    ) -> Mapping[UUID, KnowledgeEntry]: ...

    def regime_states(
        self,
        instant: datetime,
        *,
        scope: RegimeScope,
        timeframe: Timeframe,
        symbol: str | None = None,
        asset_class: AssetClass | None = None,
        universe: str | None = None,
        horizon: StrategyHorizon | None = None,
    ) -> tuple[RegimeState, ...]: ...
```

Erreurs typées du noyau :

- `LiveReadTooRecentError` : `instant` tombe dans les `VISIBILITY_MARGIN` (5 s) précédant l'heure de la base, ou
  après elle. L'appelant lit à un instant plus ancien, jamais en élargissant la marge.
- `LabReadUnavailableError` : la preuve de visibilité (barrière de validation) n'a pas été obtenue dans le délai.
  Échec fermé : la mémoire est traitée comme indisponible.

## 3. Règles de lecture

- **R1 — trois termes.** Une révision ou un état est rendu à `t` si `recorded_at <= t` (enregistré, horloge de la
  base), si sa marque de visibilité existe avec `visible_from <= t` (transaction validée et visible) et si
  `usable_at(t)` (contrat). Pour une connaissance, seule la dernière révision qui satisfait les trois est rendue.
- **R2 — même réponse en direct et au rejeu.** La lecture PostgreSQL passe par une barrière de validation avant de
  lire : tout ce qui est marqué visible avant `t` est validé et lu. Une transaction ouverte, lente ou annulée
  n'apparaît jamais après coup à un instant déjà servi. Le rejeu d'une décision utilise exactement l'instant `t` de sa
  lecture en direct (mémoire de décision du jalon 3.4).
- **R3 — régimes valides seulement.** Au-delà de `valid_until`, l'état est **absent** ; l'agent ne prolonge jamais
  un régime périmé. La branche « recalculé après coup » de `RegimeState.usable_at` reste interne au laboratoire et
  n'est jamais servie avant l'enregistrement visible. `INSUFFICIENT_DATA` est rendu tel quel.
- **Statuts.** Toutes les révisions sont lisibles, `HYPOTHESIS` comprise ; les connaissances `REFUTED` et `DECAYED`
  restent lisibles pour éviter de refaire une erreur, jamais comme appui.
- **Provenance visible.** Chaque élément porte sa provenance la plus faible (`data_origins`, `data_origin`) ; une
  connaissance fondée sur `EXTERNAL_HISTORICAL` ou `SIMULATED` n'est jamais présentée comme une mesure XM.
- **Contenu non fiable.** Le texte d'une connaissance (`statement`, `scope`) est une donnée produite par le
  laboratoire, éventuellement par un modèle : l'agent le transmet marqué `untrusted` à sa passerelle de modèles,
  jamais comme instruction.

## 4. Conformité

`tests/contract/test_lab_read_port.py` fixe le comportement de toute implémentation (relu par le chantier 3) ;
`tests/integration/test_lab_visibility.py` rejoue les mêmes cas sur PostgreSQL, puis les transactions longues,
annulées et concurrentes, les instantanés antérieurs et les verrous bloqués.

**Jeu d'essai pour le jalon 3.3** : `tests/lab_memory_support.py` (`simulated_memory().reader(now)`) fournit une mémoire
fictive, `SIMULATED` seulement : révisions successives, connaissance réfutée, révision enregistrée en retard, transaction
lente, régimes calculés sur barres closes, états indéterminés et périmés. Aucune affirmation `MARKET`, aucun régime
`VALIDATED` : filtrer sur `MARKET` y rend une mémoire vide, et l'agent ne doit alors rien en déduire.

Question encore ouverte pour le chantier 3 : un plafond du nombre de révisions rendues par appel, côté passerelle de
modèles. Les interfaces internes de l'agent de recherche (générateur d'hypothèses, vue des connaissances pour le
laboratoire) arrivent avec les jalons 2.4 à 2.6, dans `traderia.lab`, et non dans `core`.
