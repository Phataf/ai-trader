"""Vues de lecture de la simulation pour l'interface (chantier 4).

- **Sept vues** (``roles.UI_SIMULATION_VIEW_COLUMNS``) : intentions, décisions du risque et de la conformité, commandes,
  exécutions, positions et blocages durables. Elles ne rendent que les champs affichés : aucun texte libre, aucun numéro
  de compte, serveur, commentaire ni identifiant du courtier. Provenance ``SIMULATED`` seulement.
- **Droits** : ``tia_ui`` les lit sur une base de type ``SIMULATION`` seulement. Sur une base ``OPERATIONAL``, les vues
  existent sans aucun lecteur : la liste exacte de l'API du propriétaire ne change pas.
- **Tables d'identité** : trois vues lisent ``order_commands`` ou ``deals`` (0014). Celle des commandes ne lit que des
  identifiants et des dates, jamais la charge. Celle des exécutions passe par ``command_states`` (0018) et n'en rend
  que la commande, l'heure, l'état et la provenance. Celle des positions lit dans la charge les seuls champs nommés ; le
  ``position_ticket`` sert au regroupement et n'est pas rendu.
- **Blocages** : ``durable_blocks`` n'a pas d'écrivain dans le service simulé. Une vue vide ne prouve rien ; l'API la
  dit non déployée, jamais « aucun blocage ».
- **Garde finale** : aucun autre rôle n'a de droit sur ces vues ; ``tia_ui`` les lit si et seulement si la base est une
  simulation. Le moindre écart annule la migration.
- **Descente** : retire les vues ; aucune donnée n'est touchée.

Revision ID: 0019 (numéro accordé par la coordination le 2026-12-22)
Revises: 0018
"""

from __future__ import annotations

from alembic import op

from traderia.storage.db import roles as r

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

_NAMES = ", ".join(f"'{view}'" for view in r.UI_SIMULATION_VIEW_COLUMNS)
_SIMULATION = "(SELECT kind FROM tia.environment) = 'SIMULATION'"
_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
_RULE = r"^[a-z0-9][a-z0-9_.\-]{1,63}$"
_SYMBOL = r"^[A-Za-z0-9][A-Za-z0-9._#-]{0,31}$"
_INSTANT = r"^20[0-9]{2}-[0-9]{2}-[0-9]{2}T[0-9:.]{8,15}(Z|[+-][0-9]{2}:[0-9]{2})$"
_PAYLOAD = "CASE WHEN pg_input_is_valid(payload, 'jsonb') THEN payload::jsonb END AS p"


def _amount(name: str, column: str | None = None) -> str:
    return (
        f"CASE WHEN jsonb_typeof(p -> '{name}') = 'string' AND p ->> '{name}' ~ '{r.UI_AMOUNT_RE}' "
        f"THEN (p ->> '{name}')::numeric END AS {column or name}"
    )


def _one_of(name: str, values: tuple[str, ...]) -> str:
    listed = ", ".join(f"'{value}'" for value in values)
    return f"CASE WHEN p ->> '{name}' IN ({listed}) THEN p ->> '{name}' END AS {name}"


# Liste NULL : contrôles illisibles, l'écran écrit « non lues » ; jamais une liste vide par défaut.
_FAILED_RULES = f"""CASE WHEN jsonb_typeof(p -> 'checks') = 'array' THEN ARRAY(
        SELECT CASE WHEN c.value ->> 'rule_id' ~ '{_RULE}' THEN c.value ->> 'rule_id' ELSE 'illisible' END
        FROM jsonb_array_elements(p -> 'checks') WITH ORDINALITY AS c(value, position)
        WHERE c.value -> 'passed' IS DISTINCT FROM 'true'::jsonb
        ORDER BY c.position) END AS failed_rules"""  # noqa: S608 - constante du module

INTENTS = f"""CREATE VIEW tia.ui_sim_intents WITH (security_barrier = true) AS
    WITH document AS MATERIALIZED (
        SELECT intent_id, account_ref, created_at, symbol, data_origin, {_PAYLOAD}
        FROM tia.trade_intents WHERE data_origin = 'SIMULATED'
    )
    SELECT intent_id, account_ref, created_at,
           CASE WHEN symbol ~ '{_SYMBOL}' THEN symbol END AS symbol,
           {_one_of("side", ("BUY", "SELL"))},
           {_one_of("order_type", ("MARKET", "LIMIT", "STOP"))},
           CASE WHEN p -> 'source' ->> 'strategy_id' ~ '{_RULE}' THEN p -> 'source' ->> 'strategy_id' END
               AS strategy_id,
           data_origin
    FROM document"""  # noqa: S608 - constantes du module


def _decisions(view: str, table: str, fields: str) -> str:
    """Décisions d'une intention d'ouverture ; la provenance est celle de l'intention."""
    return f"""CREATE VIEW tia.{view} WITH (security_barrier = true) AS
    WITH document AS MATERIALIZED (
        SELECT d.intent_id, d.decided_at, d.status, i.data_origin,
               CASE WHEN pg_input_is_valid(d.payload, 'jsonb') THEN d.payload::jsonb END AS p
        FROM tia.{table} AS d JOIN tia.trade_intents AS i ON i.intent_id = d.intent_id
        WHERE i.data_origin = 'SIMULATED'
    )
    SELECT intent_id, decided_at, status, {fields}, data_origin
    FROM document"""  # noqa: S608 - constantes du module


RISK = _decisions(
    "ui_sim_risk_decisions",
    "risk_decisions",
    f"""{_amount("volume_lots")},
           {_FAILED_RULES},
           {_amount("risk_amount")},
           {_amount("margin_required")},
           {_amount("ledger_equity_before")}""",
)

COMPLIANCE = _decisions(
    "ui_sim_compliance_decisions",
    "compliance_decisions",
    f"""CASE WHEN p ->> 'not_before' ~ '{_INSTANT}' AND pg_input_is_valid(p ->> 'not_before', 'timestamptz')
               THEN (p ->> 'not_before')::timestamptz END AS not_before,
           {_FAILED_RULES}""",
)

# Ni charge, ni commentaire, ni clé : des identifiants et des dates.
COMMANDS = """CREATE VIEW tia.ui_sim_commands WITH (security_barrier = true) AS
    SELECT c.command_id, c.intent_id, c.created_at, c.expires_at, i.data_origin
    FROM tia.order_commands AS c JOIN tia.trade_intents AS i ON i.intent_id = c.intent_id
    WHERE i.data_origin = 'SIMULATED'"""

# Issue lue dans le journal des commandes, avec la règle de ``command_states`` (0018) : état absent si la tête et la
# dernière ligne ne concordent pas, lignes disparues comprises. Une telle commande reste montrée, état et heure
# inconnus, jamais « pas envoyée ». Seule une commande sans aucun passage (``PENDING`` sans ligne) est écartée. Jamais
# le motif. Le service n'écrit aucun rapport d'exécution : prix, volume, code du courtier, glissement et ticket ne sont
# pas lus ici.
EXECUTIONS = f"""CREATE VIEW tia.ui_sim_executions WITH (security_barrier = true) AS
    SELECT command_id, CASE WHEN status IS NOT NULL THEN noted_at END AS reported_at, status, data_origin
    FROM tia.{r.COMMAND_STATES_VIEW}
    WHERE kind = 'order' AND data_origin = 'SIMULATED'
        AND (status IS DISTINCT FROM 'PENDING' OR noted_at IS NOT NULL)"""  # noqa: S608 - constantes de roles

# Une ligne par position. Le sens est celui de l'entrée ; un montant ou une transaction illisible rend le total inconnu,
# jamais partiel : la position reste montrée, volume, état et résultat nuls. Une transaction illisible sans position
# donne une ligne sans identifiant, que l'API refuse : la section le dit. Seule une ligne lisible qui n'est pas une
# transaction de position est écartée. Résultat net, commission, swap et frais compris : position fermée seulement.
POSITIONS = f"""CREATE VIEW tia.ui_sim_positions WITH (security_barrier = true) AS
    WITH document AS MATERIALIZED (
        SELECT record_id, account_ref, position_ticket, executed_at, data_origin, {_PAYLOAD}
        FROM tia.deals WHERE data_origin = 'SIMULATED'
    ), leg AS MATERIALIZED (
        SELECT record_id, account_ref, position_ticket, executed_at, data_origin,
               CASE WHEN p ->> 'kind' = 'TRADE' AND p ->> 'entry' IN ('IN', 'OUT', 'INOUT', 'OUT_BY')
                    THEN p ->> 'entry' = 'IN' END AS opening,  -- NULL : transaction illisible
               CASE WHEN p ->> 'symbol' ~ '{_SYMBOL}' THEN p ->> 'symbol' END AS symbol,
               {_one_of("side", ("BUY", "SELL"))},
               {_amount("volume_lots")},
               {_amount("price")},
               {_amount("profit")},
               {_amount("commission")},
               {_amount("swap")},
               {_amount("fee")}
        FROM document
        WHERE p ->> 'kind' IS NULL OR (p ->> 'kind' = 'TRADE' AND position_ticket IS NOT NULL)
    ), position AS (
        SELECT account_ref, data_origin,
               CASE WHEN position_ticket IS NOT NULL THEN COALESCE(
                    (array_agg(record_id ORDER BY executed_at, record_id) FILTER (WHERE opening))[1],
                    (array_agg(record_id ORDER BY executed_at, record_id))[1]) END AS position_id,
               (array_agg(symbol ORDER BY opening DESC NULLS LAST, executed_at, record_id)
                    FILTER (WHERE symbol IS NOT NULL))[1] AS symbol,
               (array_agg(side ORDER BY executed_at, record_id) FILTER (WHERE opening))[1] AS side,
               min(executed_at) FILTER (WHERE opening) AS opened_at,
               max(executed_at) FILTER (WHERE NOT opening) AS last_exit_at,
               CASE WHEN bool_and(opening IS NOT NULL AND volume_lots IS NOT NULL)
                    THEN sum(volume_lots) FILTER (WHERE opening) END AS opened,
               CASE WHEN bool_and(opening IS NOT NULL AND volume_lots IS NOT NULL)
                    THEN COALESCE(sum(volume_lots) FILTER (WHERE NOT opening), 0) END AS closed,
               CASE WHEN bool_and(opening IS NOT NULL AND volume_lots IS NOT NULL AND price IS NOT NULL)
                    THEN sum(price * volume_lots) FILTER (WHERE opening)
                         / NULLIF(sum(volume_lots) FILTER (WHERE opening), 0) END AS entry_price,
               CASE WHEN bool_and(volume_lots IS NOT NULL AND price IS NOT NULL)
                    THEN sum(price * volume_lots) FILTER (WHERE NOT opening)
                         / NULLIF(sum(volume_lots) FILTER (WHERE NOT opening), 0) END AS exit_price,
               CASE WHEN bool_and(profit IS NOT NULL AND commission IS NOT NULL AND swap IS NOT NULL
                                  AND fee IS NOT NULL)
                    THEN sum(profit + commission + swap + fee) END AS net_profit
        FROM leg
        GROUP BY account_ref, position_ticket, data_origin
        HAVING bool_or(opening IS NOT FALSE)
    )
    SELECT position_id, account_ref, symbol, side, opened_at,
           CASE WHEN closed >= opened THEN last_exit_at END AS closed_at,
           opened AS volume_lots,
           trim_scale(round(entry_price, 10)) AS entry_price,
           CASE WHEN closed >= opened THEN trim_scale(round(exit_price, 10)) END AS exit_price,
           CASE WHEN closed >= opened THEN net_profit END AS net_profit,
           data_origin
    FROM position"""  # noqa: S608 - constantes du module

# La provenance d'un blocage est celle de la lecture qui l'a posé ; lecture purgée : inconnue, le blocage reste montré.
BLOCKS = """CREATE VIEW tia.ui_sim_blocks WITH (security_barrier = true) AS
    SELECT b.account_ref, b.kind, b.posed_at, b.first_seq, b.last_seq, d.data_origin
    FROM tia.durable_blocks AS b
    LEFT JOIN tia.durable_readings AS d ON d.account_ref = b.account_ref AND d.reading_seq = b.last_seq
    WHERE d.data_origin IS NULL OR d.data_origin = 'SIMULATED'"""

VIEWS = (INTENTS, RISK, COMPLIANCE, COMMANDS, EXECUTIONS, POSITIONS, BLOCKS)

GRANT = f"""DO $$ DECLARE view text; BEGIN
    IF {_SIMULATION} THEN
        FOREACH view IN ARRAY ARRAY[{_NAMES}] LOOP
            EXECUTE format('GRANT SELECT ON tia.%I TO {r.UI_ROLE}', view);
        END LOOP;
    END IF;
END $$"""

# Droits effectifs (``PUBLIC`` et appartenances comprises) de tout rôle autre que le propriétaire des objets.
GUARD = f"""DO $$ DECLARE deviations text; BEGIN
    WITH others AS (
        SELECT oid, rolname::text AS name FROM pg_roles
        WHERE NOT rolsuper AND rolname <> '{r.OWNER_ROLE}' AND rolname NOT LIKE 'pg\\_%'
    ), found AS (
        SELECT format('%s %s %s', o.name, p.priv, t.view) AS d
        FROM others AS o CROSS JOIN unnest(ARRAY[{_NAMES}]) AS t(view)
            CROSS JOIN unnest(ARRAY[{", ".join(f"'{p}'" for p in _PRIVILEGES)}]) AS p(priv)
        WHERE has_table_privilege(o.oid, 'tia.' || t.view, p.priv)
              <> (p.priv = 'SELECT' AND o.name = '{r.UI_ROLE}' AND {_SIMULATION})
    )
    SELECT string_agg(d, ', ' ORDER BY d) INTO deviations FROM found;
    IF deviations IS NOT NULL THEN
        RAISE EXCEPTION 'droits des vues de la simulation différents de la liste : %', deviations
            USING ERRCODE = 'insufficient_privilege';
    END IF;
END $$"""  # noqa: S608 - constantes du module roles


def upgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for statement in VIEWS:
        op.execute(statement)
    for view in r.UI_SIMULATION_VIEW_COLUMNS:
        op.execute(f"REVOKE ALL ON tia.{view} FROM PUBLIC")
    op.execute(GRANT)
    op.execute(GUARD)
    op.execute("RESET ROLE")


def downgrade() -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    for view in r.UI_SIMULATION_VIEW_COLUMNS:
        op.execute(f"DROP VIEW tia.{view}")
    op.execute("RESET ROLE")
