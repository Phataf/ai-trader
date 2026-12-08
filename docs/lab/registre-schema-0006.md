# Migration `0006` : visibilité après validation de la mémoire et des régimes du laboratoire

Jalon 2.3, chantier 2. Schéma approuvé par la coordination le 2026-12-07, barrière de validation approuvée le même
jour à la demande du propriétaire. Numéro **provisoire** : `0006`, `down_revision = "0003"` pendant le développement ;
la PR qui arrive la seconde se rebase et renumérote (fichier, `revision`, `down_revision`, tests épinglés sur la tête),
conformément à `docs/chantiers/COORDINATION.md` § 4. Un numéro n'est figé qu'une fois appliqué à `traderia_dev`.

## 1. Le problème

`recorded_at` (migration `0002`) est l'instant d'insertion, posé par le serveur (`clock_timestamp()`). Une ligne d'une
transaction encore ouverte, lente à valider ou annulée porte un `recorded_at` passé sans être visible. La règle
« connu à `t` » de l'option C (`recorded_at <= t`) pouvait donc donner deux réponses différentes pour le même `t` :
l'une en direct, l'autre au rejeu, après la validation tardive. L'AI Trader et l'audit d'une décision exigent la même.

Exigence du propriétaire, 2026-12-07 : une information n'est jamais considérée comme disponible avant sa validation
effective en base. La marge de cinq secondes peut constituer une protection complémentaire, mais pas une preuve
absolue. Les transactions longues, annulées et concurrentes et les instantanés de lecture sont vérifiés.

## 2. Ce que la migration ajoute

| Objet | Rôle |
| --- | --- |
| `lab.knowledge_visibility (knowledge_id, revision, recorded_at, visible_from)` | une marque par révision de connaissance ; clé étrangère vers `lab.knowledge_revisions` |
| `lab.regime_visibility (state_id, recorded_at, visible_from)` | une marque par état de régime ; clé étrangère vers `lab.regime_states` |
| `CHECK (visible_from >= recorded_at)` | une ligne n'est jamais visible avant son enregistrement |
| `lab.mark_visible()` | `SECURITY DEFINER`, `search_path = pg_catalog, lab`, `lock_timeout = '5s'`, exécution retirée à `PUBLIC` ; pose la marque |
| déclencheur de contrainte `z_mark_visible` | `AFTER INSERT ... DEFERRABLE INITIALLY DEFERRED` sur les deux tables marquées : exécuté à la validation, jamais pour une transaction annulée |
| `lab.guard_visibility_mark()` (`a_guard`, `BEFORE INSERT`) | refuse toute insertion qui ne vient pas de `mark_visible` (`pg_trigger_depth() <> 2`) ; impose `visible_from = clock_timestamp()` ; refuse une marque antérieure à l'enregistrement (horloge reculée) |
| `*_append_only`, `*_no_truncate` | marques en ajout seul (`tia.forbid_change`) |
| droits | `SELECT` aux rôles qui lisent la table marquée (`tia_lab`, `tia_ops`, `tia_ui`, `tia_agent`) ; **aucun droit d'insertion** |
| délais du rôle `tia_lab` dans cette base | `idle_in_transaction_session_timeout = 30s`, `statement_timeout = 60s`, `lock_timeout = 10s` (`ALTER ROLE ... IN DATABASE`, `roles.LAB_ROLE_TIMEOUTS`) ; retirés à la descente |
| `lab.results` : contrainte `market_conclusion_needs_verified_prudence` | `NOT (claim = 'MARKET' AND decision IN ('SUPPORTED', 'NOT_SUPPORTED') AND payload::jsonb -> 'metrics' ->> 'execution_prudence' = 'UNVERIFIED')` |

Refus explicites :

- **Montée refusée** si une connaissance ou un état de régime existe déjà : il n'aurait pas de marque, donc resterait
  invisible. Une reprise serait une migration distincte, présentée au propriétaire. `traderia_dev` n'en contient aucun.
- **Descente refusée** si une marque existe : elle effacerait l'instant de visibilité, donc la lecture à date.

PostgreSQL 16 n'a pas de `transaction_timeout` (apparu en 17) : la durée d'une transaction du laboratoire est bornée
par `statement_timeout` et `idle_in_transaction_session_timeout`, pas globalement. La preuve ci-dessous n'en dépend
pas : une transaction longue retarde seulement sa propre visibilité.

## 3. La preuve de visibilité : une barrière de validation

Un horodatage pris dans un déclencheur différé (`clock_timestamp()`) précède la validation : PostgreSQL écrit ensuite
l'enregistrement de validation (journal, réplication synchrone éventuelle), puis rend la transaction visible
(`ProcArrayEndTransaction`). `pg_xact_commit_timestamp()` a le même défaut et exige `track_commit_timestamp`. Une marque
`visible_from` seule n'est donc **pas** une borne prudente. La preuve repose sur un verrou :

1. **Écrivain.** `mark_visible` prend d'abord le verrou consultatif **partagé** `roles.LAB_COMMIT_FENCE`
   (`pg_advisory_xact_lock_shared(20261207, 6)`, forme à deux clés `int4`, espace distinct des clés `bigint` des autres
   verrous du registre), puis horodate la marque. Un verrou de transaction n'est libéré qu'à la fin de la transaction,
   **après** que sa validation est devenue visible (`CommitTransaction` : `ProcArrayEndTransaction`, puis libération
   des verrous).
2. **Lecture.** `PgLabReader` ouvre une transaction courte, prend le verrou en **exclusif**
   (`pg_advisory_xact_lock`), relève `L = clock_timestamp()` pendant qu'il le tient, puis valide. La lecture se fait
   ensuite dans une **nouvelle** transaction `READ COMMITTED`, dont l'instantané est pris après la barrière.
3. **Instant servi.** Seul `t <= L - VISIBILITY_MARGIN` est lu ; au-delà, `LiveReadTooRecentError`.

Raisonnement. Une marque `visible_from <= L` a été horodatée par un écrivain qui tenait déjà le verrou partagé avant
que la lecture obtienne l'exclusif (sinon il aurait attendu la fin de la barrière et horodaté après `L`). Cet écrivain a
donc libéré son verrou avant la barrière, c'est-à-dire après que sa validation est devenue visible : l'instantané de la
lecture, pris après la barrière, voit sa ligne. Réciproquement, une ligne dont la marque n'est pas `<= t` est exclue, en
direct comme au rejeu. Donc la lecture en direct à `t` et tout rejeu ultérieur à `t` rendent la même chose.

Conséquences :

| Cas | Effet |
| --- | --- |
| Transaction longue (ouverte, pas encore validée) | ne prend le verrou qu'à la validation : ne bloque personne ; sa marque est postérieure à sa validation demandée, donc à toute lecture déjà servie |
| Transaction annulée | le déclencheur différé ne s'exécute pas : ni ligne ni marque ; un échec après la marque annule aussi la marque |
| Validation plus lente que la marge (disque, réplication) | la barrière attend la fin de la validation ; la marge seule aurait servi une réponse que le rejeu contredirait (test (h)) |
| `SET CONSTRAINTS ALL IMMEDIATE` | marque posée tôt, verrou gardé jusqu'à la fin : sûr, mais la barrière attend ; interdit par la garde statique `tests/unit/test_lab_no_set_constraints.py` |
| Instantané `REPEATABLE READ` pris avant la barrière | ignorerait une ligne marquée avant `L` : `PgLabReader` ne lit jamais ainsi (test (g)) |
| Transaction préparée (`PREPARE TRANSACTION`) | verrou gardé jusqu'au `COMMIT PREPARED` : sûr ; `max_prepared_transactions = 0` par défaut |

Attentes bornées, **échec fermé des deux côtés** (`roles.LAB_FENCE_LOCK_TIMEOUT = 5s`) :

- un écrivain derrière une barrière bloquée échoue (`lock_not_available`) et **toute** sa transaction est annulée :
  jamais une ligne sans marque ;
- une lecture derrière un verrou partagé bloqué lève `LabReadUnavailableError` (noyau) : l'agent traite la mémoire
  comme indisponible.

Risque résiduel : **disponibilité, pas exactitude**. Tout rôle peut prendre un verrou consultatif ; un détenteur
bloqué retarde les écritures ou les lectures du laboratoire jusqu'au délai, puis les fait échouer fermées. Aucune
réponse fausse n'en résulte. Coût mesuré (test (l)) : la barrière dure quelques millisecondes ; un écrivain attend au
plus la durée d'une barrière.

**Marge complémentaire.** `VISIBILITY_MARGIN = 5 s` (noyau) protège contre un recul de l'horloge du serveur entre la
marque et la barrière. Hypothèse **H-LAB-VIS-01** : l'horloge du serveur PostgreSQL ne recule pas de plus de
`VISIBILITY_MARGIN` (NTP en mode progressif) ; un recul plus grand est refusé à l'écriture par la garde des marques.

Hypothèse **H-LAB-VIS-02** : `synchronous_commit = on` (valeur par défaut, conservée). Avec `off`, une transaction
devient visible avant d'être durable : un arrêt brutal pourrait effacer une ligne qu'une lecture a déjà servie, et le
rejeu ne la retrouverait pas. Le réglage de la base n'est pas modifié.

## 4. Règle de lecture (option C complétée)

Une révision de connaissance ou un état de régime est rendu à `t` si et seulement si :

1. `recorded_at <= t` (enregistré) ;
2. sa marque existe et `visible_from <= t` (validé et visible) ;
3. `usable_at(t)` (contrat).

Une ligne sans marque est invisible et signalée (journal `lab_read.unmarked_rows`) : impossible sans déclencheur
désactivé. La branche « recalculé après coup » de `RegimeState.usable_at` n'est jamais servie avant l'enregistrement
visible. Le rejeu d'une décision utilise exactement l'instant `t` de sa lecture en direct (mémoire de décision du
jalon 3.4).

Noyau (`traderia.core.ports`) : `VISIBILITY_MARGIN`, `LiveReadTooRecentError`, `LabReadUnavailableError`, docstring du
port ; `InMemoryLabReader(clock=...)` applique `visible_from` (par défaut `recorded_at`) et le refus en direct ; cas
de conformité dans `tests/contract/test_lab_read_port.py`, rejoués sur PostgreSQL.

## 5. Contrainte sur `lab.results`

Le registre refuse déjà en Python (`conclusion_refusals`) toute décision qui conclut une affirmation `MARKET` dont la
prudence d'exécution n'est pas vérifiée (`metrics["execution_prudence"] = "UNVERIFIED"`, H-BT-07). La contrainte en fait
une règle de la base : une insertion brute en `tia_lab` est refusée. Un tel résultat reste consigné s'il ne conclut pas
(`INCONCLUSIVE`) : les expériences inconclusives et négatives sont conservées. La règle des preuves des connaissances
et des régimes (`knowledge_refusals`, `regime_refusals`) deviendra un déclencheur au jalon 2.4.

## 6. Tests

Bases jetables seulement (`pg_db.child`, `pg_db.scratch`), jamais `traderia_dev`. Marge réelle de 5 s, jamais
raccourcie.

Les attentes de la marge se règlent sur l'**horloge de la base** (`wait_for_db_clock`, échéance bornée), jamais sur
une durée mesurée côté client : la barrière lit `L` par `clock_timestamp()` sur le serveur, et un écart d'horloge entre
l'hôte et le conteneur rendait le test (d) intermittent (refus à 4,9998 s, 2026-12-08). Marge, barrière, erreurs et
égalité avec le rejeu inchangées.

| Test | Fichier | Ce qu'il prouve |
| --- | --- | --- |
| conformité partagée | `integration/test_lab_visibility.py` | mêmes règles que `InMemoryLabReader` : révision invisible avant sa marque, filtres, régimes ordonnés, recalculé jamais servi tôt, refus dans la marge |
| (a) transaction longue | idem | marque posée à la validation : `visible_from - recorded_at >= 1,5 s` |
| (b) transaction annulée | idem | ni ligne ni marque ; rien n'est lu |
| (c) marques par la base seule | idem | insertion directe refusée (`tia_lab`, `tia_agent` : droits ; propriétaire : garde) ; ni modification, ni suppression, ni troncature ; `SECURITY DEFINER` et réglages figés |
| (d) lecture pendant une transaction ouverte | idem | la transaction ouverte ne bloque pas la barrière ; lecture en direct = rejeu |
| (e) migration | idem | montée, descente, remontée ; refus sur tables non vides ; descente refusée avec marques ; délais du rôle posés et retirés |
| (f) `IMMEDIATE` | idem | la barrière attend la validation |
| (g) instantané antérieur | idem | le danger évité est réel |
| (h) validation plus lente que la marge | idem | la marge seule manque la ligne ; la barrière la voit ; rejeu identique |
| (i) écrivain pendant la barrière | idem | marque postérieure à `L`, visible à la barrière suivante |
| (j) barrière bloquée | idem | l'écrivain échoue (`55P03`), aucune ligne |
| (k) verrou partagé bloqué | idem | `LabReadUnavailableError` en moins de 6,5 s |
| (l) écrivains concurrents | idem | chaque lecture en direct égale son rejeu ; blocage maximal d'un écrivain < 1 s |
| contrainte des résultats | `integration/test_lab_registry_rules.py` | insertion brute refusée pour `SUPPORTED` et `NOT_SUPPORTED`, admise pour `INCONCLUSIVE` |
| garde statique | `unit/test_lab_no_set_constraints.py` | aucun `SET CONSTRAINTS` dans le dépôt hors du test (f) |
