# Interface du laboratoire pour le lot 3 (AI Trader) — proposition

Statut : **proposé, en attente de la coordination et du propriétaire.** Rien de ce document n'est un contrat figé ;
aucun port n'est ajouté à `traderia.core` par le jalon 2.2. Le port retenu sera écrit dans `core` par la coordination
(ADR), puis implémenté par le laboratoire.

## 1. Ce que l'AI Trader lit, et seulement cela

La migration `0002` donne au rôle `tia_agent` la lecture de trois tables du schéma `lab`, et plus aucune autre
(les droits que la `0001` lui accordait sur les tables provisoires sont retirés) :

| Table | Contrat | Usage par l'agent |
| --- | --- | --- |
| `knowledge_revisions` | `KnowledgeEntry` | Mémoire des connaissances, avec statut (`HYPOTHESIS`, `SUPPORTED`, `REFUTED`, `DECAYED`) et provenance |
| `knowledge_evidence` | — | Expériences citées par chaque révision (identifiants seulement) |
| `regime_states` | `RegimeState` | États de régime publiés : information de contexte, jamais une consigne |

L'agent n'écrit jamais dans `lab`, ne lit ni les expositions, ni les résultats, ni les segments scellés, ni les
statuts de stratégie (ceux-ci passent par le contrôle et les décisions du propriétaire, pas par le laboratoire).

## 2. Port proposé

```python
class LabReadPort(Protocol):
    """Lecture seule, à l'instant ``at`` : rien de ce qui n'était pas publié à ``at`` n'est rendu."""

    def knowledge(
        self, *, at: datetime, tags: Sequence[str] = (), statuses: Sequence[str] = ...
    ) -> Sequence[KnowledgeEntry]: ...
    def regime_states(
        self, *, at: datetime, symbol: str | None = None, timeframe: Timeframe | None = None
    ) -> Sequence[RegimeState]: ...
```

## 3. Règles de lecture

- **R1 — pas de connaissance rétroactive.** Une révision de connaissance n'est rendue à l'instant `at` que si
  `recorded_at <= at` (date d'enregistrement en base, pas seulement `updated_at` déclaré) et
  `KnowledgeEntry.usable_at(at)` ; seule la dernière révision qui satisfait ces deux conditions est rendue pour un
  `knowledge_id`. Un rejeu ou un backtest de l'agent à l'instant `t` voit donc exactement ce qui était connu à `t`.
- **R2 — régimes valides seulement.** Un état n'est rendu que si `recorded_at <= at`, `RegimeState.usable_at(at)`
  (publié, `as_of` et `model_trained_until` antérieurs, `valid_until` non dépassé). Au-delà de `valid_until`, l'état
  est **absent** : l'agent ne prolonge jamais un régime périmé. `INSUFFICIENT_DATA` est rendu tel quel.
- **Provenance visible.** Chaque élément rendu porte sa provenance la plus faible (`data_origins`, `data_origin`) ;
  une connaissance fondée sur `EXTERNAL_HISTORICAL` ou `SIMULATED` n'est jamais présentée comme une mesure XM.
- **Priorités proposées** quand plusieurs éléments répondent : statut (`SUPPORTED` avant `HYPOTHESIS`, `REFUTED` et
  `DECAYED` rendus pour éviter de refaire une erreur, jamais comme appui), puis provenance (`XM_DEMO` avant
  `EXTERNAL_HISTORICAL` avant `SIMULATED`), puis fraîcheur (`recorded_at`).
- **Contenu non fiable.** Le texte d'une connaissance (`statement`, `scope`) est une donnée produite par le
  laboratoire, éventuellement par un modèle : l'agent le transmet marqué `untrusted` à sa passerelle de modèles,
  jamais comme instruction.

## 4. Questions pour la coordination et le propriétaire

1. Le port vit-il dans `traderia.core.ports` (implémenté par `traderia.lab` sur PostgreSQL, rôle `tia_agent`) ?
2. L'agent lit-il les connaissances `HYPOTHESIS`, ou seulement `SUPPORTED`, `REFUTED` et `DECAYED` ?
3. Un régime `INSUFFICIENT_DATA` doit-il être rendu, ou traité comme absent ?
4. Faut-il un plafond de volume par appel (nombre de révisions rendues) pour la passerelle de modèles du chantier 3 ?

Les interfaces internes de l'agent de recherche (générateur d'hypothèses, vue des connaissances pour le
laboratoire) relèvent de la boucle de recherche : elles arriveront avec les jalons 2.4 à 2.6, dans `traderia.lab`, et
non dans `core`.
