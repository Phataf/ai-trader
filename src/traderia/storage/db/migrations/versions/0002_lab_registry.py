"""Registre du laboratoire (jalon 2.2) : catalogue, équivalences d'instruments, filiation des jeux, préenregistrements,
exécutions, journal global des expositions de données, résultats de tous les essais, rejeux, bibliothèque et statuts,
mémoire des connaissances, états de régime. Référence : ``docs/lab/registre-schema-0002.md`` ; ADR 0035 §2.5 et
§2.5 bis.

- Remplace les quatre tables provisoires de la 0001, **à condition qu'elles soient vides** (sinon : arrêt, rien n'est
  modifié). La descente les recrée à l'identique, et refuse de détruire un registre non vide.
- Toutes les tables sont en ajout seul (``tia.forbid_change`` : ``UPDATE``, ``DELETE``, ``TRUNCATE``).
- Chaque ligne porte son contrat en JSON exact (``payload``) ; la base vérifie l'empreinte et que les colonnes de
  recherche disent la même chose que le contenu (``lab.check_payload``).
- Expositions : un déclencheur sous verrou consultatif refuse une paire sans équivalence déclarée et toute
  confirmation sur des données déjà exposées (règles (a) même donnée et (b) même marché). Le module
  ``traderia.lab.registry.exposure`` applique les mêmes règles ; des tests de parité le vérifient.
- Statuts : ``tia_lab`` propose au plus ``LAB_CANDIDATE`` ou retire une stratégie restée au laboratoire ; ``tia_ops``
  enregistre les décisions du propriétaire, chacune avec son enveloppe signée ``StrategyStatusDecision``, consommée une
  fois et liée à la tête du journal. La signature est vérifiée par la commande d'administration et par chaque lecteur.
- Aucune donnée n'est insérée : les expositions déclarées du cadrage passent par la CLI, après la migration.

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TS = "timestamptz"
SHA = "char(64) NOT NULL CHECK ({col} ~ '^[0-9a-f]{{64}}$')"
SHA_NULL = "char(64) CHECK ({col} ~ '^[0-9a-f]{{64}}$')"
PAYLOAD = "payload text NOT NULL, payload_sha256 char(64) NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$')"
RECORDED = f"recorded_at {TS} NOT NULL DEFAULT clock_timestamp()"  # forcé par lab.set_recorded_at
ORIGINS = "'EXTERNAL_HISTORICAL', 'XM_DEMO', 'SIMULATED'"
ORIGIN = f"data_origin text NOT NULL CHECK (data_origin IN ({ORIGINS}))"
ORIGIN_LIST = (
    f"data_origins text[] NOT NULL CHECK (data_origins <@ ARRAY[{ORIGINS}]::text[] AND lab.no_duplicates(data_origins))"
)
SLUG = "text NOT NULL CHECK ({col} ~ '^[a-z0-9][a-z0-9_.\\-]+$' AND length({col}) BETWEEN 2 AND 64)"
SEMVER = "text NOT NULL CHECK ({col} ~ '^\\d+\\.\\d+\\.\\d+$')"
CLAIM = "claim text NOT NULL CHECK (claim IN ('MARKET', 'TECHNICAL', 'SYNTHETIC'))"
STATUSES = "'DRAFT', 'LAB_CANDIDATE', 'DEMO_ADMITTED', 'OFFENSIVE_QUALIFIED', 'SUSPENDED', 'RETIRED'"
UNDERLYING = "^((fx|metal):[A-Z]{3}/[A-Z]{3}|(index|energy|commodity|crypto|equity|rate):[A-Z0-9][A-Z0-9/.\\-]{0,39})$"
INSTRUMENT_KEY = "^[a-z0-9][a-z0-9_.\\-]+:[A-Za-z0-9._#\\-]+$"
DATASET_KEY = "^[a-z0-9][a-z0-9_.\\-]+@\\d+\\.\\d+\\.\\d+$"

# --- fonctions pures (utilisables dans les CHECK) ---------------------------------------------------------------------
PURE_FUNCTIONS: tuple[str, ...] = (
    """CREATE FUNCTION lab.origin_strength(origin text) RETURNS integer LANGUAGE sql IMMUTABLE AS $$
        SELECT CASE origin WHEN 'SIMULATED' THEN 0 WHEN 'EXTERNAL_HISTORICAL' THEN 1 WHEN 'XM_DEMO' THEN 2 END
    $$""",
    """CREATE FUNCTION lab.weakest_origin(origins text[]) RETURNS text LANGUAGE sql IMMUTABLE AS $$
        SELECT CASE WHEN 'SIMULATED' = ANY(origins) THEN 'SIMULATED'
                    WHEN 'EXTERNAL_HISTORICAL' = ANY(origins) THEN 'EXTERNAL_HISTORICAL'
                    WHEN 'XM_DEMO' = ANY(origins) THEN 'XM_DEMO' END
    $$""",
    """CREATE FUNCTION lab.no_duplicates(items text[]) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
        SELECT count(*) = count(DISTINCT x) FROM unnest(items) AS x
    $$""",
    """CREATE FUNCTION lab.all_match(items text[], pattern text) RETURNS boolean LANGUAGE sql IMMUTABLE AS $$
        SELECT coalesce(bool_and(x ~ pattern), true) FROM unnest(items) AS x
    $$""",
    # Nom normalisé, pour la revue des déclarations seulement (jamais une correspondance) : miroir de
    # traderia.lab.registry.exposure.normalize_symbol_name.
    """CREATE FUNCTION lab.normalize_symbol_name(symbol text) RETURNS text LANGUAGE sql IMMUTABLE AS $$
        SELECT coalesce(nullif(replace(CASE WHEN u ~ '^[^.#_]+[.#_]' THEN substring(u FROM '^([^.#_]+)') ELSE u END,
                                       '-', ''), ''), u)
        FROM (SELECT upper(symbol) AS u) AS s
    $$""",
    # Empreinte et colonnes de recherche conformes au contenu. Arguments : « colonne[=clé][/ts] ».
    """CREATE FUNCTION lab.check_payload() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        doc jsonb;
        line jsonb := to_jsonb(NEW);
        spec text; col text; key text; kind text; expected jsonb; actual jsonb; ok boolean;
    BEGIN
        IF NEW.payload IS NULL THEN
            RETURN NEW;  -- refusé par la contrainte NOT NULL
        END IF;
        IF NEW.payload_sha256 IS DISTINCT FROM encode(sha256(convert_to(NEW.payload, 'UTF8')), 'hex') THEN
            RAISE EXCEPTION 'lab.%: payload_sha256 ne correspond pas au contenu', TG_TABLE_NAME
                USING ERRCODE = 'check_violation';
        END IF;
        doc := NEW.payload::jsonb;
        FOREACH spec IN ARRAY TG_ARGV LOOP
            kind := split_part(spec, '/', 2);
            col := split_part(split_part(spec, '/', 1), '=', 1);
            key := coalesce(nullif(split_part(split_part(spec, '/', 1), '=', 2), ''), col);
            expected := coalesce(doc -> key, 'null'::jsonb);
            actual := line -> col;
            IF kind = 'ts' AND expected <> 'null'::jsonb AND actual <> 'null'::jsonb THEN
                ok := (expected #>> '{}')::timestamptz = (actual #>> '{}')::timestamptz;
            ELSE
                ok := expected = actual;
            END IF;
            IF NOT ok THEN
                RAISE EXCEPTION 'lab.%: colonne % différente du contenu (% ; contenu %)', TG_TABLE_NAME, col, actual,
                    expected USING ERRCODE = 'check_violation';
            END IF;
        END LOOP;
        RETURN NEW;
    END $$""",
)

# --- tables -----------------------------------------------------------------------------------------------------------
TABLES: tuple[str, ...] = (
    f"""CREATE TABLE lab.datasets (
        dataset_id {SLUG.format(col="dataset_id")}, version {SEMVER.format(col="version")},
        kind text NOT NULL, price_source {SLUG.format(col="price_source")},
        symbols text[] NOT NULL CHECK (lab.no_duplicates(symbols)), timeframe text,
        period_start {TS} NOT NULL, period_end {TS} NOT NULL,
        period tstzrange GENERATED ALWAYS AS (tstzrange(period_start, period_end, '[)')) STORED,
        acquired_at {TS} NOT NULL, content_sha256 {SHA.format(col="content_sha256")}, {ORIGIN}, {PAYLOAD}, {RECORDED},
        PRIMARY KEY (dataset_id, version),
        UNIQUE (dataset_id, version, content_sha256),
        CHECK (period_end > period_start)
    )""",
    f"""CREATE TABLE lab.dataset_quality (
        report_id uuid PRIMARY KEY, dataset_id text NOT NULL, dataset_version text NOT NULL,
        content_sha256 char(64) NOT NULL, verdict text NOT NULL CHECK (verdict IN ('PASS', 'WARN', 'FAIL')),
        checked_at {TS} NOT NULL, {ORIGIN}, {PAYLOAD}, {RECORDED},
        FOREIGN KEY (dataset_id, dataset_version, content_sha256)
            REFERENCES lab.datasets (dataset_id, version, content_sha256)
    )""",
    f"""CREATE TABLE lab.dataset_lineage (
        dataset_id text NOT NULL, version text NOT NULL, parent_id text NOT NULL, parent_version text NOT NULL,
        transformation text NOT NULL
            CHECK (transformation IN ('RESAMPLE', 'FILTER', 'MERGE', 'ADJUST', 'FEATURES', 'OTHER')),
        {PAYLOAD}, {RECORDED},
        PRIMARY KEY (dataset_id, version, parent_id, parent_version),
        FOREIGN KEY (dataset_id, version) REFERENCES lab.datasets (dataset_id, version),
        FOREIGN KEY (parent_id, parent_version) REFERENCES lab.datasets (dataset_id, version),
        CHECK ((dataset_id, version) <> (parent_id, parent_version))
    )""",
    f"""CREATE TABLE lab.instrument_equivalences (
        price_source {SLUG.format(col="price_source")},
        symbol text NOT NULL CHECK (symbol ~ '^[A-Za-z0-9._#\\-]+$' AND length(symbol) <= 32),
        revision integer NOT NULL CHECK (revision >= 1),
        underlying text NOT NULL CHECK (underlying ~ '{UNDERLYING}'),
        declared_by text NOT NULL CHECK (declared_by IN ('LAB_AGENT', 'OWNER', 'SYSTEM')),
        declared_at {TS} NOT NULL,
        evidence_kind text NOT NULL CHECK (evidence_kind IN ('DATASET', 'SYMBOL_SPEC', 'DOCUMENT')),
        evidence_ref text NOT NULL CHECK (length(evidence_ref) BETWEEN 1 AND 500),
        evidence_sha256 {SHA_NULL.format(col="evidence_sha256")},
        justification text NOT NULL CHECK (length(justification) BETWEEN 1 AND 500),
        name_match_override_reason text CHECK (length(name_match_override_reason) BETWEEN 1 AND 500),
        {PAYLOAD}, {RECORDED},
        PRIMARY KEY (price_source, symbol, revision),
        CHECK (evidence_kind = 'SYMBOL_SPEC' OR evidence_sha256 IS NOT NULL)
    )""",
    f"""CREATE TABLE lab.experiments (
        experiment_id uuid PRIMARY KEY, registered_at {TS} NOT NULL,
        registered_by text NOT NULL CHECK (registered_by IN ('LAB_AGENT', 'OWNER', 'SYSTEM')),
        kind text NOT NULL,
        purpose text NOT NULL CHECK (purpose IN ('EXPLORATORY', 'CONFIRMATORY', 'PROSPECTIVE', 'DESCRIPTIVE')),
        {CLAIM}, family {SLUG.format(col="family")}, strategy_id text, strategy_version text,
        {ORIGIN_LIST}, {ORIGIN}, {PAYLOAD}, {RECORDED},
        UNIQUE (payload_sha256),
        UNIQUE (experiment_id, claim),
        CHECK (cardinality(data_origins) >= 1 AND data_origin = lab.weakest_origin(data_origins)),
        CHECK (claim <> 'SYNTHETIC' OR data_origins <@ ARRAY['SIMULATED'])
    )""",
    f"""CREATE TABLE lab.experiment_datasets (
        experiment_id uuid NOT NULL REFERENCES lab.experiments (experiment_id),
        dataset_id text NOT NULL, version text NOT NULL, content_sha256 char(64) NOT NULL, {RECORDED},
        PRIMARY KEY (experiment_id, dataset_id, version),
        FOREIGN KEY (dataset_id, version, content_sha256) REFERENCES lab.datasets (dataset_id, version, content_sha256)
    )""",
    f"""CREATE TABLE lab.research_runs (
        run_id uuid PRIMARY KEY, experiment_id uuid NOT NULL, {CLAIM}, started_at {TS} NOT NULL,
        started_by text NOT NULL CHECK (started_by IN ('LAB_AGENT', 'OWNER', 'SYSTEM')),
        code_ref text NOT NULL CHECK (code_ref ~ '^[0-9a-f]{{40}}$'), code_dirty boolean NOT NULL,
        environment_sha256 {SHA.format(col="environment_sha256")}, {PAYLOAD}, {RECORDED},
        UNIQUE (run_id, experiment_id),
        FOREIGN KEY (experiment_id, claim) REFERENCES lab.experiments (experiment_id, claim)
    )""",
    f"""CREATE TABLE lab.data_exposures (
        exposure_id uuid PRIMARY KEY, exposed_at {TS} NOT NULL,
        role text NOT NULL CHECK (role IN ('EXPLORATION', 'SELECTION', 'CONFIRMATION', 'PROSPECTIVE', 'DECLARED')),
        scope text NOT NULL CHECK (scope IN ('PRICES', 'COSTS_ONLY')), {CLAIM},
        experiment_id uuid, run_id uuid, batch_id uuid,
        datasets text[] NOT NULL CHECK (lab.no_duplicates(datasets) AND lab.all_match(datasets, '{DATASET_KEY}')),
        instruments text[] NOT NULL
            CHECK (cardinality(instruments) >= 1 AND lab.no_duplicates(instruments)
                   AND lab.all_match(instruments, '{INSTRUMENT_KEY}')),
        start_at {TS} NOT NULL, end_at {TS} NOT NULL,
        period tstzrange GENERATED ALWAYS AS (tstzrange(start_at, end_at, '[)')) STORED,
        {ORIGIN_LIST}, {ORIGIN}, evidence text NOT NULL CHECK (length(evidence) <= 500), {PAYLOAD}, {RECORDED},
        FOREIGN KEY (experiment_id, claim) REFERENCES lab.experiments (experiment_id, claim),
        FOREIGN KEY (run_id, experiment_id) REFERENCES lab.research_runs (run_id, experiment_id),
        CHECK (end_at > start_at),
        CHECK (cardinality(data_origins) >= 1 AND data_origin = lab.weakest_origin(data_origins)),
        CHECK ((role = 'DECLARED') = (experiment_id IS NULL) AND (experiment_id IS NULL) = (run_id IS NULL)),
        CHECK (role <> 'DECLARED' OR evidence <> ''),
        CHECK (batch_id IS NULL OR role = 'CONFIRMATION'),
        CHECK (scope = 'PRICES' OR claim = 'TECHNICAL'),
        CHECK (role <> 'PROSPECTIVE' OR data_origins <@ ARRAY['XM_DEMO']),
        CHECK (claim <> 'SYNTHETIC' OR data_origins <@ ARRAY['SIMULATED'])
    )""",
    f"""CREATE TABLE lab.results (
        result_id uuid PRIMARY KEY, experiment_id uuid NOT NULL, {CLAIM}, run_id uuid UNIQUE,
        completed_at {TS} NOT NULL,
        status text NOT NULL CHECK (status IN ('COMPLETED', 'FUTILE', 'ABORTED', 'ABANDONED', 'INVALIDATED')),
        decision text NOT NULL CHECK (decision IN ('SUPPORTED', 'NOT_SUPPORTED', 'INCONCLUSIVE')),
        n_observations integer NOT NULL CHECK (n_observations >= 0),
        supersedes_result_id uuid REFERENCES lab.results (result_id),
        {ORIGIN_LIST}, {ORIGIN}, {PAYLOAD}, {RECORDED},
        FOREIGN KEY (experiment_id, claim) REFERENCES lab.experiments (experiment_id, claim),
        FOREIGN KEY (run_id, experiment_id) REFERENCES lab.research_runs (run_id, experiment_id),
        CHECK (cardinality(data_origins) >= 1 AND data_origin = lab.weakest_origin(data_origins)),
        CHECK (decision <> 'SUPPORTED' OR status = 'COMPLETED'),
        CHECK (NOT (claim = 'MARKET' AND decision = 'SUPPORTED' AND 'SIMULATED' = ANY(data_origins))),
        CHECK (status <> 'ABANDONED' OR run_id IS NULL),
        CHECK (status NOT IN ('COMPLETED', 'FUTILE', 'ABORTED') OR run_id IS NOT NULL),
        CHECK (status <> 'INVALIDATED' OR supersedes_result_id IS NOT NULL)
    )""",
    f"""CREATE TABLE lab.replay_checks (
        check_id uuid PRIMARY KEY, result_id uuid NOT NULL REFERENCES lab.results (result_id),
        checked_at {TS} NOT NULL, matched boolean NOT NULL, {PAYLOAD}, {RECORDED}
    )""",
    f"""CREATE TABLE lab.strategies (
        strategy_id {SLUG.format(col="strategy_id")}, version {SEMVER.format(col="version")},
        family text NOT NULL, approach text NOT NULL, horizon text NOT NULL, created_at {TS} NOT NULL,
        created_by text NOT NULL CHECK (created_by IN ('LAB_AGENT', 'OWNER', 'DEVELOPER')),
        code_ref text CHECK (code_ref ~ '^[0-9a-f]{{40}}$'), {PAYLOAD}, {RECORDED},
        PRIMARY KEY (strategy_id, version)
    )""",
    f"""CREATE TABLE lab.strategy_status_changes (
        change_id uuid PRIMARY KEY, strategy_id text NOT NULL, version text NOT NULL,
        seq integer NOT NULL CHECK (seq >= 0), previous_change_id uuid REFERENCES lab.strategy_status_changes,
        from_status text CHECK (from_status IN ({STATUSES})), to_status text NOT NULL CHECK (to_status IN ({STATUSES})),
        decided_at {TS} NOT NULL, decided_by text NOT NULL CHECK (decided_by IN ('LAB_AGENT', 'OWNER')),
        certificate_ref {SHA_NULL.format(col="certificate_ref")},
        owner_decision_id uuid UNIQUE, owner_envelope text,
        owner_envelope_sha256 {SHA_NULL.format(col="owner_envelope_sha256")},
        {PAYLOAD}, {RECORDED},
        FOREIGN KEY (strategy_id, version) REFERENCES lab.strategies (strategy_id, version),
        UNIQUE (strategy_id, version, seq),
        UNIQUE (strategy_id, version, previous_change_id),
        CHECK ((seq = 0) = (previous_change_id IS NULL)),
        CHECK ((decided_by = 'OWNER') = (owner_envelope IS NOT NULL)),
        CHECK ((owner_envelope IS NULL) = (owner_decision_id IS NULL)
               AND (owner_envelope IS NULL) = (owner_envelope_sha256 IS NULL)),
        CHECK (owner_envelope IS NULL
               OR owner_envelope_sha256 = encode(sha256(convert_to(owner_envelope, 'UTF8')), 'hex')),
        CHECK (decided_by = 'OWNER' OR (to_status IN ('DRAFT', 'LAB_CANDIDATE', 'RETIRED')
                                        AND (from_status IS NULL OR from_status IN ('DRAFT', 'LAB_CANDIDATE'))))
    )""",
    f"""CREATE TABLE lab.strategy_status_evidence (
        change_id uuid NOT NULL REFERENCES lab.strategy_status_changes (change_id),
        experiment_id uuid NOT NULL REFERENCES lab.experiments (experiment_id), {RECORDED},
        PRIMARY KEY (change_id, experiment_id)
    )""",
    f"""CREATE TABLE lab.knowledge_revisions (
        knowledge_id uuid NOT NULL, revision integer NOT NULL CHECK (revision >= 1),
        status text NOT NULL CHECK (status IN ('HYPOTHESIS', 'SUPPORTED', 'REFUTED', 'DECAYED')), {CLAIM},
        updated_at {TS} NOT NULL, updated_by text NOT NULL CHECK (updated_by IN ('LAB_AGENT', 'OWNER', 'SYSTEM')),
        evidence_data_until {TS}, tags text[] NOT NULL, {ORIGIN_LIST},
        data_origin text CHECK (data_origin IN ({ORIGINS})), {PAYLOAD}, {RECORDED},
        PRIMARY KEY (knowledge_id, revision),
        CHECK (updated_at <= recorded_at),
        CHECK (data_origin IS NOT DISTINCT FROM lab.weakest_origin(data_origins)),
        CHECK (evidence_data_until IS NULL OR evidence_data_until <= updated_at),
        CHECK (NOT (claim = 'MARKET' AND status = 'SUPPORTED' AND 'SIMULATED' = ANY(data_origins)))
    )""",
    f"""CREATE TABLE lab.knowledge_evidence (
        knowledge_id uuid NOT NULL, revision integer NOT NULL,
        experiment_id uuid NOT NULL REFERENCES lab.experiments (experiment_id), {RECORDED},
        PRIMARY KEY (knowledge_id, revision, experiment_id),
        FOREIGN KEY (knowledge_id, revision) REFERENCES lab.knowledge_revisions (knowledge_id, revision)
    )""",
    f"""CREATE TABLE lab.regime_states (
        state_id uuid PRIMARY KEY,
        scope text NOT NULL CHECK (scope IN ('SYMBOL', 'ASSET_CLASS', 'UNIVERSE', 'MARKET')),
        symbol text, asset_class text, universe text, timeframe text NOT NULL, horizon text,
        status text NOT NULL CHECK (status IN ('ESTIMATED', 'INSUFFICIENT_DATA')),
        as_of {TS} NOT NULL, available_at {TS} NOT NULL, valid_until {TS} NOT NULL, model_trained_until {TS} NOT NULL,
        validation text NOT NULL CHECK (validation IN ('EXPERIMENTAL', 'VALIDATED')),
        experiment_id uuid REFERENCES lab.experiments (experiment_id), {ORIGIN}, {PAYLOAD}, {RECORDED},
        CHECK (available_at >= as_of AND valid_until > as_of AND model_trained_until <= available_at),
        CHECK (available_at <= recorded_at)
    )""",
)

# recorded_at = instant d'insertion selon l'horloge de la base (clock_timestamp(), pas now() qui est le début de la
# transaction), posé par le serveur, jamais par le client : la lecture « connu à t » (LabReadPort, recorded_at <= t),
# la fenêtre d'enregistrement d'une décision du propriétaire et l'audit s'y fient. Une valeur fournie par le client est
# remplacée (un déclencheur ne distingue pas une valeur explicite de la valeur par défaut). La ligne devient visible à
# la validation de la transaction, peu après ; les transactions du laboratoire restent courtes. Nom « a0_ » : les
# déclencheurs BEFORE d'un même événement s'exécutent dans l'ordre des noms (octets : « 0 » < « _ » < « a »), donc
# avant a_payload et les b_*, et avant les contraintes CHECK qui comparent recorded_at.
RECORDED_AT_FUNCTION = (
    "CREATE FUNCTION lab.set_recorded_at() RETURNS trigger LANGUAGE plpgsql AS $$ "
    "BEGIN NEW.recorded_at := clock_timestamp(); RETURN NEW; END $$"
)

# Colonnes de recherche contrôlées contre le contenu, par table (« colonne[=clé du contenu][/ts] »).
PAYLOAD_COLUMNS: dict[str, tuple[str, ...]] = {
    "datasets": (
        "dataset_id",
        "version",
        "kind",
        "price_source",
        "symbols",
        "timeframe",
        "period_start/ts",
        "period_end/ts",
        "acquired_at/ts",
        "content_sha256",
        "data_origin",
    ),
    "dataset_quality": (
        "report_id",
        "dataset_id",
        "dataset_version",
        "content_sha256",
        "verdict",
        "checked_at/ts",
        "data_origin",
    ),
    "dataset_lineage": ("dataset_id", "version", "parent_id", "parent_version", "transformation"),
    "instrument_equivalences": (
        "price_source",
        "symbol",
        "revision",
        "underlying",
        "declared_by",
        "declared_at/ts",
        "evidence_kind",
        "evidence_ref",
        "evidence_sha256",
        "justification",
        "name_match_override_reason",
    ),
    "experiments": (
        "experiment_id",
        "registered_at/ts",
        "registered_by",
        "kind",
        "purpose",
        "claim",
        "family",
        "strategy_id",
        "strategy_version",
        "data_origins",
    ),
    "research_runs": (
        "run_id",
        "experiment_id",
        "claim",
        "started_at/ts",
        "started_by",
        "code_ref",
        "code_dirty",
        "environment_sha256",
    ),
    "data_exposures": (
        "exposure_id",
        "exposed_at/ts",
        "role",
        "scope",
        "claim",
        "experiment_id",
        "run_id",
        "batch_id",
        "datasets",
        "start_at=start/ts",
        "end_at=end/ts",
        "data_origins",
        "evidence",
    ),
    "results": (
        "result_id",
        "experiment_id",
        "claim",
        "completed_at/ts",
        "status",
        "decision",
        "n_observations",
        "supersedes_result_id",
        "data_origins",
    ),
    "replay_checks": ("check_id", "result_id", "checked_at/ts", "matched"),
    "strategies": (
        "strategy_id",
        "version",
        "family",
        "approach",
        "horizon",
        "created_at/ts",
        "created_by",
        "code_ref",
    ),
    "strategy_status_changes": (
        "change_id",
        "strategy_id",
        "version",
        "from_status",
        "to_status",
        "decided_at/ts",
        "decided_by",
        "certificate_ref",
    ),
    "knowledge_revisions": (
        "knowledge_id",
        "revision",
        "status",
        "claim",
        "updated_at/ts",
        "updated_by",
        "evidence_data_until/ts",
        "tags",
        "data_origins",
    ),
    "regime_states": (
        "state_id",
        "scope",
        "symbol",
        "asset_class",
        "universe",
        "timeframe",
        "horizon",
        "status",
        "as_of/ts",
        "available_at/ts",
        "valid_until/ts",
        "model_trained_until/ts",
        "validation",
        "experiment_id",
        "data_origin",
    ),
}

# --- règles qui lisent le registre (créées après les tables) ----------------------------------------------------------
RULE_FUNCTIONS: tuple[str, ...] = (
    # Clés de marché d'instruments « source:symbole » : u:<sous-jacent> de toutes les révisions déclarées.
    """CREATE FUNCTION lab.market_keys(instruments text[]) RETURNS text[] LANGUAGE sql STABLE AS $$
        SELECT coalesce(array_agg(DISTINCT 'u:' || e.underlying), '{}'::text[])
        FROM lab.instrument_equivalences AS e WHERE e.price_source || ':' || e.symbol = ANY(instruments)
    $$""",
    # Clés d'une même donnée : symbole exact, ou sous-jacent déclaré.
    """CREATE FUNCTION lab.data_keys(instruments text[]) RETURNS text[] LANGUAGE sql STABLE AS $$
        SELECT lab.market_keys(instruments)
            || ARRAY(SELECT 's:' || substr(k, strpos(k, ':') + 1) FROM unnest(instruments) AS k)
    $$""",
    """CREATE FUNCTION lab.dataset_ids(datasets text[]) RETURNS text[] LANGUAGE sql IMMUTABLE AS $$
        SELECT ARRAY(SELECT split_part(k, '@', 1) FROM unnest(datasets) AS k)
    $$""",
    """CREATE FUNCTION lab.price_sources(instruments text[]) RETURNS text[] LANGUAGE sql IMMUTABLE AS $$
        SELECT ARRAY(SELECT split_part(k, ':', 1) FROM unnest(instruments) AS k)
    $$""",
    """CREATE FUNCTION lab.require_read_committed() RETURNS void LANGUAGE plpgsql AS $$
    BEGIN
        IF current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION 'registre du laboratoire : isolation read committed requise (verrou consultatif)'
                USING ERRCODE = 'check_violation';
        END IF;
    END $$""",
    """CREATE FUNCTION lab.check_equivalence() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        expected integer;
        contradicted text[];
    BEGIN
        PERFORM lab.require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtext('lab.instrument_equivalences'));
        SELECT coalesce(max(revision), 0) + 1 INTO expected FROM lab.instrument_equivalences
            WHERE price_source = NEW.price_source AND symbol = NEW.symbol;
        IF NEW.revision <> expected THEN
            RAISE EXCEPTION '%:% : révision % attendue, % reçue', NEW.price_source, NEW.symbol, expected, NEW.revision
                USING ERRCODE = 'check_violation';
        END IF;
        contradicted := ARRAY(
            SELECT DISTINCT e.underlying FROM lab.instrument_equivalences AS e
            WHERE lab.normalize_symbol_name(e.symbol) = lab.normalize_symbol_name(NEW.symbol)
              AND e.underlying <> NEW.underlying ORDER BY 1);
        IF cardinality(contradicted) > 0 AND NEW.name_match_override_reason IS NULL THEN
            RAISE EXCEPTION '%:% -> % contredit des instruments de même nom (%) : name_match_override_reason exigé',
                NEW.price_source, NEW.symbol, NEW.underlying, array_to_string(contradicted, ', ')
                    USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$""",
    """CREATE FUNCTION lab.check_lineage() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        PERFORM lab.require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtext('lab.dataset_lineage'));
        IF EXISTS (
            WITH RECURSIVE up(k) AS (
                SELECT NEW.parent_id || '@' || NEW.parent_version
                UNION
                SELECT l.parent_id || '@' || l.parent_version FROM lab.dataset_lineage AS l
                JOIN up ON l.dataset_id || '@' || l.version = up.k)
            SELECT 1 FROM up WHERE k = NEW.dataset_id || '@' || NEW.version) THEN
            RAISE EXCEPTION 'cycle de filiation autour de %@%', NEW.dataset_id, NEW.version
                USING ERRCODE = 'check_violation';
        END IF;
        IF (SELECT lab.origin_strength(c.data_origin) > lab.origin_strength(p.data_origin)
            FROM lab.datasets AS c, lab.datasets AS p
            WHERE (c.dataset_id, c.version) = (NEW.dataset_id, NEW.version)
              AND (p.dataset_id, p.version) = (NEW.parent_id, NEW.parent_version)) THEN
            RAISE EXCEPTION 'un jeu dérivé hérite de la provenance la plus faible de ses parents'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$""",
    """CREATE FUNCTION lab.check_experiment_dataset() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        cited jsonb;
        catalogued lab.datasets%ROWTYPE;
    BEGIN
        SELECT item.value INTO cited
            FROM lab.experiments AS e, jsonb_array_elements(e.payload::jsonb -> 'datasets') AS item(value)
            WHERE e.experiment_id = NEW.experiment_id
              AND item.value ->> 'dataset_id' = NEW.dataset_id AND item.value ->> 'version' = NEW.version;
        SELECT * INTO catalogued FROM lab.datasets WHERE dataset_id = NEW.dataset_id AND version = NEW.version;
        IF cited IS NULL OR cited ->> 'content_sha256' <> NEW.content_sha256
           OR cited ->> 'price_source' <> catalogued.price_source
           OR cited ->> 'data_origin' <> catalogued.data_origin
           OR cited -> 'symbols' <> to_jsonb(catalogued.symbols) THEN
            RAISE EXCEPTION 'jeu %@% : absent de la spécification ou différent du catalogue', NEW.dataset_id,
                NEW.version USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$""",
    # Contrôles différés à la validation de la transaction : chaque liaison citée par le contenu est enregistrée.
    """CREATE FUNCTION lab.check_links_complete() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        cited integer;
        linked integer;
    BEGIN
        IF TG_TABLE_NAME = 'experiments' THEN
            cited := jsonb_array_length(NEW.payload::jsonb -> 'datasets');
            SELECT count(*) INTO linked FROM lab.experiment_datasets WHERE experiment_id = NEW.experiment_id;
        ELSIF TG_TABLE_NAME = 'strategy_status_changes' THEN
            cited := jsonb_array_length(NEW.payload::jsonb -> 'evidence_experiment_ids');
            SELECT count(*) INTO linked FROM lab.strategy_status_evidence WHERE change_id = NEW.change_id;
        ELSE
            cited := jsonb_array_length(NEW.payload::jsonb -> 'evidence_experiment_ids');
            SELECT count(*) INTO linked FROM lab.knowledge_evidence
                WHERE knowledge_id = NEW.knowledge_id AND revision = NEW.revision;
        END IF;
        IF cited <> linked THEN
            RAISE EXCEPTION 'lab.% : % liaisons citées, % enregistrées', TG_TABLE_NAME, cited, linked
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NULL;
    END $$""",
    """CREATE FUNCTION lab.check_run() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        open_runs text;
    BEGIN
        PERFORM lab.require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtext('lab.experiment:' || NEW.experiment_id));
        IF NEW.started_at < (SELECT registered_at FROM lab.experiments WHERE experiment_id = NEW.experiment_id) THEN
            RAISE EXCEPTION 'exécution antérieure au préenregistrement' USING ERRCODE = 'check_violation';
        END IF;
        SELECT string_agg(r.run_id::text, ', ') INTO open_runs FROM lab.research_runs AS r
            WHERE r.experiment_id = NEW.experiment_id
              AND NOT EXISTS (SELECT 1 FROM lab.results AS x WHERE x.run_id = r.run_id);
        IF open_runs IS NOT NULL THEN
            RAISE EXCEPTION 'exécution interrompue à clore par un résultat ABORTED avant tout nouvel essai : %',
                open_runs USING ERRCODE = 'check_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM lab.results WHERE experiment_id = NEW.experiment_id AND status = 'ABANDONED') THEN
            RAISE EXCEPTION 'expérience abandonnée : aucune exécution' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$""",
    """CREATE FUNCTION lab.check_exposure() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        doc jsonb := NEW.payload::jsonb;
        missing text;
        new_market text[];
        new_data text[];
        conflicts text;
        segment tstzrange := tstzrange(NEW.start_at, NEW.end_at, '[)');
    BEGIN
        PERFORM lab.require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtext('lab.data_exposures'));
        IF NEW.instruments IS DISTINCT FROM ARRAY(
            SELECT (i.value ->> 'price_source') || ':' || (i.value ->> 'symbol')
            FROM jsonb_array_elements(doc -> 'instruments') WITH ORDINALITY AS i(value, n) ORDER BY i.n) THEN
            RAISE EXCEPTION 'lab.data_exposures : instruments différents du contenu' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.run_id IS NOT NULL THEN
            PERFORM pg_advisory_xact_lock(hashtext('lab.experiment:' || NEW.experiment_id));
            IF EXISTS (SELECT 1 FROM lab.results WHERE run_id = NEW.run_id) THEN
                RAISE EXCEPTION 'exécution % close : aucune nouvelle exposition', NEW.run_id
                    USING ERRCODE = 'check_violation';
            END IF;
            IF NEW.exposed_at < (SELECT started_at FROM lab.research_runs WHERE run_id = NEW.run_id) THEN
                RAISE EXCEPTION 'exposition antérieure au début de l''exécution' USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        IF NEW.role <> 'DECLARED' THEN
            SELECT string_agg(k, ', ') INTO missing FROM unnest(NEW.datasets) AS k
                WHERE NOT EXISTS (SELECT 1 FROM lab.datasets AS d WHERE d.dataset_id || '@' || d.version = k);
            IF missing IS NOT NULL THEN
                RAISE EXCEPTION 'jeux absents du catalogue : %', missing USING ERRCODE = 'check_violation';
            END IF;
            SELECT string_agg(DISTINCT l.parent_id || '@' || l.parent_version, ', ') INTO missing
                FROM lab.dataset_lineage AS l
                WHERE l.dataset_id || '@' || l.version = ANY(NEW.datasets)
                  AND NOT (l.parent_id || '@' || l.parent_version = ANY(NEW.datasets));
            IF missing IS NOT NULL THEN
                RAISE EXCEPTION 'ancêtres absents de l''exposition : %', missing USING ERRCODE = 'check_violation';
            END IF;
            SELECT string_agg(DISTINCT d.price_source || ':' || s, ', ') INTO missing
                FROM lab.datasets AS d, unnest(d.symbols) AS s
                WHERE d.dataset_id || '@' || d.version = ANY(NEW.datasets)
                  AND NOT (d.price_source || ':' || s = ANY(NEW.instruments));
            IF missing IS NOT NULL THEN
                RAISE EXCEPTION 'instruments des jeux absents de l''exposition : %', missing
                    USING ERRCODE = 'check_violation';
            END IF;
            SELECT string_agg(DISTINCT d.data_origin, ', ') INTO missing FROM lab.datasets AS d
                WHERE d.dataset_id || '@' || d.version = ANY(NEW.datasets)
                  AND NOT (d.data_origin = ANY(NEW.data_origins));
            IF missing IS NOT NULL THEN
                RAISE EXCEPTION 'provenances des jeux absentes de l''exposition : %', missing
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        IF NOT NEW.data_origins <@ ARRAY['SIMULATED'] THEN
            SELECT string_agg(k, ', ') INTO missing FROM unnest(NEW.instruments) AS k
                WHERE NOT EXISTS (SELECT 1 FROM lab.instrument_equivalences AS e
                                  WHERE e.price_source || ':' || e.symbol = k);
            IF missing IS NOT NULL THEN
                RAISE EXCEPTION 'équivalence non déclarée : %', missing USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        IF NEW.role <> 'CONFIRMATION' THEN
            RETURN NEW;
        END IF;
        new_market := lab.market_keys(NEW.instruments);
        new_data := lab.data_keys(NEW.instruments);
        SELECT string_agg(c, '; ' ORDER BY c) INTO conflicts FROM (
            SELECT 'SAME_DATA avec ' || p.exposure_id AS c FROM lab.data_exposures AS p
            WHERE p.period && segment AND p.role = 'CONFIRMATION'
              AND NOT (NEW.batch_id IS NOT NULL AND p.batch_id = NEW.batch_id)
              AND (lab.dataset_ids(p.datasets) && lab.dataset_ids(NEW.datasets)
                   OR lab.price_sources(p.instruments) && lab.price_sources(NEW.instruments))
              AND lab.data_keys(p.instruments) && new_data
            UNION ALL
            SELECT 'SAME_MARKET avec ' || p.exposure_id FROM lab.data_exposures AS p
            WHERE p.period && segment AND NEW.claim = 'MARKET' AND p.scope = 'PRICES'
              AND NOT (NEW.batch_id IS NOT NULL AND p.batch_id = NEW.batch_id)
              AND NOT p.data_origins <@ ARRAY['SIMULATED']
              AND lab.market_keys(p.instruments) && new_market
        ) AS found;
        IF conflicts IS NOT NULL THEN
            RAISE EXCEPTION 'confirmation sur des données déjà exposées : %', conflicts
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$""",
    """CREATE FUNCTION lab.check_result() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        doc jsonb := NEW.payload::jsonb;
    BEGIN
        PERFORM lab.require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtext('lab.experiment:' || NEW.experiment_id));
        IF NEW.completed_at < (SELECT registered_at FROM lab.experiments WHERE experiment_id = NEW.experiment_id) THEN
            RAISE EXCEPTION 'résultat antérieur au préenregistrement' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.run_id IS NOT NULL THEN
            IF NEW.completed_at < (SELECT started_at FROM lab.research_runs WHERE run_id = NEW.run_id)
               OR EXISTS (SELECT 1 FROM lab.data_exposures WHERE run_id = NEW.run_id AND exposed_at > NEW.completed_at)
            THEN
                RAISE EXCEPTION 'résultat antérieur à son exécution ou à une de ses expositions'
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        IF NEW.status = 'ABANDONED' AND EXISTS (SELECT 1 FROM lab.research_runs WHERE experiment_id = NEW.experiment_id)
        THEN
            RAISE EXCEPTION 'abandon : seulement avant toute exécution (sinon ABORTED)'
                USING ERRCODE = 'check_violation';
        END IF;
        IF coalesce(doc -> 'opened_holdout', 'null'::jsonb) <> 'null'::jsonb AND NOT EXISTS (
            SELECT 1 FROM lab.data_exposures WHERE run_id = NEW.run_id AND role = 'CONFIRMATION') THEN
            RAISE EXCEPTION 'segment scellé ouvert sans exposition CONFIRMATION consignée'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.supersedes_result_id IS NOT NULL AND NEW.experiment_id IS DISTINCT FROM (
            SELECT experiment_id FROM lab.results WHERE result_id = NEW.supersedes_result_id) THEN
            RAISE EXCEPTION 'un résultat ne remplace qu''un résultat de la même expérience'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$""",
    # Un rejeu ne relit que des contenus déjà exposés par l'exécution d'origine, sous la même spécification et la même
    # graine. Il vérifie la reproductibilité seulement : jamais une confirmation, une réplication ni une preuve.
    """CREATE FUNCTION lab.check_replay() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        replay jsonb := NEW.payload::jsonb -> 'replay';
        origin lab.results%ROWTYPE;
        spec jsonb;
        unseen text;
    BEGIN
        SELECT * INTO origin FROM lab.results WHERE result_id = NEW.result_id;
        IF origin.run_id IS NULL THEN
            RAISE EXCEPTION 'un rejeu vise un résultat exécuté' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.checked_at < origin.completed_at THEN
            RAISE EXCEPTION 'rejeu antérieur au résultat' USING ERRCODE = 'check_violation';
        END IF;
        SELECT payload::jsonb INTO spec FROM lab.experiments WHERE experiment_id = origin.experiment_id;
        IF replay ->> 'spec_sha256' IS DISTINCT FROM spec ->> 'spec_sha256'
           OR replay -> 'seed' IS DISTINCT FROM spec -> 'seed' THEN
            RAISE EXCEPTION 'rejeu : spécification ou graine différente de l''expérience'
                USING ERRCODE = 'check_violation';
        END IF;
        SELECT string_agg(h, ', ') INTO unseen FROM jsonb_array_elements_text(replay -> 'dataset_sha256s') AS h
            WHERE NOT EXISTS (
                SELECT 1 FROM lab.data_exposures AS e, unnest(e.datasets) AS k, lab.datasets AS d
                WHERE e.run_id = origin.run_id AND d.dataset_id || '@' || d.version = k AND d.content_sha256 = h);
        IF unseen IS NOT NULL THEN
            RAISE EXCEPTION 'rejeu : contenus non exposés par l''exécution d''origine : %', unseen
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$""",
    """CREATE FUNCTION lab.check_status_change() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        head_id uuid;
        head_status text;
        head_seq integer;
        decision jsonb;
    BEGIN
        PERFORM lab.require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtext('lab.strategy:' || NEW.strategy_id || '@' || NEW.version));
        SELECT change_id, to_status, seq INTO head_id, head_status, head_seq FROM lab.strategy_status_changes
            WHERE strategy_id = NEW.strategy_id AND version = NEW.version ORDER BY seq DESC LIMIT 1;
        IF NEW.previous_change_id IS DISTINCT FROM head_id OR NEW.from_status IS DISTINCT FROM head_status THEN
            RAISE EXCEPTION '%@% : la décision ne vise pas la tête du journal (%, %)', NEW.strategy_id, NEW.version,
                head_id, head_status USING ERRCODE = 'check_violation';
        END IF;
        NEW.seq := coalesce(head_seq + 1, 0);
        IF NEW.decided_by = 'LAB_AGENT' AND EXISTS (
            SELECT 1 FROM lab.strategy_status_changes
            WHERE strategy_id = NEW.strategy_id AND version = NEW.version AND decided_by = 'OWNER') THEN
            RAISE EXCEPTION 'stratégie sortie du laboratoire : décision du propriétaire seulement'
                USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.decided_by = 'OWNER' THEN
            -- Le changement reproduit exactement la décision signée (core status_change_refusals, ADR 0036) ; la
            -- signature Ed25519 est vérifiée par la commande d'administration et par chaque lecteur (clé publique
            -- owner), jamais crue sur la foi de cette ligne.
            decision := NEW.owner_envelope::jsonb -> 'payload';
            IF NEW.owner_envelope::jsonb ->> 'doc_type' IS DISTINCT FROM 'StrategyStatusDecision'
               OR coalesce(NEW.owner_envelope::jsonb ->> 'key_id', '') NOT LIKE 'owner-%'
               OR decision ->> 'scope' IS DISTINCT FROM 'DEMO'
               OR decision ->> 'decision_id' IS DISTINCT FROM NEW.owner_decision_id::text
               OR decision ->> 'strategy_id' IS DISTINCT FROM NEW.strategy_id
               OR decision ->> 'version' IS DISTINCT FROM NEW.version
               OR decision ->> 'from_status' IS DISTINCT FROM NEW.from_status
               OR decision ->> 'to_status' IS DISTINCT FROM NEW.to_status
               OR decision ->> 'previous_change_id' IS DISTINCT FROM NEW.previous_change_id::text
               OR decision ->> 'reason' IS DISTINCT FROM NEW.payload::jsonb ->> 'reason'
               OR coalesce(decision -> 'evidence_experiment_ids', '[]'::jsonb)
                  IS DISTINCT FROM coalesce(NEW.payload::jsonb -> 'evidence_experiment_ids', '[]'::jsonb)
               OR decision ->> 'certificate_ref' IS DISTINCT FROM NEW.certificate_ref::text THEN
                RAISE EXCEPTION 'décision du propriétaire : enveloppe StrategyStatusDecision non concordante'
                    USING ERRCODE = 'check_violation';
            END IF;
            IF decision ->> 'strategy_spec_sha256' IS DISTINCT FROM (
                SELECT payload_sha256::text FROM lab.strategies
                WHERE strategy_id = NEW.strategy_id AND version = NEW.version) THEN
                RAISE EXCEPTION 'décision du propriétaire : la spécification enregistrée n''est pas celle visée'
                    USING ERRCODE = 'check_violation';
            END IF;
            -- NEW.recorded_at est l'instant d'insertion posé par lab.set_recorded_at (déclencheur a0_, exécuté avant)
            IF NOT coalesce(NEW.recorded_at >= (decision ->> 'valid_from')::timestamptz
                            AND NEW.recorded_at < (decision ->> 'valid_until')::timestamptz
                            AND NEW.decided_at >= (decision ->> 'valid_from')::timestamptz
                            AND NEW.decided_at < (decision ->> 'valid_until')::timestamptz, false) THEN
                RAISE EXCEPTION 'décision du propriétaire hors de sa fenêtre d''enregistrement'
                    USING ERRCODE = 'check_violation';
            END IF;
        END IF;
        RETURN NEW;
    END $$""",
    """CREATE FUNCTION lab.check_cited_experiment() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        doc jsonb;
        market boolean;
    BEGIN
        IF TG_TABLE_NAME = 'strategy_status_evidence' THEN
            SELECT payload::jsonb, true INTO doc, market FROM lab.strategy_status_changes
                WHERE change_id = NEW.change_id;
        ELSE
            SELECT payload::jsonb, claim = 'MARKET' INTO doc, market FROM lab.knowledge_revisions
                WHERE knowledge_id = NEW.knowledge_id AND revision = NEW.revision;
        END IF;
        IF NOT (doc -> 'evidence_experiment_ids') ? NEW.experiment_id::text THEN
            RAISE EXCEPTION 'lab.% : expérience % non citée par le contenu', TG_TABLE_NAME, NEW.experiment_id
                USING ERRCODE = 'check_violation';
        END IF;
        IF market AND (SELECT claim FROM lab.experiments WHERE experiment_id = NEW.experiment_id) <> 'MARKET' THEN
            RAISE EXCEPTION 'une preuve MARKET ne cite que des expériences MARKET' USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$""",
    """CREATE FUNCTION lab.check_knowledge() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE
        expected integer;
        previous timestamptz;
    BEGIN
        PERFORM lab.require_read_committed();
        PERFORM pg_advisory_xact_lock(hashtext('lab.knowledge:' || NEW.knowledge_id));
        SELECT coalesce(max(revision), 0) + 1, max(updated_at) INTO expected, previous FROM lab.knowledge_revisions
            WHERE knowledge_id = NEW.knowledge_id;
        IF NEW.revision <> expected THEN
            RAISE EXCEPTION 'connaissance % : révision % attendue', NEW.knowledge_id, expected
                USING ERRCODE = 'check_violation';
        END IF;
        IF previous IS NOT NULL AND NEW.updated_at < previous THEN
            RAISE EXCEPTION 'connaissance % : révision rétroactive', NEW.knowledge_id USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$""",
)

TRIGGERS: tuple[str, ...] = (
    "CREATE TRIGGER b_equivalence BEFORE INSERT ON lab.instrument_equivalences "
    "FOR EACH ROW EXECUTE FUNCTION lab.check_equivalence()",
    "CREATE TRIGGER b_lineage BEFORE INSERT ON lab.dataset_lineage FOR EACH ROW EXECUTE FUNCTION lab.check_lineage()",
    "CREATE TRIGGER b_cited BEFORE INSERT ON lab.experiment_datasets "
    "FOR EACH ROW EXECUTE FUNCTION lab.check_experiment_dataset()",
    "CREATE TRIGGER b_run BEFORE INSERT ON lab.research_runs FOR EACH ROW EXECUTE FUNCTION lab.check_run()",
    "CREATE TRIGGER b_exposure BEFORE INSERT ON lab.data_exposures FOR EACH ROW EXECUTE FUNCTION lab.check_exposure()",
    "CREATE TRIGGER b_result BEFORE INSERT ON lab.results FOR EACH ROW EXECUTE FUNCTION lab.check_result()",
    "CREATE TRIGGER b_replay BEFORE INSERT ON lab.replay_checks FOR EACH ROW EXECUTE FUNCTION lab.check_replay()",
    "CREATE TRIGGER b_status BEFORE INSERT ON lab.strategy_status_changes "
    "FOR EACH ROW EXECUTE FUNCTION lab.check_status_change()",
    "CREATE TRIGGER b_cited BEFORE INSERT ON lab.strategy_status_evidence "
    "FOR EACH ROW EXECUTE FUNCTION lab.check_cited_experiment()",
    "CREATE TRIGGER b_knowledge BEFORE INSERT ON lab.knowledge_revisions "
    "FOR EACH ROW EXECUTE FUNCTION lab.check_knowledge()",
    "CREATE TRIGGER b_cited BEFORE INSERT ON lab.knowledge_evidence "
    "FOR EACH ROW EXECUTE FUNCTION lab.check_cited_experiment()",
    *(
        f"CREATE CONSTRAINT TRIGGER links_complete AFTER INSERT ON lab.{table} DEFERRABLE INITIALLY DEFERRED "
        "FOR EACH ROW EXECUTE FUNCTION lab.check_links_complete()"
        for table in ("experiments", "strategy_status_changes", "knowledge_revisions")
    ),
)

INDEXES: tuple[str, ...] = (
    "CREATE INDEX datasets_period ON lab.datasets USING gist (period)",
    "CREATE INDEX exposures_period ON lab.data_exposures USING gist (period)",
    "CREATE INDEX exposures_instruments ON lab.data_exposures USING gin (instruments)",
    "CREATE INDEX exposures_datasets ON lab.data_exposures USING gin (datasets)",
    "CREATE INDEX exposures_run ON lab.data_exposures (run_id)",
    "CREATE INDEX equivalences_underlying ON lab.instrument_equivalences (underlying)",
    "CREATE INDEX runs_experiment ON lab.research_runs (experiment_id)",
    "CREATE INDEX results_experiment ON lab.results (experiment_id)",
    "CREATE INDEX experiments_family ON lab.experiments (family)",
    "CREATE INDEX knowledge_as_of ON lab.knowledge_revisions (knowledge_id, updated_at)",
    "CREATE INDEX knowledge_recorded ON lab.knowledge_revisions (recorded_at)",
    "CREATE INDEX knowledge_tags ON lab.knowledge_revisions USING gin (tags)",
    "CREATE INDEX regimes_lookup ON lab.regime_states (scope, symbol, timeframe, available_at DESC)",
    "CREATE INDEX regimes_valid_until ON lab.regime_states (valid_until)",
)

POLICIES: tuple[str, ...] = (
    "ALTER TABLE lab.strategy_status_changes ENABLE ROW LEVEL SECURITY",
    "CREATE POLICY read_all ON lab.strategy_status_changes FOR SELECT USING (true)",
    "CREATE POLICY lab_proposes ON lab.strategy_status_changes FOR INSERT TO tia_lab "
    "WITH CHECK (decided_by = 'LAB_AGENT' AND to_status IN ('DRAFT', 'LAB_CANDIDATE', 'RETIRED'))",
    "CREATE POLICY owner_decides ON lab.strategy_status_changes FOR INSERT TO tia_ops "
    "WITH CHECK (decided_by = 'OWNER')",
)


def _placeholders() -> tuple[str, ...]:
    """Les quatre tables provisoires de la 0001, à l'identique (descente)."""
    origin = "data_origin text NOT NULL CHECK (data_origin IN ('EXTERNAL_HISTORICAL', 'XM_DEMO', 'SIMULATED'))"
    return tuple(
        f"CREATE TABLE lab.{name} (item_id text PRIMARY KEY, {origin}, {PAYLOAD}, {RECORDED})" for name in r.LAB_TABLES
    )


def _refuse_if_rows(tables: tuple[str, ...], message: str) -> str:
    count = " + ".join(f"(SELECT count(*) FROM lab.{table})" for table in tables)  # noqa: S608 - constantes de roles
    return (
        "DO $$ DECLARE n bigint; BEGIN "
        f"SELECT {count} INTO n; "
        f"IF n > 0 THEN RAISE EXCEPTION '{message}', n USING ERRCODE = 'object_not_in_prerequisite_state'; END IF; "
        "END $$"
    )


def upgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(
        _refuse_if_rows(
            r.LAB_TABLES,
            "migration 0002 : les tables provisoires du schéma lab contiennent % lignes ; reprise distincte requise",
        )
    )
    for name in r.LAB_TABLES:
        op.execute(f"DROP TABLE lab.{name}")
    for ddl in PURE_FUNCTIONS:
        op.execute(ddl)
    for ddl in TABLES:
        op.execute(ddl)
    for ddl in RULE_FUNCTIONS:
        op.execute(ddl)
    op.execute(RECORDED_AT_FUNCTION)
    for table in r.LAB_REGISTRY_TABLES:
        op.execute(
            f"CREATE TRIGGER a0_recorded_at BEFORE INSERT ON lab.{table} "
            "FOR EACH ROW EXECUTE FUNCTION lab.set_recorded_at()"
        )
    for table, columns in PAYLOAD_COLUMNS.items():
        arguments = ", ".join(f"'{column}'" for column in columns)
        op.execute(
            f"CREATE TRIGGER a_payload BEFORE INSERT ON lab.{table} "
            f"FOR EACH ROW EXECUTE FUNCTION lab.check_payload({arguments})"
        )
    for ddl in TRIGGERS + INDEXES + POLICIES:
        op.execute(ddl)
    for table in r.LAB_REGISTRY_TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON lab.{table} "
            "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON lab.{table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
        )
        op.execute(f"GRANT SELECT ON lab.{table} TO {', '.join(r.lab_select_roles(table))}")
        op.execute(f"GRANT INSERT ON lab.{table} TO {', '.join(r.lab_insert_roles(table))}")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(
        _refuse_if_rows(
            r.LAB_REGISTRY_TABLES,
            "descente de la 0002 refusée : le registre du laboratoire contient % lignes (résultats à préserver)",
        )
    )
    for table in reversed(r.LAB_REGISTRY_TABLES):
        op.execute(f"DROP TABLE lab.{table}")
    op.execute(
        "DO $$ DECLARE f regprocedure; BEGIN "
        "FOR f IN SELECT p.oid::regprocedure FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace "
        "WHERE n.nspname = 'lab' LOOP EXECUTE 'DROP FUNCTION ' || f; END LOOP; END $$"
    )
    for ddl in _placeholders():
        op.execute(ddl)
    for table in r.LAB_TABLES:
        op.execute(f"GRANT SELECT, INSERT ON lab.{table} TO tia_lab")
        op.execute(f"GRANT SELECT ON lab.{table} TO tia_ops, tia_ui, tia_agent")
    op.execute("RESET ROLE")
