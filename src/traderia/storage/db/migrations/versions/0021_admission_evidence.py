"""Preuves d'une admission, jugées par la base (ADR 0036, amendement 1).

Jumelle de ``traderia.lab.registry.admission`` : une écriture directe de ``tia_ops``, même correctement signée, ne passe
pas à côté des règles que ``PgLabRegistry.record_owner_status`` applique avant d'écrire.

- **À l'écriture** (``lab.check_admission_evidence``, déclencheur de contrainte différé ``y_admission_evidence``) :
  une ligne ``DEMO_ADMITTED`` ou ``OFFENSIVE_QUALIFIED`` dont les preuves sont refusées annule sa transaction. Le
  déclencheur passe après ``links_complete`` (0002 : liaisons complètes, ordre alphabétique). Il verrouille d'abord
  chaque expérience en cause (``lab.experiment:``, le verrou de ``lab.check_result``) dans l'ordre des identifiants,
  puis lit dans une instruction séparée : un résultat concurrent attend, ou est vu.
- **À la lecture** (``lab.entry_block``) : motif du blocage des entrées d'une version à l'une de ses lignes, texte vide
  s'il n'y en a pas, jamais ``NULL``. Un résultat enregistré depuis l'admission se juge en premier : le motif nomme
  l'expérience et le résultat en cause, pas l'effet de sa chute sur le compte des résultats invalidés.
- ``SUSPENDED``, ``RETIRED``, ``DRAFT`` et ``LAB_CANDIDATE`` : aucune règle nouvelle.

Écarts voulus avec Python : la base rend **un** motif, Python les rend tous ; le verdict est le même. Toute condition se
termine par ``IS TRUE`` ou ``IS NOT TRUE`` : une clé absente donne ``NULL``, qui vaut refus. Toute conversion en nombre
suit un contrôle de forme. Aucun motif ne contient de montant ni de prix.

``before`` : instant avant lequel lire les résultats (``infinity`` pour tous). Il sert à savoir quelles expériences
satisfaisaient la porte 2 au moment de l'admission.

Arrondi : ``round(numeric)`` de PostgreSQL éloigne la demie de zéro. ``lab.half_even`` reproduit celui du journal, demi
vers le pair ; il ne sert qu'à comparer au scénario du résultat.

Les fonctions de ``lab`` sont ``SECURITY INVOKER``, ``search_path`` figé, ``EXECUTE`` retiré à ``PUBLIC`` et accordé à
``tia_ops``, seul rôle qui écrit une décision du propriétaire. ``tia.read_status_journal`` est ``SECURITY DEFINER``,
exécutable par ``tia_control`` seul : elle lui rend le journal d'une version et son blocage, sans aucun droit sur
``lab``. Aucune table, aucune colonne, aucun rôle.

Montée refusée si une admission déjà enregistrée viole une règle : « reprise distincte requise ». Le journal est
verrouillé avant le compte : une admission en cours d'écriture est attendue, puis comptée.

Revision ID: 0021
Revises: 0020
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None

CALLERS = ("tia_ops",)

# Montant exact de la clé ``gate2`` : texte décimal sans exposant (``gate2_record._DECIMAL``), sinon NULL.
EXACT_NUMBER = """CREATE FUNCTION lab.exact_number(raw jsonb) RETURNS numeric LANGUAGE sql IMMUTABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT CASE WHEN jsonb_typeof(raw) = 'string' AND raw #>> '{}' ~ '^-?[0-9]{1,15}(\\.[0-9]{1,120})?$'
        THEN (raw #>> '{}')::numeric END $$"""

# Montant d'un scénario (``gate2_record._SCENARIO``) : huit décimales au plus, exposant admis, sinon NULL.
SCENARIO_NUMBER = """CREATE FUNCTION lab.scenario_number(raw jsonb) RETURNS numeric LANGUAGE sql IMMUTABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT CASE WHEN jsonb_typeof(raw) = 'string'
                 AND raw #>> '{}' ~ '^-?[0-9]{1,15}(\\.[0-9]{1,8})?(E-[1-8])?$'
        THEN (raw #>> '{}')::numeric END $$"""

# Entier positif ou nul, écrit comme un nombre JSON sans décimale ; sinon NULL.
COUNT_NUMBER = """CREATE FUNCTION lab.count_number(raw jsonb) RETURNS bigint LANGUAGE sql IMMUTABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT CASE WHEN jsonb_typeof(raw) = 'number' AND raw #>> '{}' ~ '^[0-9]{1,18}$'
        THEN (raw #>> '{}')::bigint END $$"""

# Huit décimales, demi vers le pair. Multiplications seulement : exactes, là où une division arrondirait.
HALF_EVEN = """CREATE FUNCTION lab.half_even(value numeric) RETURNS numeric LANGUAGE sql IMMUTABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT CASE WHEN abs(s.v - trunc(s.v)) = 0.5 AND trunc(s.v) % 2 = 0 THEN trunc(s.v) ELSE round(s.v) END
           * 0.00000001
    FROM (SELECT value * 100000000 AS v) AS s $$"""

# Borne d'une période, écrite comme ``gate2_record.region_text``.
REGION_TEXT = """CREATE FUNCTION lab.region_text(moment timestamptz) RETURNS text LANGUAGE sql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT to_char(moment AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS')
           || CASE WHEN to_char(moment AT TIME ZONE 'UTC', 'US') = '000000' THEN ''
                   ELSE '.' || to_char(moment AT TIME ZONE 'UTC', 'US') END || 'Z' $$"""

# Jours entiers de [start_at, end_at), du lundi au vendredi en UTC. Sans fuseau : la session n'y change rien.
WEEKDAYS = """CREATE FUNCTION lab.weekdays(start_at timestamptz, end_at timestamptz) RETURNS bigint LANGUAGE sql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT count(*) FROM generate_series(
        date_trunc('day', (start_at AT TIME ZONE 'UTC') + interval '1 day' - interval '1 microsecond'),
        date_trunc('day', end_at AT TIME ZONE 'UTC') - interval '1 day',
        interval '1 day') AS d(day)
    WHERE extract(isodow FROM d.day) < 6 $$"""

# 'STANDING' : debout. 'DOUBTFUL' : résultat de décision sans base saine, compté seulement pour refuser.
# 'FALLEN' : écarté.
STANDING = """CREATE FUNCTION lab.result_standing(result uuid, before timestamptz)
    RETURNS text LANGUAGE plpgsql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    DECLARE
        item lab.results%ROWTYPE;
        base lab.results%ROWTYPE;
        target jsonb;
    BEGIN
        SELECT * INTO item FROM lab.results AS r WHERE r.result_id = result AND r.recorded_at < before;
        IF NOT FOUND OR item.status = 'INVALIDATED' OR lab.is_invalidated(result, before) THEN
            RETURN 'FALLEN';
        END IF;
        IF ((item.payload::jsonb -> 'metrics') ? 'decides_result_id') IS NOT TRUE THEN
            RETURN 'STANDING';
        END IF;
        target := item.payload::jsonb -> 'metrics' -> 'decides_result_id';
        IF jsonb_typeof(target) IS DISTINCT FROM 'string' THEN
            RETURN 'DOUBTFUL';
        END IF;
        SELECT * INTO base FROM lab.results AS r
            WHERE r.experiment_id = item.experiment_id AND r.result_id::text = target #>> '{}'
              AND r.recorded_at < before;
        IF NOT FOUND OR ((base.payload::jsonb -> 'metrics') ? 'decides_result_id') IS TRUE THEN
            RETURN 'DOUBTFUL';
        END IF;
        IF base.status = 'INVALIDATED' OR lab.is_invalidated(base.result_id, before) THEN
            RETURN 'FALLEN';
        END IF;
        RETURN 'STANDING';
    END $$"""

INVALIDATED = """CREATE FUNCTION lab.is_invalidated(result uuid, before timestamptz)
    RETURNS boolean LANGUAGE sql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT EXISTS (SELECT 1 FROM lab.results AS i
                   WHERE i.status = 'INVALIDATED' AND i.supersedes_result_id = result AND i.recorded_at < before) $$"""

# Cas c : couple justifié, jour du serveur mesuré, aucun défaut de données ouvert (``has_evidence_prudence``).
PRUDENT = """CREATE FUNCTION lab.has_evidence_prudence(metrics jsonb) RETURNS boolean LANGUAGE sql IMMUTABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT coalesce(
        ((metrics -> 'execution_prudence' = '"VERIFIED"'::jsonb
          AND metrics -> 'execution_costs' = '"PARTIALLY_DECLARED"'::jsonb)
         OR (metrics -> 'execution_prudence' = '"NOT_APPLICABLE"'::jsonb
             AND metrics -> 'execution_costs' = '"MEASURED"'::jsonb))
        AND metrics -> 'server_day_measured' = 'true'::jsonb
        AND metrics -> 'data_quality_resolved' = 'true'::jsonb, false) $$"""

# Cas a, b et c lus dans un seul résultat ; NULL si aucun.
DEFECT = """CREATE FUNCTION lab.evidence_defect(result uuid) RETURNS text LANGUAGE sql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT CASE
        WHEN 'SIMULATED' = ANY(r.data_origins) THEN 'données simulées'
        WHEN (r.payload::jsonb -> 'metrics') ? 'costs_basis' THEN 'coûts déclarés, non mesurés'
        WHEN r.status IN ('COMPLETED', 'FUTILE') AND NOT lab.has_evidence_prudence(r.payload::jsonb -> 'metrics')
            THEN 'coûts ou données non justifiés'
    END FROM lab.results AS r WHERE r.result_id = result $$"""

SCENARIO_MATCHES = """CREATE FUNCTION lab.scenario_matches(
        scenarios jsonb, wanted text, net numeric, multiplier numeric) RETURNS boolean LANGUAGE sql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT coalesce(count(*) = 1 AND bool_and(
        lab.exact_number(s.item -> 'spread_multiplier') = multiplier
        AND lab.scenario_number(s.item -> 'metrics' -> 'net_pnl') = lab.half_even(net)), false)
    FROM jsonb_array_elements(
        CASE WHEN jsonb_typeof(scenarios) = 'array' THEN scenarios ELSE '[]'::jsonb END) AS s(item)
    WHERE s.item ->> 'scenario' = wanted $$"""

GATE2_RUN = """CREATE FUNCTION lab.run_meets_gate2(result uuid) RETURNS boolean LANGUAGE plpgsql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    DECLARE
        item lab.results%ROWTYPE;
        doc jsonb;
        g jsonb;
        days bigint;
        trades bigint;
        realistic numeric;
        stressed numeric;
        multiplier numeric;
        thirds numeric[];
        started timestamptz;
        ended timestamptz;
    BEGIN
        SELECT * INTO item FROM lab.results AS r WHERE r.result_id = result;
        IF NOT FOUND THEN
            RETURN false;
        END IF;
        doc := item.payload::jsonb;
        g := doc -> 'metrics' -> 'gate2';
        IF jsonb_typeof(g) IS DISTINCT FROM 'object' THEN
            RETURN false;
        END IF;
        IF (SELECT count(*) FROM jsonb_object_keys(g)) <> 8
           OR NOT g ?& ARRAY['criteria_version', 'region', 'trading_days', 'n_trades', 'net_realistic',
                             'net_spread_stress', 'spread_multiplier', 'subperiod_net']
           OR g -> 'criteria_version' <> '"1.0.0"'::jsonb
           OR jsonb_typeof(g -> 'region') <> 'array' OR jsonb_typeof(g -> 'subperiod_net') <> 'array' THEN
            RETURN false;
        END IF;
        IF jsonb_array_length(g -> 'region') <> 2 OR jsonb_array_length(g -> 'subperiod_net') <> 3 THEN
            RETURN false;
        END IF;
        days := lab.count_number(g -> 'trading_days');
        trades := lab.count_number(g -> 'n_trades');
        realistic := lab.exact_number(g -> 'net_realistic');
        stressed := lab.exact_number(g -> 'net_spread_stress');
        multiplier := lab.exact_number(g -> 'spread_multiplier');
        thirds := ARRAY[lab.exact_number(g -> 'subperiod_net' -> 0), lab.exact_number(g -> 'subperiod_net' -> 1),
                        lab.exact_number(g -> 'subperiod_net' -> 2)];
        -- la période mesurée est la seule que l'exécution a exposée
        SELECT min(e.start_at), min(e.end_at) INTO started, ended FROM lab.data_exposures AS e
            WHERE e.run_id = item.run_id
            HAVING count(*) > 0 AND bool_and(
                to_jsonb(ARRAY[lab.region_text(e.start_at), lab.region_text(e.end_at)]) = g -> 'region');
        RETURN (
            started IS NOT NULL
            AND days <= lab.weekdays(started, ended)
            AND thirds[1] + thirds[2] + thirds[3] = realistic
            AND trades = item.n_observations
            AND lab.scenario_matches(doc -> 'cost_scenarios', 'REALISTIC', realistic, 1)
            AND lab.scenario_matches(doc -> 'cost_scenarios', 'SPREAD_STRESS', stressed, multiplier)
            AND realistic > 0
            AND stressed > 0
            AND multiplier >= 1.5
            AND (SELECT count(*) FROM unnest(thirds) AS t(net) WHERE t.net > 0) >= 2
            AND trades >= 150
            AND item.data_origins <@ ARRAY['EXTERNAL_HISTORICAL', 'XM_DEMO', 'XM_REAL']
            AND NOT (doc -> 'metrics') ? 'costs_basis'
            AND ended <= '2025-01-01T00:00:00Z'::timestamptz
            AND days >= 520
        ) IS TRUE;
    END $$"""

# Toutes les exécutions debout et menées à terme satisfont la porte, et il y en a au moins une.
GATE2_EXPERIMENT = """CREATE FUNCTION lab.experiment_meets_gate2(experiment uuid, before timestamptz)
    RETURNS boolean LANGUAGE sql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT coalesce(count(*) > 0 AND bool_and(lab.run_meets_gate2(r.result_id)), false)
    FROM lab.results AS r
    WHERE r.experiment_id = experiment AND r.recorded_at < before AND r.status IN ('COMPLETED', 'FUTILE')
      AND ((r.payload::jsonb -> 'metrics') ? 'decides_result_id') IS NOT TRUE
      AND lab.result_standing(r.result_id, before) = 'STANDING' $$"""

CITED = """CREATE FUNCTION lab.cited_experiments(change uuid) RETURNS uuid[] LANGUAGE sql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT coalesce(array_agg(e.experiment_id ORDER BY e.experiment_id), '{}')
    FROM lab.strategy_status_evidence AS e WHERE e.change_id = change $$"""

# Cas a à e d'une expérience citée ; NULL si elle est recevable.
CITATION = """CREATE FUNCTION lab.citation_refusal(experiment uuid, strategy text, strategy_version text)
    RETURNS text LANGUAGE plpgsql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    DECLARE
        spec lab.experiments%ROWTYPE;
        defect text;
    BEGIN
        SELECT * INTO spec FROM lab.experiments AS x WHERE x.experiment_id = experiment;
        IF NOT FOUND THEN
            RETURN format('expérience %s : inconnue du registre', experiment);
        END IF;
        IF ('SIMULATED' = ANY(spec.data_origins)) IS NOT FALSE THEN
            RETURN format('expérience %s : données simulées', experiment);
        END IF;
        SELECT min(format('résultat %s : %s', r.result_id, lab.evidence_defect(r.result_id))) INTO defect
            FROM lab.results AS r
            WHERE r.experiment_id = experiment AND lab.result_standing(r.result_id, 'infinity') <> 'FALLEN'
              AND lab.evidence_defect(r.result_id) IS NOT NULL;
        IF defect IS NOT NULL THEN
            RETURN format('expérience %s : %s', experiment, defect);
        END IF;
        IF NOT EXISTS (SELECT 1 FROM lab.results AS r WHERE r.experiment_id = experiment AND r.status = 'COMPLETED'
                       AND lab.result_standing(r.result_id, 'infinity') = 'STANDING') THEN
            RETURN format('expérience %s : aucun résultat debout mené à terme', experiment);
        END IF;
        IF (spec.strategy_id = strategy
            AND spec.strategy_version = citation_refusal.strategy_version) IS NOT TRUE THEN
            RETURN format('expérience %s : porte sur une autre stratégie ou une autre version', experiment);
        END IF;
        RETURN NULL;
    END $$"""

# Dernière candidature non retirée avant cette ligne du journal ; NULL s'il n'y en a pas.
CANDIDACY = """CREATE FUNCTION lab.standing_candidacy(change uuid) RETURNS uuid LANGUAGE sql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT c.change_id
    FROM lab.strategy_status_changes AS c
    JOIN lab.strategy_status_changes AS a ON a.change_id = change
        AND c.strategy_id = a.strategy_id AND c.version = a.version AND c.seq < a.seq
    WHERE c.to_status = 'LAB_CANDIDATE' AND NOT EXISTS (
        SELECT 1 FROM lab.strategy_status_changes AS d
        WHERE d.strategy_id = c.strategy_id AND d.version = c.version AND d.to_status = 'DRAFT'
          AND d.seq > c.seq AND d.seq < a.seq)
    ORDER BY c.seq DESC LIMIT 1 $$"""

# Règles de candidature (``candidacy.candidate_refusals``) sur les seuls résultats debout ; NULL si elle tient.
CANDIDACY_REFUSAL = """CREATE FUNCTION lab.candidacy_refusal(candidacy uuid) RETURNS text LANGUAGE plpgsql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    DECLARE
        entry lab.strategy_status_changes%ROWTYPE;
        spec lab.experiments%ROWTYPE;
        experiment uuid;
        cited uuid[] := lab.cited_experiments(candidacy);
        confirmed boolean := false;
    BEGIN
        SELECT * INTO entry FROM lab.strategy_status_changes AS c WHERE c.change_id = candidacy;
        IF cardinality(cited) = 0 THEN
            RETURN 'candidature : une candidature cite ses expériences';
        END IF;
        FOREACH experiment IN ARRAY cited LOOP
            SELECT * INTO spec FROM lab.experiments AS x WHERE x.experiment_id = experiment;
            IF (spec.strategy_id = entry.strategy_id AND spec.strategy_version = entry.version
                AND spec.claim = 'MARKET' AND NOT 'SIMULATED' = ANY(spec.data_origins)) IS NOT TRUE THEN
                RETURN format('candidature : expérience %s : autre version, affirmation non MARKET ou données simulées',
                              experiment);
            END IF;
            IF NOT EXISTS (
                SELECT 1 FROM lab.results AS r WHERE r.experiment_id = experiment AND r.decision = 'SUPPORTED'
                  AND lab.has_evidence_prudence(r.payload::jsonb -> 'metrics')
                  AND lab.result_standing(r.result_id, 'infinity') = 'STANDING') THEN
                RETURN format(
                    'candidature : expérience %s : aucun résultat non invalidé SUPPORTED de prudence justifiée',
                    experiment);
            END IF;
            confirmed := confirmed OR spec.purpose = 'CONFIRMATORY';
        END LOOP;
        IF NOT confirmed THEN
            RETURN 'candidature : aucune confirmation préenregistrée sur segment scellé parmi les expériences citées';
        END IF;
        RETURN NULL;
    END $$"""

# § 1 à 3, pour une ligne DEMO_ADMITTED ; NULL si l'admission est recevable aujourd'hui.
ADMISSION = """CREATE FUNCTION lab.admission_refusal(change uuid) RETURNS text LANGUAGE plpgsql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    DECLARE
        entry lab.strategy_status_changes%ROWTYPE;
        candidacy uuid := lab.standing_candidacy(change);
        cited uuid[] := lab.cited_experiments(change);
        experiment uuid;
        refusal text;
        counted bigint;
        stated text[];
    BEGIN
        SELECT * INTO entry FROM lab.strategy_status_changes AS c WHERE c.change_id = change;
        IF cardinality(cited) = 0 THEN
            RETURN 'aucune expérience citée';
        END IF;
        FOREACH experiment IN ARRAY cited LOOP
            refusal := lab.citation_refusal(experiment, entry.strategy_id, entry.version);
            IF refusal IS NOT NULL THEN
                RETURN refusal;
            END IF;
        END LOOP;
        IF NOT EXISTS (SELECT 1 FROM unnest(cited) AS e(id) WHERE lab.experiment_meets_gate2(e.id, 'infinity')) THEN
            SELECT min(format('expérience %s : résultat %s', r.experiment_id, r.result_id)) INTO refusal
                FROM lab.results AS r
                WHERE r.experiment_id = ANY(cited) AND r.status IN ('COMPLETED', 'FUTILE')
                  AND ((r.payload::jsonb -> 'metrics') ? 'decides_result_id') IS NOT TRUE
                  AND lab.result_standing(r.result_id, 'infinity') = 'STANDING'
                  AND NOT lab.run_meets_gate2(r.result_id);
            RETURN concat_ws(' : ', refusal, 'porte 2 non satisfaite');
        END IF;
        IF candidacy IS NULL THEN
            RETURN 'aucune candidature en vigueur au journal de cette version';
        END IF;
        refusal := lab.candidacy_refusal(candidacy);
        IF refusal IS NOT NULL THEN
            RETURN refusal;
        END IF;
        SELECT count(DISTINCT r.supersedes_result_id) INTO counted FROM lab.results AS r
            WHERE r.status = 'INVALIDATED' AND r.experiment_id = ANY(cited || lab.cited_experiments(candidacy));
        SELECT coalesce(array_agg(DISTINCT l.line), '{}') INTO stated
            FROM unnest(string_to_array(entry.payload::jsonb ->> 'reason', E'\\n')) AS l(line)
            WHERE starts_with(l.line, 'résultats invalidés : ');
        IF (stated = ARRAY[format('résultats invalidés : %s', counted)]
            OR (cardinality(stated) = 0 AND counted = 0)) IS NOT TRUE THEN
            RETURN format('le motif signé doit porter la ligne « résultats invalidés : %s »', counted);
        END IF;
        RETURN NULL;
    END $$"""

# Admission en vigueur à cette ligne du journal : dernière ligne DEMO_ADMITTED jusqu'à elle comprise.
IN_FORCE = """CREATE FUNCTION lab.admission_in_force(change uuid) RETURNS uuid LANGUAGE sql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT a.change_id
    FROM lab.strategy_status_changes AS a
    JOIN lab.strategy_status_changes AS c ON c.change_id = change
        AND a.strategy_id = c.strategy_id AND a.version = c.version AND a.seq <= c.seq
    WHERE a.to_status = 'DEMO_ADMITTED' AND c.to_status IN ('DEMO_ADMITTED', 'OFFENSIVE_QUALIFIED')
    ORDER BY a.seq DESC LIMIT 1 $$"""

# Expériences dont dépend cette ligne : admission en vigueur, sa candidature, et les lignes qui la suivent jusqu'ici.
PROOFS = """CREATE FUNCTION lab.proof_experiments(change uuid) RETURNS uuid[] LANGUAGE sql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    SELECT coalesce(array_agg(DISTINCT e.experiment_id ORDER BY e.experiment_id), '{}')
    FROM lab.strategy_status_evidence AS e
    JOIN lab.strategy_status_changes AS p ON p.change_id = e.change_id
    JOIN lab.strategy_status_changes AS c ON c.change_id = change
        AND p.strategy_id = c.strategy_id AND p.version = c.version
    JOIN lab.strategy_status_changes AS a ON a.change_id = lab.admission_in_force(change)
    WHERE p.seq BETWEEN a.seq AND c.seq OR p.change_id = lab.standing_candidacy(a.change_id) $$"""

ENTRY_BLOCK = """CREATE FUNCTION lab.entry_block(change uuid) RETURNS text LANGUAGE plpgsql STABLE
    SET search_path = pg_catalog, lab, pg_temp AS $$
    DECLARE
        entry lab.strategy_status_changes%ROWTYPE;
        admission lab.strategy_status_changes%ROWTYPE;
        found_reason text;
    BEGIN
        SELECT * INTO entry FROM lab.strategy_status_changes AS c WHERE c.change_id = change;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'changement de statut % inconnu', change USING ERRCODE = 'no_data_found';
        END IF;
        IF entry.to_status NOT IN ('DEMO_ADMITTED', 'OFFENSIVE_QUALIFIED') THEN
            RETURN '';
        END IF;
        SELECT * INTO admission FROM lab.strategy_status_changes AS a
            WHERE a.change_id = lab.admission_in_force(change);
        IF NOT FOUND THEN
            RETURN 'aucune admission au journal de cette version';
        END IF;
        -- Résultats enregistrés depuis l'admission : une fois vue, la raison ne disparaît plus. Jugés en premier :
        -- eux seuls nomment le résultat en cause.
        SELECT min(CASE
            WHEN r.status = 'INVALIDATED' THEN
                format('expérience %s : résultat %s invalidé depuis l''admission',
                       r.experiment_id, r.supersedes_result_id)
            WHEN lab.evidence_defect(r.result_id) IS NOT NULL THEN
                format('expérience %s : résultat %s : %s',
                       r.experiment_id, r.result_id, lab.evidence_defect(r.result_id))
            WHEN r.status IN ('COMPLETED', 'FUTILE')
                 AND ((r.payload::jsonb -> 'metrics') ? 'decides_result_id') IS NOT TRUE
                 AND r.experiment_id = ANY(lab.cited_experiments(admission.change_id))
                 AND lab.experiment_meets_gate2(r.experiment_id, admission.recorded_at)
                 AND NOT lab.run_meets_gate2(r.result_id) THEN
                format('expérience %s : résultat %s : porte 2 non satisfaite', r.experiment_id, r.result_id)
            END) INTO found_reason
            FROM lab.results AS r
            WHERE r.experiment_id = ANY(lab.proof_experiments(change)) AND r.recorded_at >= admission.recorded_at;
        IF found_reason IS NOT NULL THEN
            RETURN found_reason;
        END IF;
        found_reason := lab.admission_refusal(admission.change_id);
        IF found_reason IS NOT NULL THEN
            RETURN found_reason;
        END IF;
        IF EXISTS (SELECT 1 FROM lab.strategy_status_changes AS p
                   WHERE p.strategy_id = entry.strategy_id AND p.version = entry.version
                     AND p.seq > admission.seq AND p.seq <= entry.seq
                     AND cardinality(lab.cited_experiments(p.change_id)) = 0) THEN
            RETURN 'aucune expérience citée';
        END IF;
        SELECT min(lab.citation_refusal(e.experiment_id, entry.strategy_id, entry.version)) INTO found_reason
            FROM lab.strategy_status_evidence AS e
            JOIN lab.strategy_status_changes AS p ON p.change_id = e.change_id
            WHERE p.strategy_id = entry.strategy_id AND p.version = entry.version
              AND p.seq > admission.seq AND p.seq <= entry.seq;
        RETURN coalesce(found_reason, '');
    END $$"""

CHECK_EVIDENCE = """CREATE FUNCTION lab.check_admission_evidence() RETURNS trigger LANGUAGE plpgsql
    SET search_path = pg_catalog, lab, pg_temp AS $$
    DECLARE
        experiment uuid;
        refusal text;
    BEGIN
        PERFORM lab.require_read_committed();
        FOREACH experiment IN ARRAY lab.proof_experiments(NEW.change_id) LOOP
            PERFORM pg_advisory_xact_lock(hashtext('lab.experiment:' || experiment));
        END LOOP;
        refusal := lab.entry_block(NEW.change_id);
        IF refusal IS DISTINCT FROM '' THEN
            RAISE EXCEPTION 'preuves refusées : %', refusal USING ERRCODE = 'check_violation';
        END IF;
        RETURN NULL;
    END $$"""

# Ordre de création : une fonction en langage SQL est vérifiée à sa création, celles qu'elle appelle viennent avant.
FUNCTIONS: dict[str, str] = {
    "lab.exact_number(jsonb)": EXACT_NUMBER,
    "lab.scenario_number(jsonb)": SCENARIO_NUMBER,
    "lab.count_number(jsonb)": COUNT_NUMBER,
    "lab.half_even(numeric)": HALF_EVEN,
    "lab.region_text(timestamptz)": REGION_TEXT,
    "lab.weekdays(timestamptz, timestamptz)": WEEKDAYS,
    "lab.is_invalidated(uuid, timestamptz)": INVALIDATED,
    "lab.result_standing(uuid, timestamptz)": STANDING,
    "lab.has_evidence_prudence(jsonb)": PRUDENT,
    "lab.evidence_defect(uuid)": DEFECT,
    "lab.scenario_matches(jsonb, text, numeric, numeric)": SCENARIO_MATCHES,
    "lab.run_meets_gate2(uuid)": GATE2_RUN,
    "lab.experiment_meets_gate2(uuid, timestamptz)": GATE2_EXPERIMENT,
    "lab.cited_experiments(uuid)": CITED,
    "lab.citation_refusal(uuid, text, text)": CITATION,
    "lab.standing_candidacy(uuid)": CANDIDACY,
    "lab.candidacy_refusal(uuid)": CANDIDACY_REFUSAL,
    "lab.admission_refusal(uuid)": ADMISSION,
    "lab.admission_in_force(uuid)": IN_FORCE,
    "lab.proof_experiments(uuid)": PROOFS,
    "lab.entry_block(uuid)": ENTRY_BLOCK,
    "lab.check_admission_evidence()": CHECK_EVIDENCE,
}

# Lecture bornée du service de contrôle : une requête, donc une seule image de la base pour les lignes, l'empreinte de
# la spécification et le blocage. Dans ``tia`` : ``tia_control`` n'a ainsi aucun droit sur le schéma ``lab``.
READ_JOURNAL_SIGNATURE = "tia.read_status_journal(text, text)"
READ_JOURNAL = """CREATE FUNCTION tia.read_status_journal(p_strategy text, p_version text)
    RETURNS TABLE (change_id uuid, seq integer, previous_change_id uuid, payload text, owner_decision_id uuid,
                   owner_envelope text, owner_envelope_sha256 text, spec_sha256 text, registered_horizon text,
                   entry_block text)
    LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, tia, pg_temp AS $$
    SELECT c.change_id, c.seq, c.previous_change_id, c.payload, c.owner_decision_id, c.owner_envelope,
           c.owner_envelope_sha256::text, s.payload_sha256::text, s.horizon, lab.entry_block(c.change_id)
    FROM lab.strategy_status_changes AS c
    JOIN lab.strategies AS s ON s.strategy_id = c.strategy_id AND s.version = c.version
    WHERE c.strategy_id = p_strategy AND c.version = p_version
    ORDER BY c.seq $$"""

TRIGGER = (
    "CREATE CONSTRAINT TRIGGER y_admission_evidence AFTER INSERT ON lab.strategy_status_changes "
    "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW "
    "WHEN (NEW.to_status IN ('DEMO_ADMITTED', 'OFFENSIVE_QUALIFIED')) "
    "EXECUTE FUNCTION lab.check_admission_evidence()"
)

REFUSE_BAD_ADMISSIONS = """DO $$ DECLARE n bigint; BEGIN
    SELECT count(*) INTO n FROM lab.strategy_status_changes AS c
        WHERE c.to_status IN ('DEMO_ADMITTED', 'OFFENSIVE_QUALIFIED') AND lab.entry_block(c.change_id) <> '';
    IF n > 0 THEN
        RAISE EXCEPTION 'migration 0021 : % admissions reposent sur des preuves refusées ; reprise distincte requise', n
            USING ERRCODE = 'object_not_in_prerequisite_state';
    END IF;
END $$"""


LOCK_JOURNAL = "LOCK TABLE lab.strategy_status_changes IN SHARE ROW EXCLUSIVE MODE"


def upgrade() -> None:
    op.execute(LOCK_JOURNAL)
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for signature, statement in FUNCTIONS.items():
        op.execute(statement)
        op.execute(f"REVOKE ALL ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO {', '.join(CALLERS)}")
    op.execute(READ_JOURNAL)
    op.execute(f"REVOKE ALL ON FUNCTION {READ_JOURNAL_SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {READ_JOURNAL_SIGNATURE} TO tia_control")
    op.execute(REFUSE_BAD_ADMISSIONS)
    op.execute(TRIGGER)
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute("DROP TRIGGER y_admission_evidence ON lab.strategy_status_changes")
    op.execute(f"DROP FUNCTION {READ_JOURNAL_SIGNATURE}")
    for signature in reversed(FUNCTIONS):
        op.execute(f"DROP FUNCTION {signature}")
    op.execute("RESET ROLE")
