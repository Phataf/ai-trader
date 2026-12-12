"""Quarantaine persistante des sources externes (chantier 3, ADR 0038 § 5 ; numéro provisoire).

DDL et matrice de droits acceptées par la coordination le 2026-12-12 pour une exécution sur des bases jetables
seulement : ce n'est ni une preuve, ni un accord pour fusionner ou toucher ``traderia_dev``, qui attendent les résultats
PostgreSQL (``docs/reports/2026-12-08-chantier-3-proposition-0011.md``). Rôle ``tia_sources`` accordé en principe par le
propriétaire le 2026-12-08.

- ``tia.source_items`` : contenus collectés, en ajout seul, données non fiables. Les contraintes refusent ce que
  ``traderia.sources.store.QuarantineStore`` refuse : contenu sans droit de conservation, origine XM, révision
  orpheline, d'une autre source, d'un autre type, d'une autre provenance
  ou d'une autre référence, saut de révision, branche, seconde chaîne
  pour une même référence. Les messages citent la règle, jamais le contenu
  (déclencheur ``c_rules``, avant les contraintes).
- ``tia.source_item_visibility`` : marque de visibilité posée à la validation de la transaction, sous la barrière
  ``roles.SOURCES_COMMIT_FENCE`` (même mécanisme que la 0006, barrière propre aux sources). Un lecteur prend la
  barrière en exclusif, relève l'heure ``L`` et ne sert qu'un instant ``t <= L - VISIBILITY_MARGIN``.
- Environnement : table exemptée de la garde de la 0003 (``roles.ENVIRONMENT_EXEMPT``), avec sa garde propre : une
  base ``OPERATIONAL`` refuse ``SIMULATED`` ; une base ``SIMULATION`` admet ``EXTERNAL_HISTORICAL`` et ``SIMULATED``.
- Rôle ``tia_sources`` : créé sans connexion (``LOGIN`` d'un rôle existant jamais modifié), aucun autre attribut,
  aucune appartenance ; ``INSERT`` sur
  ``source_items`` et ``SELECT`` sur ses colonnes hors contenu (``roles.SOURCES_WRITER_COLUMNS`` : sans titre, corps
  ni adresse : il n'a pas besoin de relire un contenu non fiable), plus la lecture du type
  d'environnement comme tout service. Aucun accès au schéma
  ``lab``, aux tables financières, aux fonctions du courtier ni aux budgets.

Descente refusée si un contenu ou une marque existe.

Revision ID: 0011
Revises: 0009 (provisoire : 0010 du chantier 2 en cours ; numéro définitif selon l'ordre d'arrivée sur main)
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0011"
down_revision = "0009"
branch_labels = None
depends_on = None

ROLE = r.SOURCES_SERVICE_ROLE
FENCE_CLASS, FENCE_KEY = r.SOURCES_COMMIT_FENCE
SEARCH_PATH = r.SOURCES_FUNCTION_SEARCH_PATH

# Constantes propres à la 0011, recopiées du contrat (test d'égalité avec core.contracts.sources).
KINDS = (
    "MARKET_DATA",
    "CALENDAR",
    "NEWS",
    "MACRO",
    "FUNDAMENTAL",
    "SENTIMENT",
    "POSITIONING",
    "RESEARCH",
    "SOCIAL",
    "OFFICIAL",
    "OTHER",
)
ORIGINS = ("EXTERNAL_HISTORICAL", "SIMULATED")  # jamais XM_DEMO ni XM_REAL
ACQUISITIONS = ("LIVE", "HISTORICAL_DOWNLOAD", "SIMULATED")
BASES = ("OBSERVED_FETCH", "OFFICIAL_VINTAGE", "PROVIDER_CLAIM")
SOURCE_ID = ("^[a-z0-9][a-z0-9_.-]+$", 2, 64)  # motif, longueurs (Slug)
URL = ("^https?://", 2000)
SYMBOL = ("[A-Za-z0-9._#-]", 32)  # caractères, longueur (Symbol)
# Tableau relu en texte : un élément vide, avec espace, virgule, guillemet ou accolade y est entre guillemets, donc
# refusé. Seul le symbole « NULL », valide pour le contrat, est aussi mis entre guillemets.
_ELEMENT = f'({SYMBOL[0]}{{1,{SYMBOL[1]}}}|"[Nn][Uu][Ll][Ll]")'
SYMBOLS_TEXT = f"^[{{]({_ELEMENT}(,{_ELEMENT})*)?[}}]$"


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


# Règles de la table, écrites une seule fois (``@colonne``) : contraintes ``CHECK`` nommées, et déclencheur
# ``c_rules`` qui refuse AVANT elles. PostgreSQL cite la ligne dans le détail d'une violation de contrainte (valeurs
# insérées comprises, même sans droit de lecture) : le déclencheur ne cite que le nom de la règle. Les contraintes
# restent, second verrou. Mêmes règles que ``SourceItem._coherence`` (implications, pas des équivalences).
REQUIRED = (
    "item_id",
    "chain_id",
    "source_id",
    "kind",
    "data_origin",
    "acquisition",
    "availability_basis",
    "fetched_at",
    "available_at",
    "revision",
    "body",
    "symbols",
    "language",
    "content_sha256",
    "rights",
    "recorded_at",
)
RULES: dict[str, str] = {
    "required": f"num_nulls({', '.join('@' + c for c in REQUIRED)}) = 0",
    "source_id": f"@source_id ~ '{SOURCE_ID[0]}' AND char_length(@source_id) BETWEEN {SOURCE_ID[1]} AND {SOURCE_ID[2]}",
    "kind": f"@kind IN ({_in(KINDS)})",
    "data_origin": f"@data_origin IN ({_in(ORIGINS)})",
    "acquisition": f"@acquisition IN ({_in(ACQUISITIONS)})",
    "availability_basis": f"@availability_basis IN ({_in(BASES)})",
    "revision": "@revision >= 1",
    "external_ref": "char_length(@external_ref) BETWEEN 1 AND 300",
    "title": "char_length(@title) <= 500",
    "body": (
        f"char_length(@body) <= {r.SOURCE_ITEM_BODY_MAX_CHARS} "
        f"AND octet_length(@body) <= {r.SOURCE_ITEM_BODY_MAX_BYTES}"
    ),
    "url": f"char_length(@url) <= {URL[1]} AND @url ~ '{URL[0]}'",
    "symbols": (
        f"cardinality(@symbols) <= 50 AND num_nulls(VARIADIC @symbols) = 0 AND @symbols::text ~ '{SYMBOLS_TEXT}'"
    ),
    "language": "char_length(@language) BETWEEN 2 AND 8",
    "content_sha256": "@content_sha256 ~ '^[0-9a-f]{64}$'",
    # même calcul que SourceItem.digest : la déduplication repose sur cette empreinte
    "digest": ("@content_sha256 = encode(sha256(convert_to(coalesce(@title, '') || chr(10) || @body, 'UTF8')), 'hex')"),
    # comparaison à un booléen JSON : droit absent, nul ou texte 'true' = refus
    "rights": (
        "jsonb_typeof(@rights) = 'object' AND coalesce(@rights -> 'storage' = 'true'::jsonb, false) "
        "AND coalesce(@rights -> 'automated_collection' = 'true'::jsonb, false)"
    ),
    # un droit accordé cite sa preuve et sa date de lecture (LicenceRights)
    "rights_evidence": (
        "coalesce(@rights ->> 'evidence', '') ~ '\\S' "
        "AND coalesce(@rights ->> 'reviewed_on', '') ~ '^\\d{4}-\\d{2}-\\d{2}$'"
    ),
    "first_revision": "(@revision = 1) = (@supersedes IS NULL)",
    "not_own_successor": "@supersedes IS DISTINCT FROM @item_id",
    "revision_has_ref": "@revision = 1 OR @external_ref IS NOT NULL",
    "chain_start": "@revision > 1 OR @chain_id = @item_id",
    "recorded_after_fetch": "@recorded_at >= @fetched_at",
    "available_by_fetch": "@available_at <= @fetched_at",
    "simulated": "(@data_origin = 'SIMULATED') = (@acquisition = 'SIMULATED')",
    "live_observed": (
        "@acquisition <> 'LIVE' OR (@availability_basis = 'OBSERVED_FETCH' AND @available_at = @fetched_at)"
    ),
    "download_not_observed": "@acquisition <> 'HISTORICAL_DOWNLOAD' OR @availability_basis <> 'OBSERVED_FETCH'",
    "vintage": "@availability_basis <> 'OFFICIAL_VINTAGE' OR @vintage IS NOT NULL",
}
CONSTRAINTS = ",\n        ".join(
    f"CONSTRAINT source_items_{name} CHECK ({rule.replace('@', '')})" for name, rule in RULES.items()
)
RULE_CHECKS = "\n".join(
    f"        IF ({rule.replace('@', 'NEW.')}) IS FALSE THEN RAISE EXCEPTION 'quarantaine : règle {name} refusée' "
    "USING ERRCODE = 'check_violation'; END IF;"
    for name, rule in RULES.items()
)

TABLES: tuple[str, ...] = (
    f"""CREATE TABLE tia.source_items (
        item_id uuid PRIMARY KEY,
        chain_id uuid NOT NULL,
        source_id text NOT NULL,
        kind text NOT NULL,
        data_origin text NOT NULL,
        acquisition text NOT NULL,
        availability_basis text NOT NULL,
        fetched_at timestamptz NOT NULL,
        published_at timestamptz,
        available_at timestamptz NOT NULL,
        revision integer NOT NULL,
        supersedes uuid UNIQUE REFERENCES tia.source_items (item_id),
        vintage date,
        external_ref text,
        title text,
        body text NOT NULL,
        url text,
        symbols text[] NOT NULL DEFAULT '{{}}',
        language text NOT NULL,
        content_sha256 text NOT NULL,
        rights jsonb NOT NULL,
        recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
        {CONSTRAINTS}
    )""",
    "CREATE UNIQUE INDEX source_items_one_chain ON tia.source_items (source_id, external_ref) WHERE revision = 1",
    "CREATE INDEX source_items_by_hash ON tia.source_items (source_id, content_sha256)",
    "CREATE INDEX source_items_by_kind ON tia.source_items (kind, available_at)",
    "CREATE INDEX source_items_by_chain ON tia.source_items (chain_id, revision)",
    """CREATE TABLE tia.source_item_visibility (
        item_id uuid PRIMARY KEY REFERENCES tia.source_items (item_id),
        recorded_at timestamptz NOT NULL,
        visible_from timestamptz NOT NULL,
        CHECK (visible_from >= recorded_at)
    )""",
)

# Chaîne de révisions : la révision précédente fixe la chaîne ; l'appelant ne la choisit pas. Les messages citent la
# règle, jamais le contenu. recorded_at est toujours l'horloge de la base.
SUCCESSION_FUNCTION = f"""CREATE FUNCTION tia.check_source_succession() RETURNS trigger LANGUAGE plpgsql
    SET search_path = {SEARCH_PATH} AS $$
    DECLARE
        prev record;
    BEGIN
        NEW.recorded_at := clock_timestamp();
        IF NEW.supersedes IS NULL THEN
            RETURN NEW;
        END IF;
        -- colonnes lisibles par l'écrivain seulement (le déclencheur s'exécute avec ses droits)
        SELECT source_id, kind, data_origin, external_ref, revision, chain_id INTO prev
            FROM tia.source_items WHERE item_id = NEW.supersedes;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'quarantaine : la révision précédente est inconnue' USING ERRCODE = 'foreign_key_violation';
        END IF;
        IF prev.source_id <> NEW.source_id OR prev.kind <> NEW.kind THEN
            RAISE EXCEPTION 'quarantaine : une révision succède à un contenu de la même source et du même type'
                USING ERRCODE = 'check_violation';
        END IF;
        IF prev.external_ref IS DISTINCT FROM NEW.external_ref THEN
            RAISE EXCEPTION 'quarantaine : une révision succède à un contenu de même référence externe'
                USING ERRCODE = 'check_violation';
        END IF;
        IF prev.data_origin <> NEW.data_origin THEN
            RAISE EXCEPTION 'quarantaine : une révision garde la provenance de la précédente'
                USING ERRCODE = 'check_violation';
        END IF;
        IF prev.revision + 1 <> NEW.revision THEN
            RAISE EXCEPTION 'quarantaine : les révisions se suivent' USING ERRCODE = 'check_violation';
        END IF;
        IF NEW.chain_id <> prev.chain_id THEN
            RAISE EXCEPTION 'quarantaine : la chaîne est celle de la révision précédente'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""  # noqa: S608 - constantes de roles

# Après a_environment et b_succession (ordre alphabétique ; b pose recorded_at), avant les contraintes.
RULES_FUNCTION = f"""CREATE FUNCTION tia.check_source_rules() RETURNS trigger LANGUAGE plpgsql
    SET search_path = {SEARCH_PATH} AS $$
    BEGIN
{RULE_CHECKS}
        RETURN NEW;
    END $$"""

# Garde propre à la table (exemptée de la 0003) : base OPERATIONAL sans contenu SIMULATED ; base sans type : refus.
ENVIRONMENT_FUNCTION = f"""CREATE FUNCTION tia.guard_source_environment() RETURNS trigger LANGUAGE plpgsql
    SET search_path = {SEARCH_PATH} AS $$
    DECLARE
        environment text := tia.environment_kind();
    BEGIN
        IF environment IS NULL THEN
            RAISE EXCEPTION 'base sans type d''environnement : écriture refusée dans source_items'
                USING ERRCODE = 'check_violation';
        END IF;
        IF environment = 'OPERATIONAL' AND NEW.data_origin = 'SIMULATED' THEN
            RAISE EXCEPTION 'provenance SIMULATED refusée dans source_items : base OPERATIONAL'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

# Marque de visibilité : insertion depuis tia.mark_source_visible seulement (profondeur 2), horodatée par le serveur.
MARK_GUARD_FUNCTION = f"""CREATE FUNCTION tia.guard_source_visibility_mark() RETURNS trigger LANGUAGE plpgsql
    SET search_path = {SEARCH_PATH} AS $$
    BEGIN
        IF pg_trigger_depth() <> 2 THEN
            RAISE EXCEPTION 'marque de visibilité : écrite par tia.mark_source_visible seulement'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        NEW.visible_from := clock_timestamp();
        IF NEW.visible_from < NEW.recorded_at THEN
            RAISE EXCEPTION 'marque de visibilité antérieure à l''enregistrement (horloge de la base reculée)'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$"""

# Déclencheur de contrainte différé : barrière partagée d'abord, horodatage ensuite (preuve de la 0006) ; attente
# bornée, échec fermé : toute la transaction de l'écrivain est annulée, jamais un contenu sans marque.
MARK_FUNCTION = f"""CREATE FUNCTION tia.mark_source_visible() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
    SET search_path = {SEARCH_PATH} SET lock_timeout = '{r.SOURCES_FENCE_LOCK_TIMEOUT}' AS $$
    BEGIN
        PERFORM pg_advisory_xact_lock_shared({FENCE_CLASS}, {FENCE_KEY});
        INSERT INTO tia.source_item_visibility (item_id, recorded_at, visible_from)
            VALUES (NEW.item_id, NEW.recorded_at, clock_timestamp());
        RETURN NULL;
    END $$"""  # noqa: S608 - constantes de roles


def _refuse_if_rows() -> str:
    count = " + ".join(f"(SELECT count(*) FROM tia.{t})" for t in r.SOURCE_TABLES)  # noqa: S608 - constantes de roles
    return (
        "DO $$ DECLARE n bigint; BEGIN "
        f"SELECT {count} INTO n; "
        "IF n > 0 THEN RAISE EXCEPTION 'descente de la 0011 refusée : % contenus ou marques de quarantaine à "
        "préserver', n USING ERRCODE = 'object_not_in_prerequisite_state'; END IF; END $$"
    )


def _role_setup(role: str = ROLE) -> str:
    """Nom en paramètre pour le test, qui emploie un rôle jetable. ``LOGIN`` n'est jamais touché sur un rôle existant ;
    ``ALTER ROLE`` ne s'exécute que si un attribut dangereux est présent."""
    timeouts = " ".join(
        f"EXECUTE format('ALTER ROLE {role} IN DATABASE %I SET {name} = ''{value}''', current_database());"
        for name, value in r.SOURCES_ROLE_TIMEOUTS.items()
    )
    return (
        f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN "  # noqa: S608 - constantes de roles
        f"CREATE ROLE {role} NOLOGIN; END IF; "
        f"IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}' AND "
        "(rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)) THEN "
        f"ALTER ROLE {role} {r.SOURCES_ROLE_ATTRIBUTES}; END IF; "
        "IF EXISTS (SELECT 1 FROM pg_auth_members AS m JOIN pg_roles AS o ON o.oid IN (m.roleid, m.member) "
        f"WHERE o.rolname = '{role}') THEN "
        "RAISE EXCEPTION 'migration 0011 refusée : le rôle de collecte des sources a une appartenance inattendue' "
        f"USING ERRCODE = 'object_not_in_prerequisite_state'; END IF; {timeouts} END $$"
    )


def _role_reset() -> str:
    resets = " ".join(
        f"EXECUTE format('ALTER ROLE {ROLE} IN DATABASE %I RESET {name}', current_database());"
        for name in r.SOURCES_ROLE_TIMEOUTS
    )
    return f"DO $$ BEGIN {resets} END $$"


def upgrade() -> None:
    op.execute(_role_setup())
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for ddl in TABLES:
        op.execute(ddl)
    for function in (SUCCESSION_FUNCTION, RULES_FUNCTION, ENVIRONMENT_FUNCTION, MARK_GUARD_FUNCTION, MARK_FUNCTION):
        op.execute(function)
    for signature in r.SOURCES_TRIGGER_FUNCTIONS:
        op.execute(f"REVOKE ALL ON FUNCTION tia.{signature} FROM PUBLIC")
    op.execute(
        "CREATE TRIGGER a_environment BEFORE INSERT ON tia.source_items "
        "FOR EACH ROW EXECUTE FUNCTION tia.guard_source_environment()"
    )
    op.execute(
        "CREATE TRIGGER b_succession BEFORE INSERT ON tia.source_items "
        "FOR EACH ROW EXECUTE FUNCTION tia.check_source_succession()"
    )
    op.execute(
        "CREATE TRIGGER c_rules BEFORE INSERT ON tia.source_items "
        "FOR EACH ROW EXECUTE FUNCTION tia.check_source_rules()"
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER z_mark_visible AFTER INSERT ON tia.source_items DEFERRABLE INITIALLY DEFERRED "
        "FOR EACH ROW EXECUTE FUNCTION tia.mark_source_visible()"
    )
    op.execute(
        "CREATE TRIGGER a_guard BEFORE INSERT ON tia.source_item_visibility "
        "FOR EACH ROW EXECUTE FUNCTION tia.guard_source_visibility_mark()"
    )
    for table in r.SOURCE_TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON tia.{table} "
            "FOR EACH ROW EXECUTE FUNCTION tia.forbid_change()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON tia.{table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION tia.forbid_change()"
        )
    op.execute(f"GRANT USAGE ON SCHEMA tia TO {ROLE}")
    for table, grants in r.SOURCES_TABLE_GRANTS.items():
        for privilege, roles in grants.items():
            op.execute(f"GRANT {privilege} ON tia.{table} TO {', '.join(roles)}")
    op.execute(f"GRANT SELECT ({', '.join(r.SOURCES_WRITER_COLUMNS)}) ON tia.source_items TO {ROLE}")
    for signature, roles in r.SOURCES_FUNCTION_GRANTS.items():
        op.execute(f"GRANT EXECUTE ON FUNCTION tia.{signature} TO {', '.join(roles)}")
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(_refuse_if_rows())
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for signature in r.SOURCES_FUNCTION_GRANTS:
        op.execute(f"REVOKE EXECUTE ON FUNCTION tia.{signature} FROM {ROLE}")
    op.execute(f"REVOKE SELECT ON tia.environment FROM {ROLE}")  # noqa: S608 - constante de roles
    for table in reversed(r.SOURCE_TABLES):
        op.execute(f"DROP TABLE tia.{table}")
    for signature in reversed(r.SOURCES_TRIGGER_FUNCTIONS):
        op.execute(f"DROP FUNCTION tia.{signature}")
    op.execute(f"REVOKE USAGE ON SCHEMA tia FROM {ROLE}")
    op.execute("RESET ROLE")
    op.execute(_role_reset())  # le rôle de grappe est conservé, comme pour la 0001 et la 0008
