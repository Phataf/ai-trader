"""Rôles PostgreSQL et matrice des droits, en moindre privilège (ADR 0002, 0004, 0033 ; AC1-06).

Un rôle de connexion par compte de service, plus ``tia_owner`` (sans connexion) propriétaire des objets. Aucun rôle de
service n'a ``UPDATE``, ``DELETE`` ni ``TRUNCATE`` sur une table en ajout seul ; seules deux tables d'exploitation
acceptent une mise à jour, colonne par colonne et ligne par ligne (sécurité au niveau des lignes) : la file de
messages et l'état des services. Les déclencheurs ``tia.forbid_change`` refusent en plus toute modification d'une
table en ajout seul, même au propriétaire des objets.

Cette matrice est la référence : la migration l'applique, les tests d'intégration la vérifient par de vraies requêtes
refusées.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

OWNER_ROLE: Final = "tia_owner"

SERVICE_ROLES: Final[Mapping[str, str]] = {
    "tia_exec": "connecteur, collecte et passerelle d'exécution (svc-tia-exec)",
    "tia_control": "Risk Engine, Compliance Engine, commandes signées, registres, budgets (svc-tia-control)",
    "tia_strategy": "stratégies déterministes : intentions seulement (svc-tia-strategy)",
    "tia_agent": "AI Trader : intentions seulement (svc-tia-agent, lot 3)",
    "tia_lab": "AI Research Lab : schéma lab, lecture des données (svc-tia-lab, lot 2)",
    "tia_ops": "notifications, rapports, sauvegardes, CLI (svc-tia-ops)",
    "tia_ui": "interface de supervision : lecture seule (lot 4)",
}

# Tables en ajout seul : INSERT et SELECT pour les services, jamais UPDATE, DELETE ni TRUNCATE (déclencheurs).
APPEND_ONLY: Final[tuple[str, ...]] = (
    "intents",
    "trade_intents",
    "management_intents",
    "risk_decisions",
    "compliance_decisions",
    "commands",
    "order_commands",
    "management_commands",
    "execution_reports",
    "deals",
    "trades",
    "ledger_entries",
    "ledger_states",
    "cycles",
    "cycle_closures",
    "target_events",
    "shadow_results",
    "kill_switch_commands",
    "kill_switch_states",
    "certificates",
    "evaluation_windows",
    "document_registry",
    "loss_budget_journal",
    "audit_events",
    "checkpoint_log",
    "chain_migrations",
    "alerts",
    "account_snapshots",
    "symbol_specs",
    "server_clock",
    "calendar_events",
    "margin_cache",
    "experiment_campaigns",
    "experiment_participants",
    "experiment_results",
    "costs",
    "portfolio_reports",
)

# Tables d'exploitation modifiables (colonnes et lignes limitées) : jamais une source de vérité financière.
MUTABLE: Final[tuple[str, ...]] = ("queue_messages", "service_states")
REFERENCE: Final[tuple[str, ...]] = ("queue_acl",)  # écrite par la migration seulement

ALL_TABLES: Final[tuple[str, ...]] = APPEND_ONLY + MUTABLE + REFERENCE

# --- type d'environnement (migration 0003, ADR 0034 § 3) ------------------------------------------------------------
# Constantes propres à la 0003 : la 0001 lit les précédentes, qui restent donc figées. ``tia.environment`` est
# écrite par la migration seule et lue par tous les services (refus de démarrer d'un port incompatible).
ENVIRONMENT_TABLE: Final = "environment"
# Tables dont chaque ligne porte une provenance (colonne ``data_origin`` ou contenu du contrat) : une base OPERATIONAL
# n'y accepte que des lignes XM, une base SIMULATION que des lignes SIMULATED. Les coûts restent hors de la garde (un
# appel de modèle sur entrées simulées coûte de l'argent réel).
ENVIRONMENT_GUARDED: Final[tuple[str, ...]] = (
    "trade_intents",
    "execution_reports",
    "deals",
    "trades",
    "ledger_entries",
    "account_snapshots",
    "symbol_specs",
    "cycle_closures",
    "shadow_results",
    "experiment_campaigns",
    "experiment_results",
)

_ALL_SERVICES: Final = tuple(SERVICE_ROLES)
_WRITERS: Final = ("tia_exec", "tia_control", "tia_strategy", "tia_agent", "tia_lab", "tia_ops")

# table -> rôles autorisés à insérer
INSERT_GRANTS: Final[Mapping[str, tuple[str, ...]]] = {
    "intents": ("tia_strategy", "tia_agent"),
    "trade_intents": ("tia_strategy", "tia_agent"),
    "management_intents": ("tia_strategy", "tia_agent"),
    "risk_decisions": ("tia_control",),
    "compliance_decisions": ("tia_control",),
    "commands": ("tia_control",),
    "order_commands": ("tia_control",),
    "management_commands": ("tia_control",),
    "execution_reports": ("tia_exec",),
    "deals": ("tia_exec",),
    "trades": ("tia_exec",),
    "ledger_entries": ("tia_control", "tia_exec"),
    "ledger_states": ("tia_control",),
    "cycles": ("tia_control",),
    "cycle_closures": ("tia_control",),
    "target_events": ("tia_control",),
    "shadow_results": ("tia_control",),
    "kill_switch_commands": ("tia_control", "tia_exec", "tia_ops"),
    "kill_switch_states": ("tia_control",),
    "certificates": ("tia_control",),
    "evaluation_windows": ("tia_control",),
    "document_registry": ("tia_control",),
    "loss_budget_journal": ("tia_control",),
    "audit_events": _WRITERS,
    "checkpoint_log": ("tia_control", "tia_ops"),
    # chain_migrations : aucun service n'insère ; seul l'administrateur l'écrit, pendant l'import (ADR 0033).
    "alerts": _WRITERS,
    "account_snapshots": ("tia_exec",),
    "symbol_specs": ("tia_exec",),
    "server_clock": ("tia_exec",),
    "calendar_events": ("tia_exec",),
    "margin_cache": ("tia_exec",),
    "experiment_campaigns": ("tia_control",),
    "experiment_participants": ("tia_control",),
    "experiment_results": ("tia_control",),
    "costs": ("tia_ops", "tia_control"),
    "portfolio_reports": ("tia_ops",),
    "queue_messages": _WRITERS,  # limité par la sécurité au niveau des lignes (queue_acl)
    "service_states": _WRITERS,  # limité à la ligne du rôle
}

# Lecture : tous les services lisent tout le schéma tia, sauf le laboratoire, limité aux tables utiles à la
# recherche : ni intentions, ni décisions, ni commandes, ni registre comptable, ni registres de documents, ni
# budget global. Le journal d'audit (épuré de tout secret) reste lisible pour expliquer un incident.
LAB_READABLE: Final[tuple[str, ...]] = (
    "trades",
    "deals",
    "symbol_specs",
    "calendar_events",
    "server_clock",
    "experiment_campaigns",
    "experiment_participants",
    "experiment_results",
    "queue_acl",
    "queue_messages",
    "service_states",
    "alerts",
    "audit_events",
)


def select_roles(table: str) -> tuple[str, ...]:
    return tuple(r for r in _ALL_SERVICES if r != "tia_lab" or table in LAB_READABLE)


# Colonnes modifiables des tables d'exploitation.
UPDATE_COLUMNS: Final[Mapping[str, tuple[str, ...]]] = {
    "queue_messages": ("status", "claimed_by", "lease_until", "attempts", "available_at", "done_at", "last_error"),
    "service_states": ("status", "heartbeat_at", "detail", "version"),
}

# File -> (producteurs, consommateurs). Le consommateur réclame, acquitte ou rejette ; personne d'autre.
QUEUES: Final[Mapping[str, tuple[tuple[str, ...], tuple[str, ...]]]] = {
    "control.intents": (("tia_strategy", "tia_agent"), ("tia_control",)),
    "exec.commands": (("tia_control",), ("tia_exec",)),
    "control.reports": (("tia_exec",), ("tia_control",)),
    "ops.alerts": (_WRITERS, ("tia_ops",)),
    "lab.jobs": (("tia_lab", "tia_ops"), ("tia_lab",)),
}

# Tables provisoires du schéma lab créées par la migration 0001, qui lit cette constante : valeur figée. La migration
# 0002 les remplace par le registre ci-dessous (et les recrée à la descente).
LAB_TABLES: Final[tuple[str, ...]] = ("experiment_specs", "experiment_results", "strategy_specs", "knowledge_entries")

# --- registre du laboratoire (migration 0002, jalon 2.2) --------------------------------------------------------------
# Toutes en ajout seul (tia.forbid_change). Ordre de création (clés étrangères).
LAB_REGISTRY_TABLES: Final[tuple[str, ...]] = (
    "datasets",
    "dataset_quality",
    "dataset_lineage",
    "instrument_equivalences",
    "experiments",
    "experiment_datasets",
    "research_runs",
    "data_exposures",
    "results",
    "replay_checks",
    "strategies",
    "strategy_status_changes",
    "strategy_status_evidence",
    "knowledge_revisions",
    "knowledge_evidence",
    "regime_states",
)
# L'AI Trader ne lit que la mémoire et les régimes (lecture à date, R1 et R2 de COORDINATION.md §5 bis).
LAB_AGENT_READABLE: Final[tuple[str, ...]] = ("knowledge_revisions", "knowledge_evidence", "regime_states")
# Décisions signées du propriétaire : tia_ops les enregistre (lignes OWNER seulement, sécurité au niveau des lignes).
LAB_OPS_INSERT: Final[tuple[str, ...]] = ("strategy_status_changes", "strategy_status_evidence")


# --- visibilité après validation (migration 0006, jalon 2.3) ---------------------------------------------------------
# Une marque par révision de connaissance et par état de régime, posée au moment de la validation de la transaction
# qui l'écrit (docs/lab/registre-schema-0006.md). Lisibles comme la table marquée ; aucun droit d'insertion.
LAB_VISIBILITY_TABLES: Final[Mapping[str, str]] = {
    "knowledge_visibility": "knowledge_revisions",
    "regime_visibility": "regime_states",
}
# Barrière de validation : verrou consultatif à deux clés int4 (espace distinct des clés bigint des autres verrous du
# registre). Les écrivains le prennent en partage avant de poser la marque et le gardent jusqu'à la fin de leur
# transaction, rendue visible avant la libération ; une lecture le prend en exclusif dans une transaction courte avant
# de lire. Toute valeur différente casserait la preuve de visibilité : constante figée, lue par la migration 0006 et
# par la lecture PostgreSQL.
LAB_COMMIT_FENCE: Final[tuple[int, int]] = (20261207, 6)
# Attente maximale de la barrière, d'un côté comme de l'autre : au-delà, l'écrivain annule toute sa transaction (aucune
# ligne sans marque) et la lecture échoue fermée.
LAB_FENCE_LOCK_TIMEOUT: Final = "5s"
# Délais du rôle tia_lab dans la base (migration 0006) : une transaction du laboratoire reste courte.
LAB_ROLE_TIMEOUTS: Final[Mapping[str, str]] = {
    "idle_in_transaction_session_timeout": "30s",
    "statement_timeout": "60s",
    "lock_timeout": "10s",
}


def lab_select_roles(table: str) -> tuple[str, ...]:
    roles = ("tia_lab", "tia_ops", "tia_ui")
    return (*roles, "tia_agent") if table in LAB_AGENT_READABLE else roles


def lab_insert_roles(table: str) -> tuple[str, ...]:
    return ("tia_lab", "tia_ops") if table in LAB_OPS_INSERT else ("tia_lab",)


# --- budgets de requêtes du courtier et bail du connecteur (migration 0007, chantier 1) ------------------------------
# Constantes propres à la 0007 (les précédentes restent figées). Aucun service n'écrit directement les réservations ni
# les baux : tout passe par des fonctions ``SECURITY DEFINER`` ; aucun DELETE direct, la purge est une fonction.
BUDGET_TABLES: Final[tuple[str, ...]] = (
    "broker_budget_ceilings",
    "broker_budget_ceiling_history",
    "connector_leases",
    "broker_budget_reservations",
)
BUDGET_TABLE_GRANTS: Final[Mapping[str, Mapping[str, tuple[str, ...]]]] = {
    "broker_budget_ceilings": {"SELECT": ("tia_exec", "tia_ops")},  # écrite par ``set_broker_budget_ceiling``
    "broker_budget_ceiling_history": {"SELECT": ("tia_ops",)},  # idem, en ajout seul pour tous
    "connector_leases": {"SELECT": ("tia_exec", "tia_ops")},
    "broker_budget_reservations": {"SELECT": ("tia_exec", "tia_ops")},
}
# Espaces de noms des verrous consultatifs, pour qu'aucun chantier ne prenne le verrou d'un autre : ``broker:``
# (budgets du courtier, 0007 : ``hashtextextended('broker:' || clé, 0)``), ``model:`` (passerelle de modèles,
# chantier 3), clés à deux entiers 32 bits (barrières du laboratoire, chantier 2), ``lab.family:`` (familles
# d'expériences, 0010 : ``hashtextextended('lab.family:' || famille, 0)``).
ADVISORY_NAMESPACES: Final[Mapping[str, str]] = {
    "broker:": "budgets de requêtes du courtier (migration 0007, chantier 1)",
    "model:": "passerelle de modèles (migration 0008, chantier 3 : ``hashtextextended('model:' || clé, 0)``)",
    "int4-pair": (
        "barrières de validation, clés à deux entiers : laboratoire (0006, chantier 2) et sources (0011, chantier 3)"
    ),
    "lab.experiment:": "expériences du laboratoire, clé int4 hashtext (migration 0002, chantier 2)",
    "lab.knowledge:": "révisions des connaissances du laboratoire, clé int4 hashtext (migration 0002, chantier 2)",
    "lab.strategy:": "statuts des stratégies du laboratoire, clé int4 hashtext (migration 0002, chantier 2)",
    "lab.family:": "familles d'expériences du laboratoire, fermeture après confirmation (migration 0010, chantier 2)",
    "command:": "ordres d'entrée d'un compte, un départ à la fois (migration 0018, chantier 1)",
    "lab.lineage:": "famille unique des versions d'une stratégie, budget de variantes (jalon 2.5, chantier 2)",
}
BUDGET_FUNCTION_ROLES: Final[Mapping[str, tuple[str, ...]]] = {
    "acquire_connector_lease": ("tia_exec",),
    "heartbeat_connector_lease": ("tia_exec",),
    "release_connector_lease": ("tia_exec",),
    "reserve_broker_budget": ("tia_exec",),
    "purge_broker_budget_reservations": ("tia_ops",),
    "set_broker_budget_ceiling": ("tia_ops",),
}


# --- budgets d'IA (migration 0008, chantier 3 ; ADR 0037 ; DDL approuvée par la coordination le 2026-12-07)
# Rôle de la passerelle de modèles. Hors de ``SERVICE_ROLES`` : la 0001 et la 0003 lisent cette constante à
# l'exécution, et y ajouter un rôle donnerait à une base neuve des droits qu'une base migrée n'aurait pas. Le rôle est
# créé par sa propre migration ; ``ALL_SERVICE_ROLES`` sert au CLI, aux mots de passe et aux matrices des nouvelles
# migrations.
MODEL_SERVICE_ROLE: Final = "tia_models"
# Rôle du service de collecte des sources externes (migration 0011 provisoire, chantier 3 ; accordé en principe par le
# propriétaire le 2026-12-08) : le seul qui parle aux fournisseurs externes ; il n'écrit que la quarantaine.
SOURCES_SERVICE_ROLE: Final = "tia_sources"
ALL_SERVICE_ROLES: Final[Mapping[str, str]] = {
    **SERVICE_ROLES,
    MODEL_SERVICE_ROLE: "passerelle de modèles : budgets d'IA et journal des appels (svc-tia-models, lot 3)",
    SOURCES_SERVICE_ROLE: "collecte des sources externes : quarantaine seulement (svc-tia-sources, lot 3)",
}

# Tables qui portent une provenance mais restent hors de la garde d'environnement (0003), avec leur justification.
ENVIRONMENT_EXEMPT: Final[Mapping[str, str]] = {
    "costs": "un appel de modèle sur des entrées simulées coûte de l'argent réel",
    "model_calls": (
        "un appel de modèle coûte de l'argent réel quelle que soit la provenance des données ; les appels du "
        "laboratoire sur EXTERNAL_HISTORICAL s'exécutent dans la base OPERATIONAL"
    ),
    "source_items": (
        "contenu externe, jamais une observation XM (refusé par contrat et par contrainte) ; garde propre à la table "
        "(0011) : SIMULATED refusé dans une base OPERATIONAL"
    ),
    "durable_readings": (
        "journal durable des lectures (D6, migration à numéro provisoire) : la garde de la 0003 lit ``payload``, "
        "colonne que la table n'a pas ; garde propre à la table, déclencheur ``durable_readings_environment`` : une "
        "base OPERATIONAL n'accepte que XM_DEMO, une base SIMULATION que SIMULATED, XM_REAL refusé par contrainte"
    ),
    "command_transitions": (
        "journal des commandes (0018) : la garde de la 0003 lit ``payload``, colonne que la table n'a pas ; garde "
        "propre à la table, déclencheur ``command_transitions_environment`` : une base OPERATIONAL n'accepte que "
        "XM_DEMO, une base SIMULATION que SIMULATED, XM_REAL refusé par contrainte"
    ),
    "stop_move_releases": (
        "levées d'un déplacement de stop (ADR 0048, amendement 1) : la garde de la 0003 lit ``payload``, colonne que "
        "la table n'a pas ; garde propre à la table, déclencheur ``stop_move_releases_environment`` : une base "
        "OPERATIONAL n'accepte que XM_DEMO, une base SIMULATION que SIMULATED, XM_REAL refusé par contrainte"
    ),
    "position_tickets": (
        "tickets successifs d'une position (ADR 0048, amendement 2) : la garde de la 0003 lit ``payload``, colonne que "
        "la table n'a pas ; garde propre à la table, déclencheur ``position_tickets_environment`` : une base "
        "OPERATIONAL n'accepte que XM_DEMO, une base SIMULATION que SIMULATED ; absente, l'étiquette est écrite par la "
        "base ; XM_REAL refusé par contrainte"
    ),
}

MODEL_LEASE_STALE_SECONDS: Final = 30  # un bail sans battement depuis 30 s peut être repris
MODEL_ALERT_FRACTION: Final = "0.8"  # égale à core.contracts.models.BUDGET_ALERT_FRACTION (test)
MODEL_AMOUNT_MAX_USD: Final = 1_000_000  # borne de tout montant écrit
MODEL_MAX_KEYS: Final = 5  # clés d'une réservation : global, role, experiment ou lab, shadow
MODEL_MAX_CAP_KEYS: Final = 64  # clés d'un jeu de plafonds
MODEL_CALL_PAYLOAD_MAX: Final = 16_384  # caractères du ModelCallRecord sérialisé
MODEL_CAP_KEY_RE: Final = r"^(global|shadow|role:[A-Z_]{2,40}|experiment:[a-z0-9][a-z0-9-]{0,62})$"
MODEL_BUDGET_KEY_RE: Final = (
    r"^(global|shadow|role:[A-Z_]{2,40}|experiment:[a-z0-9][a-z0-9-]{0,62}"
    r"|lab:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
)
MODEL_GATEWAY_REF_RE: Final = r"^[a-z0-9][a-z0-9-]{0,62}$"

# Ordre de création (clés étrangères). Toutes en ajout seul, sauf le bail courant (modifié par les fonctions seules).
MODEL_APPEND_ONLY: Final[tuple[str, ...]] = (
    "model_budget_caps",
    "model_gateway_lease_events",
    "model_budget_reservations",
    "model_budget_settlements",
    "model_budget_late_settlements",
    "model_calls",
)
MODEL_TABLES: Final[tuple[str, ...]] = ("model_gateway_leases", *MODEL_APPEND_ONLY)
MODEL_READERS: Final[tuple[str, ...]] = (MODEL_SERVICE_ROLE, "tia_ops", "tia_ui")

# Fonctions SECURITY DEFINER (signature complète) -> rôles autorisés à les exécuter ; () = interne.
MODEL_FUNCTION_GRANTS: Final[Mapping[str, tuple[str, ...]]] = {
    "model_budget_committed_on(text, date)": (),
    "model_budget_cap(text)": (),
    "record_model_budget_caps(integer, text, text, text[], numeric[])": ("tia_ops",),
    "acquire_model_gateway_lease(text, uuid)": (MODEL_SERVICE_ROLE,),
    "heartbeat_model_gateway_lease(text, uuid, bigint)": (MODEL_SERVICE_ROLE,),
    "reserve_model_budget(text, uuid, bigint, uuid, uuid, uuid, text[], numeric, timestamptz)": (MODEL_SERVICE_ROLE,),
    "settle_model_budget(text, uuid, bigint, uuid, text, numeric)": (MODEL_SERVICE_ROLE,),
    "model_budget_committed(text)": (MODEL_SERVICE_ROLE, "tia_ops", "tia_ui"),
    "lab_model_budget(uuid)": (MODEL_SERVICE_ROLE, "tia_ops", "tia_lab"),
}
MODEL_FUNCTION_SEARCH_PATH: Final = "pg_catalog, tia, pg_temp"
MODEL_ROLE_TIMEOUTS: Final[Mapping[str, str]] = {
    "statement_timeout": "30s",
    "idle_in_transaction_session_timeout": "30s",
}
# --- agrégats des files pour l'interface (migration 0009 provisoire, chantier 4) ----------------------------------
# Constantes propres à la 0009 (les précédentes restent figées). Vue aux droits du propriétaire : ``tia_ui`` lit des
# nombres et des instants par file et par statut, jamais le contenu d'un message (décision de la coordination du
# 2026-12-08 : lecteur ``tia_ui`` seul, droits minimaux).
QUEUE_SUMMARY_VIEW: Final = "queue_summary"
QUEUE_SUMMARY_READERS: Final[tuple[str, ...]] = ("tia_ui",)
QUEUE_SUMMARY_COLUMNS: Final[tuple[str, ...]] = (
    "queue",
    "status",
    "messages",
    "oldest_created_at",
    "oldest_available_at",
    "earliest_lease_until",
    "max_attempts_seen",
)

# --- quarantaine persistante des sources (migration 0011 provisoire, chantier 3 ; ADR 0038 § 5) ----------------------
# Constantes propres à la 0011 (les précédentes restent figées). DDL acceptée par la coordination le
# 2026-12-12 pour des bases jetables seulement, ni fusion ni traderia_dev avant les résultats PostgreSQL :
# docs/reports/2026-12-08-chantier-3-proposition-0011.md.
SOURCE_TABLES: Final[tuple[str, ...]] = ("source_items", "source_item_visibility")  # ordre de création
# ``tia_ui`` n'est pas lecteur : SQL ne connaît pas le droit ``DISPLAY`` ; il viendra avec le jalon 4.x qui en a besoin.
SOURCES_READERS: Final[tuple[str, ...]] = ("tia_agent", "tia_lab", "tia_ops")
# Colonnes de contenu non fiable : l'écrivain n'a pas besoin de les relire (la déduplication lit l'empreinte). Ce droit
# absent ne masque PAS le détail d'erreur de PostgreSQL, qui cite les valeurs insérées : c'est le rôle du déclencheur
# tia.check_source_rules, qui refuse avant les contraintes sans citer de valeur.
SOURCE_CONTENT_COLUMNS: Final[tuple[str, ...]] = ("title", "body", "url")
SOURCES_WRITER_COLUMNS: Final[tuple[str, ...]] = (
    "item_id",
    "chain_id",
    "source_id",
    "kind",
    "data_origin",
    "acquisition",
    "availability_basis",
    "fetched_at",
    "published_at",
    "available_at",
    "revision",
    "supersedes",
    "vintage",
    "external_ref",
    "symbols",
    "language",
    "content_sha256",
    "rights",
    "recorded_at",
)
SOURCES_TABLE_GRANTS: Final[Mapping[str, Mapping[str, tuple[str, ...]]]] = {
    # SELECT de l'écrivain : par colonne, SOURCES_WRITER_COLUMNS seulement (accordé à part, jamais sur la table)
    "source_items": {"SELECT": SOURCES_READERS, "INSERT": (SOURCES_SERVICE_ROLE,)},
    "source_item_visibility": {"SELECT": SOURCES_READERS},  # écrite par tia.mark_source_visible seulement
    "environment": {"SELECT": (SOURCES_SERVICE_ROLE,)},  # comme tout service : refus de démarrer d'un port incompatible
}
SOURCES_FUNCTION_GRANTS: Final[Mapping[str, tuple[str, ...]]] = {
    "environment_kind()": (SOURCES_SERVICE_ROLE,),
}
# Fonctions de déclencheur de la 0011 : aucune n'est exécutable directement (REVOKE de PUBLIC).
SOURCES_TRIGGER_FUNCTIONS: Final[tuple[str, ...]] = (
    "check_source_succession()",
    "check_source_rules()",
    "guard_source_environment()",
    "guard_source_visibility_mark()",
    "mark_source_visible()",
)
SOURCES_COMMIT_FENCE: Final[tuple[int, int]] = (20261208, 11)
SOURCES_FENCE_LOCK_TIMEOUT: Final = "5s"
# search_path figé des fonctions de la 0011 : pg_temp en dernier, explicitement (comme la 0008).
SOURCES_FUNCTION_SEARCH_PATH: Final = "pg_catalog, tia, pg_temp"
# Ordre unique d'acquisition des barrières de validation, pour tout chemin qui en prend plusieurs : laboratoire, puis
# sources. Aucune fonction de la base ne prend les deux ; un lecteur qui lit les deux les prend dans cet ordre.
FENCE_ACQUISITION_ORDER: Final[tuple[tuple[int, int], ...]] = (LAB_COMMIT_FENCE, SOURCES_COMMIT_FENCE)
SOURCES_ROLE_TIMEOUTS: Final[Mapping[str, str]] = {
    "statement_timeout": "30s",
    "idle_in_transaction_session_timeout": "30s",
    "lock_timeout": "10s",
}
# Corrigés si un rôle de grappe déjà présent les porte. ``LOGIN`` n'y est pas : ``db migrate`` l'ouvre au service
# déployé, et une montée dans une autre base de la grappe ne doit pas le lui retirer.
SOURCES_ROLE_ATTRIBUTES: Final = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
SOURCE_ITEM_BODY_MAX_CHARS: Final = 100_000  # égal à core.contracts.sources.ItemText (test)
SOURCE_ITEM_BODY_MAX_BYTES: Final = 400_000  # 4 octets au plus par caractère UTF-8 : écrit pour borner le stockage

# --- droits de l'interface réduits aux dix objets lus (migration 0012, chantier 4) -------------------------------
# Décision du propriétaire du 2026-12-12 ; DDL acceptée par la coordination (docs/ui/proposition-droits-tia-ui.md).
# Constantes propres à cette migration. ``select_roles``, ``lab_select_roles``, ``MODEL_READERS`` et
# ``MODEL_FUNCTION_GRANTS`` citent encore ``tia_ui`` : les migrations précédentes les lisent, elles restent figées. À la
# tête, les droits de ``tia_ui`` sont **exactement** ceux-ci ; ``tests/integration/test_pg_ui_grants.py`` les compare au
# catalogue : toute migration qui lui accorde autre chose, même sans le vouloir, fait échouer ce test.
UI_ROLE: Final = "tia_ui"
# Le corps des journaux chaînés est nécessaire au recalcul indépendant des empreintes par l'API.
_UI_CHAIN_COLUMNS: Final[tuple[str, ...]] = ("stream", "seq", "prev_hash", "hash", "body_json", "recorded_at")
UI_COLUMN_GRANTS: Final[Mapping[str, tuple[str, ...]]] = {
    "environment": ("kind", "declared_at"),
    "service_states": ("service", "status", "heartbeat_at", "version"),  # jamais ``detail``, texte libre
    "audit_events": _UI_CHAIN_COLUMNS,
    "loss_budget_journal": _UI_CHAIN_COLUMNS,
    "checkpoint_log": _UI_CHAIN_COLUMNS,
    "kill_switch_states": ("state_seq", "level", "since", "recorded_at"),  # jamais le motif, texte libre
    "server_clock": ("account_ref", "measured_at_utc", "offset_seconds"),
}
UI_SNAPSHOT_VIEW: Final = "account_snapshot_latest"
UI_SNAPSHOT_COLUMNS: Final[tuple[str, ...]] = (
    "account_ref",
    "captured_at",
    "data_origin",
    "balance",
    "equity",
    "margin",
    "free_margin",
    "currency",
    "margin_mode",
    "terminal_connected",
    "trade_allowed",
    "open_positions",
    "server_time",
)
# Registre des documents signés : ``tia_ui`` n'en lit qu'une vue. Un corps n'y paraît que si son type et **toutes** ses
# clés, à toute profondeur, sont connus, et si aucun texte ne contient d'espace ; sinon il est retenu (NULL) et l'API
# déclare la chaîne non démontrée. Un champ ajouté à un contrat exige donc une migration de la vue : un test unitaire
# compare ces clés aux contrats. L'enregistrement des mandats n'est jamais bloqué. Limite : un numéro posé sans
# espace dans un champ admis (``doc_id``, ``budget_id``…) reste visible.
UI_REGISTRY_VIEW: Final = "document_registry_redacted"
UI_REGISTRY_STREAMS: Final[tuple[str, ...]] = ("control.mandates", "control.global-budgets")
UI_REGISTRY_UNEXPECTED_STREAM: Final = "flux-inattendu"  # suivi de « -<rang> », jamais du nom réel
UI_REGISTRY_DOC_TYPES: Final[tuple[str, ...]] = ("Mandate", "GlobalLossBudget")
UI_REGISTRY_TEXT_MAX: Final = 128
UI_REGISTRY_KEYS: Final[tuple[str, ...]] = (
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
    "qualified_ea_version",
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
UI_VIEW_COLUMNS: Final[Mapping[str, tuple[str, ...]]] = {
    QUEUE_SUMMARY_VIEW: QUEUE_SUMMARY_COLUMNS,
    UI_SNAPSHOT_VIEW: UI_SNAPSHOT_COLUMNS,
    UI_REGISTRY_VIEW: _UI_CHAIN_COLUMNS,
}
# Vues de lecture de la simulation (migration 0019) : accordées à ``tia_ui`` sur une base ``SIMULATION`` seulement.
# Elles ne sont pas dans ``UI_VIEW_COLUMNS`` : l'API du propriétaire ne les attend pas et sa liste exacte ne change pas.
# Seule l'API de simulation les exige. Aucune ne rend un identifiant du courtier, un numéro, un serveur ni un texte
# libre.
UI_SIMULATION_VIEW_COLUMNS: Final[Mapping[str, tuple[str, ...]]] = {
    "ui_sim_intents": (
        "intent_id",
        "account_ref",
        "created_at",
        "symbol",
        "side",
        "order_type",
        "strategy_id",
        "data_origin",
    ),
    "ui_sim_risk_decisions": (
        "intent_id",
        "decided_at",
        "status",
        "volume_lots",
        "failed_rules",
        "risk_amount",
        "margin_required",
        "ledger_equity_before",
        "data_origin",
    ),
    "ui_sim_compliance_decisions": (
        "intent_id",
        "decided_at",
        "status",
        "not_before",
        "failed_rules",
        "data_origin",
    ),
    "ui_sim_commands": ("command_id", "intent_id", "created_at", "expires_at", "data_origin"),
    "ui_sim_executions": ("command_id", "reported_at", "status", "data_origin"),
    "ui_sim_positions": (
        "position_id",
        "account_ref",
        "symbol",
        "side",
        "opened_at",
        "closed_at",
        "volume_lots",
        "entry_price",
        "exit_price",
        "net_profit",
        "data_origin",
    ),
    "ui_sim_blocks": ("account_ref", "kind", "posed_at", "first_seq", "last_seq", "data_origin"),
}
# Montant de la forme canonique (``core.signing``) : écriture positionnelle, jamais d'exposant ; 18 chiffres au plus de
# chaque côté. Au-delà, la vue rend NULL, affiché « Inconnue ».
UI_AMOUNT_RE: Final = r"^-?[0-9]{1,18}(\.[0-9]{1,18})?$"
UI_MARGIN_MODES: Final[tuple[str, ...]] = ("RETAIL_NETTING", "EXCHANGE", "RETAIL_HEDGING", "UNKNOWN")
# Défense en profondeur : une session peut les changer, les droits ci-dessus non.
UI_ROLE_SETTINGS: Final[Mapping[str, str]] = {
    "default_transaction_read_only": "on",
    "statement_timeout": "10s",
    "idle_in_transaction_session_timeout": "30s",
}
# Tables qui portent le numéro ou le serveur du compte (inventaire : ``tests/unit/test_account_identity_tables.py``).
# La descente de la 0012 les verrouille dans cet ordre, puis refuse dès que l'une contient une ligne ; elle ne rend
# jamais à ``tia_ui`` la lecture brute de ces tables. La migration du chantier 1 qui en retire les autres rôles
# prend les mêmes verrous dans le même ordre : un ordre commun évite un blocage mutuel.
UI_IDENTITY_TABLES: Final[tuple[str, ...]] = (
    "account_snapshots",
    "deals",
    "order_commands",
    "management_commands",
    "symbol_specs",
)

# --- journal durable des lectures (migration à numéro provisoire, rang 3, chantier 1 ; blocage durable v2.1, D6) ---
# Constantes propres à cette migration (les précédentes restent figées). Aucun service n'écrit directement : le
# connecteur publie par ``publish_durable_reading`` (numéro sous le verrou du compte, sans trou), le contrôle réclame le
# compte et écrit son traitement tout ou rien par ``commit_durable_reading``, les opérations font le ménage par
# ``purge_durable_readings``. Les blocages et les lectures gardées sont en ajout seul pour tous ; aucune fonction ne
# lève un blocage (D6 : levée d'``EVIDENCE_MISSING`` non accordée).
READINGS_TABLES: Final[tuple[str, ...]] = (
    "durable_reading_accounts",
    "durable_readings",
    "durable_reading_keep",
    "durable_blocks",
)
READINGS_READERS: Final[tuple[str, ...]] = ("tia_control", "tia_ops")
READINGS_TABLE_GRANTS: Final[Mapping[str, Mapping[str, tuple[str, ...]]]] = {
    table: {"SELECT": READINGS_READERS} for table in READINGS_TABLES
}
READINGS_FUNCTION_GRANTS: Final[Mapping[str, tuple[str, ...]]] = {
    "publish_durable_reading(text, text, text, timestamptz, timestamptz, integer, integer, integer, jsonb)": (
        "tia_exec",
    ),
    "claim_durable_controller(text, uuid)": ("tia_control",),
    "commit_durable_reading(text, uuid, bigint, jsonb, jsonb, bigint[])": ("tia_control",),
    "purge_durable_readings(text)": ("tia_ops",),
}
READINGS_FUNCTIONS: Final[tuple[str, ...]] = (
    "publish_durable_reading",
    "claim_durable_controller",
    "commit_durable_reading",
    "purge_durable_readings",
    "durable_readings_append_only",
    "durable_readings_environment",
)
READINGS_MAX_UNPROCESSED_HOURS: Final = 24  # égal à control.durable.readings.MAX_UNPROCESSED_AGE (test)
READINGS_IDENTITY_KEYS: Final[tuple[str, ...]] = ("login", "server", "expected_login", "expected_server")
# Confidentialité des cinq tables d'identité (V17-g, accordée le 2026-12-15 ; conception
# ``docs/ui/conception-confidentialite-comptes.md`` v2). Seuls ces deux rôles les lisent à la tête ; ``select_roles``
# reste figée, car les migrations précédentes la lisent. ``tia_ui`` ne lit que ``account_snapshot_latest`` (0012) ;
# ``tia_models``, ``tia_sources`` et ``PUBLIC`` n'ont jamais eu ce droit et ne l'ont toujours pas.
IDENTITY_READERS: Final[tuple[str, ...]] = ("tia_control", "tia_exec")
# Rôles dont la migration retire la lecture (table et colonnes) ; la descente la leur rend, là où ``select_roles`` la
# leur donnait. Tout autre accès (``PUBLIC``, appartenance, autre rôle) n'est jamais nettoyé en silence : la garde le
# signale et annule la migration.
IDENTITY_REVOKED_ROLES: Final[tuple[str, ...]] = ("tia_strategy", "tia_agent", "tia_ops", "tia_lab")

# --- registre des autorisations de dépense d'IA (migration provisoire, chantier 3 ; ADR 0041 révisée, étape N7-2) ----
# Constantes propres à cette migration (les précédentes restent figées). DDL annoncée à la coordination et acceptée le
# 2026-12-15 pour des bases jetables et la CI seulement ; le propriétaire la voit avant toute PR.
SPEND_TABLES: Final[tuple[str, ...]] = ("deployment_identity", "ai_spend_register")  # ordre de création
# Écriture par les fonctions seules, sous un rôle dédié (option B, avec l'interface de fonctions de l'option C ;
# décision V17-k du propriétaire, 2026-12-15). Ce n'est pas un service : il n'entre pas dans ``ALL_SERVICE_ROLES`` et
# la CLI ne lui donne aucun mot de passe. Créé sans connexion ; le propriétaire l'ouvre le temps d'une inscription,
# puis le referme.
# Il ne détient aucun droit hors du registre : ni plafonds de budget, ni coupe-circuit, ni décisions, ni coûts (test).
# ``tia_ops``, qui écrit les plafonds de budget, n'a plus aucun droit sur le registre.
SPEND_WRITER: Final = "tia_spend_admin"
SPEND_WRITER_ATTRIBUTES: Final = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
# Lecture : la passerelle vérifie avant chaque appel payant ; le rôle d'écriture publie le témoin hors de PostgreSQL.
SPEND_READERS: Final[tuple[str, ...]] = (MODEL_SERVICE_ROLE, SPEND_WRITER)
SPEND_FUNCTION_GRANTS: Final[Mapping[str, tuple[str, ...]]] = {
    "ai_spend_create_identity(uuid)": (SPEND_WRITER,),
    "ai_spend_inscribe(text, text, uuid, bytea, timestamptz, uuid, integer, timestamptz, timestamptz, uuid, text)": (
        SPEND_WRITER,
    ),
}
# Réservation sous le montant signé (décision V17-k) : la passerelle seule ; elle borne, dans la même transaction et
# sous les mêmes verrous que ``reserve_model_budget``, l'engagé du jour par le montant quotidien et par l'enveloppe.
SPEND_BOUND_FUNCTION_GRANTS: Final[Mapping[str, tuple[str, ...]]] = {
    "reserve_model_budget_signed(text, uuid, bigint, uuid, uuid, uuid, text[], numeric, timestamptz, numeric, "
    "numeric, text[])": (MODEL_SERVICE_ROLE,),
}
SPEND_ENVELOPE_MAX_ROLES: Final = 8  # rôles d'une enveloppe signée (au plus tous les rôles de ModelRole)
SPEND_FUNCTION_SEARCH_PATH: Final = "pg_catalog, tia, pg_temp"
SPEND_RAW_MAX_BYTES: Final = 16_384  # document signé, sans secret
SPEND_FIRST_VALIDITY_DAYS: Final = 7  # égal à models_gateway.spend_register.FIRST_VALIDITY (test)
SPEND_MAX_VALIDITY_DAYS: Final = 30  # égal à models_gateway.spend_authorization.MAX_VALIDITY (test)
SPEND_KEY_RE: Final = r"^(aispend|owner)-[a-z0-9-]{2,36}$"
# Journal des sorties (jalon 1.7.3, lot S4, migration 0017) : ``tia_control`` écrit par la fonction seule, sous le
# verrou de la tête ; le contrôle et le connecteur lisent ; personne ne modifie ni n'efface une ligne.
EXIT_JOURNAL_TABLES: Final[tuple[str, ...]] = ("exit_journal_head", "exit_journal")
EXIT_JOURNAL_READERS: Final[tuple[str, ...]] = ("tia_control", "tia_exec")
EXIT_JOURNAL_FUNCTION_SEARCH_PATH: Final = "pg_catalog, tia, pg_temp"
EXIT_JOURNAL_FUNCTION_GRANTS: Final[Mapping[str, tuple[str, ...]]] = {
    "exit_journal_append(uuid, text, text, jsonb)": ("tia_control",),
}
# Journal durable des commandes (jalon 1.7.3, migration 0018) : le connecteur écrit par la fonction seule, sous son
# bail ; personne ne modifie ni n'efface une ligne. La vue lit ``order_commands`` et ``management_commands`` : elle
# s'ouvre aux seuls lecteurs de l'identité des comptes (0014), donc pas à ``tia_ops``.
COMMAND_STATES_VIEW: Final = "command_states"
COMMAND_JOURNAL_READERS: Final[Mapping[str, tuple[str, ...]]] = {
    "command_transitions": ("tia_exec", "tia_control", "tia_ops"),
    "command_journal_heads": ("tia_exec", "tia_control", "tia_ops"),
    COMMAND_STATES_VIEW: ("tia_exec", "tia_control"),
}
COMMAND_JOURNAL_FUNCTION_SEARCH_PATH: Final = "pg_catalog, tia, pg_temp"
COMMAND_JOURNAL_FUNCTION_GRANTS: Final[Mapping[str, tuple[str, ...]]] = {
    "move_command(uuid, uuid, text, text, text, timestamptz, bigint, bigint[], uuid, bigint)": ("tia_exec",),
}
COMMAND_JOURNAL_INTERNAL_FUNCTIONS: Final[tuple[str, ...]] = (  # appelées par la fonction ou un déclencheur seulement
    "command_transition_repeats(tia.command_transitions, uuid, text, text, text, timestamptz)",
    "command_transitions_environment()",
    "command_journal_heads_follow()",
)
COMMAND_JOURNAL_FUNCTIONS: Final[tuple[str, ...]] = (
    "move_command",
    "command_transition_repeats",
    "command_transitions_environment",
    "command_journal_heads_follow",
)
COMMAND_JOURNAL_LEASE_STALE_SECONDS: Final = 30  # délai de reprise du bail de la 0007 (test)
# Couples admis, égaux à ``traderia.mt5.dispatch.TRANSITIONS`` (test) : ``storage`` n'importe pas ``mt5``.
COMMAND_TRANSITIONS: Final[tuple[tuple[str, str], ...]] = (
    ("PENDING", "SENDING"),
    ("PENDING", "REJECTED"),
    ("PENDING", "CANCELLED"),
    ("PENDING", "EXPIRED"),
    ("SENDING", "SENT"),
    ("SENDING", "FILLED"),
    ("SENDING", "PARTIALLY_FILLED"),
    ("SENDING", "REJECTED"),
    ("SENDING", "UNKNOWN"),
    ("UNKNOWN", "SENT"),
    ("UNKNOWN", "FILLED"),
    ("UNKNOWN", "PARTIALLY_FILLED"),
    ("UNKNOWN", "FAILED"),
)
# Refus de ``tia.move_command`` : un ``SQLSTATE`` par motif, classe ``TJ`` inconnue de PostgreSQL. Un refus est certain
# et définitif pour l'appel : rien n'est écrit, rien ne se retente.
COMMAND_JOURNAL_REFUSALS: Final[Mapping[str, str]] = {
    "UNKNOWN_COMMAND": "TJ001",
    "STATE_CHANGED": "TJ002",
    "TRANSITION_REUSED": "TJ003",
    "LEASE_NOT_HELD": "TJ004",
    "LEASE_STALE": "TJ005",
    "JOURNAL_UNCERTAIN": "TJ006",
    "EXPIRED": "TJ007",
    "NOT_YET_EXPIRED": "TJ008",
    "CLOCK_BEFORE_COMMAND": "TJ009",
    "OPENING_NOT_AUDITED": "TJ010",
    "INTENT_WITHOUT_OUTCOME": "TJ011",
}
# Preuve d'audit des intentions d'entrée : une issue par intention, écrite par le contrôle avec son événement
# d'audit, par la fonction seule. Personne ne modifie ni n'efface une ligne.
ENTRY_OUTCOMES_TABLE: Final = "entry_outcomes"
ENTRY_OUTCOME_READERS: Final[tuple[str, ...]] = ("tia_control",)
ENTRY_OUTCOME_FUNCTION: Final = "record_entry_outcome(uuid, text, uuid, text, bigint, text)"
ENTRY_OUTCOME_AUDIT_STREAM: Final = "services.audit"
ENTRY_OUTCOME_ACTIONS: Final[Mapping[str, str]] = {  # issue, et action de l'événement d'audit qui la prouve
    "ISSUED": "order_command.issued",
    "REFUSED": "order_command.refused",
    "NOT_JUDGED": "entry_intent.not_judged",
    "LOST": "entry_intent.lost",
}
# Refus de ``tia.record_entry_outcome`` : classe ``TO``, inconnue de PostgreSQL. Rien n'est écrit.
ENTRY_OUTCOME_REFUSALS: Final[Mapping[str, str]] = {
    "UNKNOWN_INTENT": "TO001",
    "OUTCOME_FIXED": "TO002",
    "COMMAND_EXISTS": "TO003",
    "COMMAND_MISMATCH": "TO004",
    "EVIDENCE_REFUSED": "TO005",
    "NOT_YET_EXPIRED": "TO006",
    "DECISIONS_MISSING": "TO007",
}
# Tickets successifs d'une position (ADR 0048, amendement 2, partie A) : écrits par l'émetteur des sorties seul, en
# ajout seul. Le connecteur les lit pour les déplacements de stop.
POSITION_TICKETS_TABLE: Final = "position_tickets"
POSITION_TICKETS_WRITER: Final = "tia_control"
POSITION_TICKETS_READERS: Final[tuple[str, ...]] = ("tia_control", "tia_exec")
POSITION_TICKETS_WRITTEN: Final[tuple[str, ...]] = ("account_ref", "position_ticket", "position_identifier")
# Levée d'un déplacement de stop sans issue (ADR 0048, amendement 1) : écrite par le connecteur, par la fonction
# seule, sous son bail. Personne ne modifie ni n'efface une ligne.
STOP_MOVE_RELEASES_TABLE: Final = "stop_move_releases"
STOP_MOVE_RELEASE_READERS: Final[tuple[str, ...]] = ("tia_exec", "tia_control")
STOP_MOVE_RELEASE_FUNCTION: Final = (
    "release_stop_move(uuid, bigint, uuid, timestamptz, timestamptz, uuid, timestamptz, timestamptz, bigint, uuid, "
    "bigint)"
)
RELEASE_MIN_GAP_SECONDS: Final = 10  # égal à ``control.absence.GONE_MIN_SECONDS`` (test) : ``storage`` ne l'importe pas
RELEASE_CLOCK_TOLERANCE_SECONDS: Final = 5  # avance admise de l'horloge du connecteur sur celle de la base
# Refus de ``tia.release_stop_move`` : classe ``TS``, inconnue de PostgreSQL. Rien n'est écrit.
STOP_MOVE_RELEASE_REFUSALS: Final[Mapping[str, str]] = {
    "UNKNOWN_COMMAND": "TS001",
    "NOT_A_STOP_MOVE": "TS002",
    "OTHER_POSITION": "TS003",
    "LEASE_NOT_HELD": "TS004",
    "LEASE_STALE": "TS005",
    "RELEASE_FIXED": "TS006",
    "NOT_UNKNOWN": "TS007",
    "READINGS_REFUSED": "TS008",
    "READING_IN_THE_FUTURE": "TS009",
}
