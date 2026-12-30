"""Vue du registre des documents signés : la clé ``qualified_ea_version`` des règles du gardien est admise (ADR 0051).

Numéro **provisoire** : la tête de ``main`` + 1 au moment de la PR. Testée sur les bases jetables de la CI ; jamais
appliquée à une base persistante sans l'accord du propriétaire.

``Mandate.guardian`` porte un champ de plus, ``qualified_ea_version``. La vue ``tia.document_registry_redacted`` (0012)
ne rend un corps que si toutes ses clés sont connues : sans cette migration, un mandat enregistré avec ce champ serait
retenu (NULL) et l'interface déclarerait la chaîne non démontrée. L'enregistrement n'est jamais bloqué.

- **Ce qui change** : la vue seule, par ``CREATE OR REPLACE VIEW``, avec la liste de clés d'après. Même propriétaire,
  mêmes colonnes, mêmes options (``security_barrier``) ; les droits de la vue sont conservés par ``CREATE OR REPLACE``.
  Aucun ``GRANT``, ``REVOKE``, rôle, table ni donnée.
- **Une base neuve** passe par la 0012, qui relit ``roles.UI_REGISTRY_KEYS`` à l'import et construit déjà la vue
  d'après ; cette migration la remplace alors par la même.
- **Descente** : la vue d'avant, avec la liste d'avant **figée dans ce fichier** (la 0012 relit ``roles`` : elle ne la
  donnerait plus). Aucun refus : la vue ne porte aucune donnée.
- Les listes sont figées ici : un champ de plus dans un contrat exige une nouvelle migration, jamais la relecture
  rétroactive de celle-ci.

Revision ID: 0023 (provisoire)
Revises: 0022
"""

from __future__ import annotations

from typing import Final

from alembic import op

from traderia.storage.db import roles as r

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None

NEW_KEY: Final = "qualified_ea_version"
OLD_KEYS: Final[tuple[str, ...]] = (
    "account_refs",
    "algorithm",
    "allowed_approaches",
    "allowed_asset_classes",
    "allowed_horizons",
    "allowed_strategies",
    "allowed_symbols",
    "base",
    "budget_id",
    "cap_multiple",
    "capital_floor",
    "capital_policy",
    "capital_reference",
    "close_unprotected_after_seconds",
    "content_sha256",
    "cycle",
    "daily_summary",
    "doc_id",
    "doc_type",
    "doc_version",
    "effective_at",
    "end_on_gain_pct",
    "end_on_loss_pct",
    "envelope",
    "envelope_sha256",
    "envelope_version",
    "guardian",
    "heartbeat_stale_seconds",
    "holding",
    "immediate",
    "issued_at",
    "key_id",
    "kind",
    "length_days",
    "limits",
    "loss_budget",
    "mandate_id",
    "margin_level_emergency_pct",
    "max_holding_days",
    "max_margin_fraction",
    "max_open_risk_multiple",
    "max_positions",
    "max_spread_multiple",
    "max_trades_per_day",
    "measured_from",
    "min_holding_seconds",
    "mode",
    "news_blackout_minutes",
    "on_heartbeat_stale",
    "on_target",
    "pause_after_consecutive_losses",
    "pause_hours",
    "pause_minutes",
    "payload",
    "per_cycle_usd",
    "qualification_certificate_ids",
    "received_at",
    "reduce_factor",
    "reporting",
    "reports",
    "resume_after_loss_limit",
    "risk_per_trade",
    "secure_fraction",
    "signature",
    "signed_at",
    "sizing",
    "starts_at",
    "supersedes_version",
    "targets",
    "thresholds_pct",
    "timezone",
    "total_usd",
    "valid_from",
    "valid_until",
    "version",
    "virtual_reset_in_demo",
    "weekend_positions_allowed",
)
NEW_KEYS: Final[tuple[str, ...]] = tuple(sorted((*OLD_KEYS, NEW_KEY)))

# Tout écart, une valeur absente comprise, donne NULL : ``CASE`` ne retient que « vrai ». ``strict $.**`` parcourt tous
# les niveaux, racine comprise. Le texte est celui de la 0012, au ``OR REPLACE`` près (un test les compare).
_VIEW: Final = """CREATE OR REPLACE VIEW tia.@VIEW@ WITH (security_barrier = true) AS
    SELECT CASE WHEN d.stream IN (@STREAMS@) THEN d.stream
                ELSE '@UNEXPECTED@-' || dense_rank() OVER (
                    PARTITION BY d.stream IN (@STREAMS@) ORDER BY d.stream) END AS stream,
           d.seq, d.prev_hash, d.hash,
           CASE WHEN d.stream IN (@STREAMS@)
                 AND jsonb_typeof(d.body) = 'object'
                 AND d.body ->> 'doc_type' IN (@DOC_TYPES@)
                 AND d.body #>> '{envelope,doc_type}' = d.body ->> 'doc_type'
                 AND NOT EXISTS (
                     SELECT 1 FROM jsonb_path_query(d.body, 'strict $.**') AS n(v)
                     WHERE CASE jsonb_typeof(n.v)
                         WHEN 'object' THEN EXISTS (
                             SELECT 1 FROM jsonb_object_keys(n.v) AS k(name)
                             WHERE k.name <> ALL (ARRAY[@KEYS@]))
                         WHEN 'string' THEN n.v #>> '{}' ~ '\\s' OR length(n.v #>> '{}') > @TEXT_MAX@
                         ELSE false END)
                THEN d.body::text END AS body_json,
           d.recorded_at
    FROM tia.document_registry AS d"""


def _texts(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def registry_view(keys: tuple[str, ...]) -> str:
    return (
        _VIEW.replace("@VIEW@", r.UI_REGISTRY_VIEW)
        .replace("@STREAMS@", _texts(r.UI_REGISTRY_STREAMS))
        .replace("@DOC_TYPES@", _texts(r.UI_REGISTRY_DOC_TYPES))
        .replace("@KEYS@", _texts(keys))
        .replace("@UNEXPECTED@", r.UI_REGISTRY_UNEXPECTED_STREAM)
        .replace("@TEXT_MAX@", str(r.UI_REGISTRY_TEXT_MAX))
    )


def _replace(keys: tuple[str, ...]) -> None:
    op.execute(f"SET LOCAL ROLE {r.OWNER_ROLE}")
    op.execute(registry_view(keys))
    op.execute("RESET ROLE")


def upgrade() -> None:
    _replace(NEW_KEYS)


def downgrade() -> None:
    _replace(OLD_KEYS)
