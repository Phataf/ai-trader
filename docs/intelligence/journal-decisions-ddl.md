# Journal des décisions en base : DDL proposée, en texte

Date : 2026-12-14. Statut : **base de travail acceptée par la coordination. Aucun SQL n'a été exécuté, même sur une base jetable ; aucune migration n'est ajoutée.**
Le numéro de migration sera donné à l'arrivée et l'accord du propriétaire reste nécessaire.

## 1. But

Le moteur écrit chaque décision avant de rendre une intention (`traderia.agent.decision.archive`). Aujourd'hui, dans un fichier
chaîné. Cette table apporte deux choses : l'écriture par plusieurs processus sans doublon, et une recherche directe. Sans elle, il
faut relire tout le journal à chaque décision.

## 2. Table

Même forme que les journaux chaînés de la `0001`, avec des colonnes **calculées par la base** à partir du contenu. L'appelant ne peut
donc pas déclarer un identifiant différent de ce qu'il écrit.

```sql
CREATE TABLE tia.agent_decision_log (
    stream text NOT NULL CHECK (stream ~ '^[a-z0-9][a-z0-9:._-]{2,80}$'),
    seq bigint NOT NULL CHECK (seq >= 0),
    prev_hash char(64) NOT NULL CHECK (prev_hash ~ '^[0-9a-f]{64}$'),
    hash char(64) NOT NULL CHECK (hash ~ '^[0-9a-f]{64}$'),
    body_json text NOT NULL CHECK (octet_length(body_json) <= 262144),
    body jsonb GENERATED ALWAYS AS (body_json::jsonb) STORED,
    decision_id uuid GENERATED ALWAYS AS ((body_json::jsonb #>> '{decision,decision_id}')::uuid) STORED NOT NULL,
    account_ref text GENERATED ALWAYS AS (body_json::jsonb #>> '{inputs,request,account_ref}') STORED NOT NULL,
    experiment_id text GENERATED ALWAYS AS (body_json::jsonb #>> '{inputs,request,experiment_id}') STORED NOT NULL,
    replay boolean GENERATED ALWAYS AS ((body_json::jsonb #>> '{inputs,request,replay}')::boolean) STORED NOT NULL,
    snapshot_sha256 text GENERATED ALWAYS AS (body_json::jsonb #>> '{inputs,snapshot,sha256}') STORED NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (stream, seq),
    UNIQUE (stream, hash),
    CHECK ((seq = 0) = (prev_hash = repeat('0', 64))),
    CONSTRAINT agent_decision_log_kind CHECK ((body_json::jsonb ->> 'kind') IS NOT DISTINCT FROM 'traderia.agent.decision.v1'),
    CONSTRAINT agent_decision_log_demo CHECK ((body_json::jsonb #>> '{decision,mode}') IS NOT DISTINCT FROM 'DEMO'),
    CONSTRAINT agent_decision_log_same_account CHECK (
        (body_json::jsonb #>> '{decision,account_ref}') IS NOT DISTINCT FROM (body_json::jsonb #>> '{inputs,request,account_ref}')),
    CONSTRAINT agent_decision_log_once UNIQUE (decision_id),
    CONSTRAINT agent_decision_log_one_opinion UNIQUE (account_ref, experiment_id, replay, snapshot_sha256)
);
```

- **`agent_decision_log_once`** : une reprise après arrêt ne crée pas de doublon.
- **`agent_decision_log_one_opinion`** : pas de second avis sur le même instantané, même entre deux processus ou deux flux.
- **Taille** : environ 25 Ko par entrée mesurés sur les scénarios, dont 18 Ko pour la table fictive des instruments. La limite de
  256 Ko est une hypothèse (H-JOURNAL-01).
- Un caractère NUL échappé fait échouer la conversion en `jsonb`, donc l'écriture.

### Reprise après un arrêt

Une décision peut être écrite, puis perdue avant d'être rendue. Redécider à une autre heure est refusé comme second avis.

1. Au redémarrage, l'appelant appelle `DecisionArchive.recover(compte, expérience, empreinte de l'instantané)` **avant** de consulter un
   modèle ou de décider.
2. Il reçoit la même décision et la même intention, avec le même identifiant. Le contrôle reconnaît ainsi une intention déjà reçue.
3. Si l'intention est échue, l'appel échoue (`ExpiredIntentError`) : elle n'est **jamais** émise. La trace reste. La règle vaut aussi pour
   une première écriture trop lente.
4. Si l'horloge est en retard sur l'heure d'écriture, rien n'est rendu : une intention échue pourrait sembler valable.
5. Si l'instantané lui-même est perdu, il faut en construire un autre : c'est une nouvelle question. L'ancienne intention a pu partir ; le
   Risk Engine compte alors la position ouverte, comme pour toute autre.

Les points 1 à 4 sont codés et testés sur le journal fichier.

## 3. Provenance

Le déclencheur commun de la `0003` lit une colonne `payload`, absente ici. Il en faut un propre :

```sql
CREATE FUNCTION tia.guard_decision_origin() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, tia, pg_temp AS $$
    DECLARE
        environment text := tia.environment_kind();
        origins jsonb := NEW.body_json::jsonb #> '{decision,input_origins}';
        simulated boolean;
    BEGIN
        IF environment IS NULL OR jsonb_typeof(origins) IS DISTINCT FROM 'array' OR jsonb_array_length(origins) = 0 THEN
            RAISE EXCEPTION 'provenance ou type d''environnement illisible' USING ERRCODE = 'check_violation';
        END IF;
        IF NOT origins <@ '["SIMULATED", "EXTERNAL_HISTORICAL", "XM_DEMO"]'::jsonb THEN
            RAISE EXCEPTION 'provenance refusée' USING ERRCODE = 'check_violation';
        END IF;
        -- historique externe en base opérationnelle : abstention seulement, donc aucune intention dans le contenu
        IF environment = 'OPERATIONAL' AND origins @> '["EXTERNAL_HISTORICAL"]'::jsonb AND (
            jsonb_typeof(NEW.body_json::jsonb -> 'intent') IS DISTINCT FROM 'null'
            OR (NEW.body_json::jsonb #> '{decision,intent_ids}') IS DISTINCT FROM '[]'::jsonb
            OR coalesce(NEW.body_json::jsonb #>> '{decision,action}', '') NOT IN ('ABSTAIN', 'ESCALATE')
        ) THEN
            RAISE EXCEPTION 'historique externe : abstention seulement' USING ERRCODE = 'check_violation';
        END IF;
        simulated := origins @> '["SIMULATED"]'::jsonb;
        IF simulated IS DISTINCT FROM (environment = 'SIMULATION') THEN
            RAISE EXCEPTION 'provenance refusée dans une base %', environment USING ERRCODE = 'check_violation';
        END IF;
        NEW.recorded_at := clock_timestamp();   -- jamais fourni par l'appelant
        RETURN NEW;
    END $$;

CREATE TRIGGER a0_decision_origin BEFORE INSERT ON tia.agent_decision_log
    FOR EACH ROW EXECUTE FUNCTION tia.guard_decision_origin();
CREATE TRIGGER agent_decision_log_append_only BEFORE UPDATE OR DELETE ON tia.agent_decision_log
    FOR EACH ROW EXECUTE FUNCTION tia.forbid_change();
CREATE TRIGGER agent_decision_log_no_truncate BEFORE TRUNCATE ON tia.agent_decision_log
    FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change();
REVOKE ALL ON FUNCTION tia.guard_decision_origin() FROM PUBLIC;
```

**Écart voulu avec la `0003` :** une base opérationnelle accepte une décision fondée sur `EXTERNAL_HISTORICAL`, car le moteur doit pouvoir
écrire qu'il **s'abstient** pour cette raison. La base l'impose : avec cette provenance, ni intention, ni identifiant d'intention, ni action
d'ouverture ou de gestion. `SIMULATED` y reste refusé.

## 4. Droits

| Rôle | Droit | Pourquoi |
| --- | --- | --- |
| `tia_agent` | `SELECT`, `INSERT` | Seul auteur |
| `tia_control`, `tia_exec`, `tia_strategy`, `tia_lab` | Aucun | Le contrôle ne doit pas voir l'avis du modèle |
| `tia_models`, `tia_sources` | Aucun | Ils n'ont rien à y lire ni à y écrire |
| `tia_ops`, `tia_ui` | Aucun | Les motifs et les faits peuvent venir d'une source à droits limités. Une vue de compteurs viendra à part |
| Administrateur | Lecture | Points de contrôle, vérification et sauvegarde passent déjà par lui |

```sql
REVOKE ALL ON tia.agent_decision_log FROM PUBLIC;
GRANT SELECT ON tia.agent_decision_log TO tia_agent;
GRANT INSERT (stream, seq, prev_hash, hash, body_json) ON tia.agent_decision_log TO tia_agent;
```

C'est plus strict que la règle générale « tous les services lisent tout `tia` » : `roles.py` devra porter cette exception, testée rôle par
rôle.

## 5. Code à écrire, après accord

- `agent_decision_log` dans la liste fermée `CHAIN_TABLES` de `storage.db.streams` : points de contrôle, vérification et sauvegarde la
  prennent alors en compte. La liste de l'API de lecture (`api/read.py`) **ne change pas**.
- Un flux par compte et par expérience, par exemple `decision:xm-demo-b:hybrid-demo`.
- Recherche par index avant l'écriture, au lieu de la lecture complète. La contrainte d'unicité tranche en cas de course ; l'entrée
  existante est alors relue et comparée.
- `downgrade` refusé si la table contient une ligne.

## 6. Tests PostgreSQL à prévoir, sur base jetable et créneau accordé

1. Reprise à l'identique : une seule ligne, même intention.
2. Deux processus simultanés sur le même instantané : un seul écrit.
3. Second avis refusé, y compris depuis un autre flux ; un rejeu du même instantané reste possible.
4. `UPDATE`, `DELETE`, `TRUNCATE` refusés à `tia_agent`.
5. Lecture et écriture refusées à **tous** les autres rôles, un par un : `tia_control`, `tia_exec`, `tia_strategy`, `tia_lab`, `tia_ops`,
   `tia_ui`, `tia_models`, `tia_sources`, et `PUBLIC`. La liste du test vient de `roles.py` : un rôle ajouté plus tard est testé d'office.
6. `SIMULATED` refusé en base opérationnelle ; seul accepté en simulation ; provenance absente ou inconnue refusée.
7. Type ou mode absent, identifiant illisible, NUL, entrée trop longue : refusés.
8. `recorded_at` fourni par l'appelant : refusé par les droits.
9. Écriture impossible : aucune intention rendue.
10. `EXTERNAL_HISTORICAL` en base opérationnelle : abstention acceptée ; refus si le contenu porte une intention, un identifiant d'intention ou
    une action `OPEN` ou `MANAGE`, chacun testé seul.
11. Décision écrite puis perdue : retrouvée par `recover` ; échue, jamais rendue.
12. Sauvegarde, restauration, puis chaîne et têtes identiques.

## 7. Limites

- **On ne peut rien effacer.** Les faits tirés d'une source n'y entrent que si cette source permet une conservation durable sans droit de
  suppression, comme dans `acces-medie-ddl.md`. Cette table ne doit donc pas servir à des faits externes avant l'accès médié.
- Si un droit d'usage est retiré plus tard, l'entrée reste comme preuve. La remontrer à un modèle demande le droit **actuel**.
- L'administrateur de la base peut contourner les déclencheurs. Les points de contrôle signés le rendent visible.
- `DecisionOutcome` (suite d'une décision) n'est pas couvert : il faudra une autre table ou un autre type d'entrée.
