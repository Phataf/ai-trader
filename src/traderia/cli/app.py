"""CLI d'administration ``traderia`` (jalon 1.1, étape 8). Messages au propriétaire en français.

Garde-fous : aucun secret n'est affiché, passé en argument ni journalisé (saisie masquée ``getpass``) ; la clé privée
du propriétaire est chiffrée par phrase de passe et refusée dans un dépôt git ; la CLI ne signe ni document de
déverrouillage du réel ni mandat réel (règle absolue 7, ADR 0006 et 0026).
"""

from __future__ import annotations

import base64
import getpass
import hashlib
from pathlib import Path
from typing import Annotated, Final, Literal

import typer
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    PrivateFormat,
    PublicFormat,
    load_pem_private_key,
)
from sqlalchemy import Engine

from traderia.cli.models import models_app
from traderia.cli.sources import sources_app
from traderia.config import (
    ConfigError,
    DocumentRefusedError,
    check_applicable,
    load_envelope,
    load_evaluation_windows,
    load_public_keys,
    load_yaml_model,
    read_yaml,
    verify_document,
)
from traderia.config.loading import KEY_ID_PATTERN, SIGNER_ROLES
from traderia.config.strategy_sim import load_strategy_sim_config
from traderia.control.registry import RegistryRefusedError, global_budget_registry, mandate_registry
from traderia.core.contracts import (
    CalendarVerification,
    ContractModel,
    GlobalLossBudget,
    Mandate,
    RearmDocument,
    RecettePhasePlan,
    RecetteRank,
    TradingMode,
    campaign_end,
)
from traderia.core.ports import CheckedClock, ClockRegressionError, SecretValue, SystemClock, check_secret_name
from traderia.core.provenance import EnvironmentKind
from traderia.core.safety import RealTradingLockedError
from traderia.core.signing import SignatureError, seal
from traderia.storage.audit import verify_audit
from traderia.storage.chained_log import ChainIntegrityError, Checkpoint
from traderia.storage.db.simulation import SimulationDatabaseRefusedError, open_simulation_engine
from traderia.storage.db.streams import PgChainedStream
from traderia.vault import open_secret_store
from traderia.vault.acl import AclError, restrict_to_current_user
from traderia.vault.dpapi import DpapiUnavailableError

MIN_PASSPHRASE: Final = 12
SIGNABLE: Final[dict[str, type[ContractModel]]] = {
    "Mandate": Mandate,
    "GlobalLossBudget": GlobalLossBudget,
    "RearmDocument": RearmDocument,
    "CalendarVerification": CalendarVerification,  # ADR 0046 : vérification quotidienne du calendrier
    "RecettePhasePlan": RecettePhasePlan,  # ADR 0049 : plan de phase de recette
}  # jamais RealUnlockDocument : aucun outil de déverrouillage du réel

app = typer.Typer(no_args_is_help=True, add_completion=False, help="Administration de traderia (démo).")
keys_app = typer.Typer(no_args_is_help=True, help="Clés Ed25519 du propriétaire.")
doc_app = typer.Typer(no_args_is_help=True, help="Documents signés : signer, vérifier, enregistrer.")
vault_app = typer.Typer(no_args_is_help=True, help="Coffre-fort : saisie masquée et contrôle de présence.")
audit_app = typer.Typer(no_args_is_help=True, help="Journal d'audit chaîné.")
config_app = typer.Typer(no_args_is_help=True, help="Configurations sans secret.")
for name, sub in (("keys", keys_app), ("doc", doc_app), ("vault", vault_app), ("audit", audit_app)):
    app.add_typer(sub, name=name)
app.add_typer(config_app, name="config")
app.add_typer(models_app, name="models")
app.add_typer(sources_app, name="sources")


def ask_secret(prompt: str) -> str:
    """Saisie masquée (remplaçable dans les tests)."""
    return getpass.getpass(prompt)


def _clock() -> CheckedClock:
    return CheckedClock(SystemClock())


def _fail(message: str, code: int = 1) -> typer.Exit:
    typer.echo(f"Refus : {message}", err=True)
    return typer.Exit(code)


def _inside_git_repository(path: Path, stop: Path | None = None) -> bool:
    """Vrai si ``path`` est dans un arbre de travail git (``stop`` : dernier ancêtre examiné, pour les tests)."""
    resolved = path.resolve()
    limit = stop.resolve() if stop is not None else None
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            return True
        if parent == limit:
            return False
    return False


def _new_passphrase() -> bytes:
    first = ask_secret("Phrase de passe de la clé privée : ")
    if len(first) < MIN_PASSPHRASE:
        raise _fail(f"phrase de passe trop courte ({MIN_PASSPHRASE} caractères au moins)")
    if ask_secret("Confirmation : ") != first:
        raise _fail("les deux saisies diffèrent")
    return first.encode("utf-8")


# --- clés -----------------------------------------------------------------------------------------------------------


@keys_app.command("generate")
def keys_generate(
    key_id: Annotated[str, typer.Option(help="Identifiant daté, par exemple owner-2027.")],
    private_dir: Annotated[Path, typer.Option(help="Répertoire de la clé privée, hors de tout dépôt git.")],
    public_dir: Annotated[Path, typer.Option(help="Répertoire de la clé publique (config/keys).")],
) -> None:
    """Crée une paire Ed25519 : clé privée chiffrée par phrase de passe, clé publique en base64."""
    if not KEY_ID_PATTERN.fullmatch(key_id) or key_id.split("-", 1)[0] not in SIGNER_ROLES:
        raise _fail("identifiant de clé invalide (owner-AAAA ou gate-AAAA)")
    if _inside_git_repository(private_dir):
        raise _fail("une clé privée ne va jamais dans un dépôt git")
    private_path = private_dir / f"{key_id}.key.pem"
    public_path = public_dir / f"{key_id}.pub"
    if private_path.exists() or public_path.exists():
        raise _fail("une clé de cet identifiant existe déjà : aucune réécriture")
    passphrase = _new_passphrase()
    key = Ed25519PrivateKey.generate()
    if not private_dir.exists():
        private_dir.mkdir(parents=True)
        restrict_to_current_user(private_dir)
    private_path.write_bytes(key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, BestAvailableEncryption(passphrase)))
    public_dir.mkdir(parents=True, exist_ok=True)
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    public_path.write_text(base64.b64encode(raw).decode("ascii") + "\n", encoding="ascii")
    typer.echo(f"Clé publique écrite : {public_path}. Clé privée chiffrée : {private_path}.")
    typer.echo(f"Empreinte SHA-256 de la clé publique (à noter sur papier) : {public_fingerprint(raw)}")


def public_fingerprint(raw: bytes) -> str:
    """Empreinte SHA-256 de la clé publique brute, à noter sur papier (contrôle d'une restauration)."""
    return hashlib.sha256(raw).hexdigest()


@keys_app.command("check")
def keys_check(
    key: Annotated[Path, typer.Option(help="Clé privée chiffrée <key_id>.key.pem (par exemple restaurée).")],
    public: Annotated[Path, typer.Option(help="Clé publique publiée <key_id>.pub.")],
) -> None:
    """Vérifie qu'une clé privée correspond à la clé publique publiée ; affiche l'empreinte, jamais la clé."""
    try:
        private = load_pem_private_key(key.read_bytes(), ask_secret("Phrase de passe : ").encode("utf-8"))
        published = base64.b64decode(public.read_text(encoding="ascii").strip(), validate=True)
    except (ValueError, TypeError, OSError) as exc:
        raise _fail("clé illisible ou phrase de passe incorrecte") from exc
    if not isinstance(private, Ed25519PrivateKey):
        raise _fail("la clé n'est pas une clé Ed25519")
    derived = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    if derived != published:
        raise _fail("la clé privée ne correspond pas à la clé publique publiée")
    typer.echo(f"Correspondance vérifiée. Empreinte SHA-256 de la clé publique : {public_fingerprint(derived)}")


# --- documents ------------------------------------------------------------------------------------------------------


def _model(doc_type: str) -> type[ContractModel]:
    if doc_type not in SIGNABLE:
        raise _fail(f"type de document non pris en charge : {doc_type} (attendu : {', '.join(SIGNABLE)})")
    return SIGNABLE[doc_type]


SimulationOption = Annotated[
    bool,
    typer.Option("--simulation", help="Mandat ou plan de phase d'une session simulée (sim-s01 à sim-s99)."),
]


def _environment(simulation: bool, doc_type: str) -> EnvironmentKind:
    if simulation and doc_type not in ("Mandate", "RecettePhasePlan"):
        raise _fail("--simulation ne concerne que les mandats et les plans de phase")
    return EnvironmentKind.SIMULATION if simulation else EnvironmentKind.OPERATIONAL


def _simulation_engine() -> Engine:
    """DEV-SIM sous le rôle qui tient le registre des mandats ; toute autre base est refusée."""
    return open_simulation_engine(load_strategy_sim_config().database, "tia_control")


def _rank_line(rank: RecetteRank) -> str:
    tolerance = rank.distance_tolerance_points
    stop = f"de {rank.stop_distance_points - tolerance} à {rank.stop_distance_points} points"
    target = "aucun"
    if rank.target_distance_points is not None:
        target = f"de {rank.target_distance_points - tolerance} à {rank.target_distance_points} points"
    return (
        f"Rang {rank.rank} : {rank.side.value} {rank.symbol}, {rank.volume_lots} lot, stop {stop}, objectif {target}, "
        f"du {rank.window_start:%Y-%m-%d %H:%M} au {rank.window_end:%Y-%m-%d %H:%M} UTC, "
        f"risque estimé au stop {rank.estimated_stop_risk_usd} USD, résultat attendu {rank.expected_outcome}"
    )


def _phase_plan_summary(plan: RecettePhasePlan) -> list[str]:
    """Ce que le propriétaire signe, à comparer au protocole avant de saisir la phrase de passe (ADR 0049)."""
    lines = [
        f"Plan {plan.campaign_id}/{plan.phase_id}, version {plan.version}, compte {plan.account_ref}, "
        f"du {plan.valid_from:%Y-%m-%d %H:%M} au {plan.valid_until:%Y-%m-%d %H:%M} UTC.",
        f"Rattaché au mandat {plan.mandate_id}, version {plan.mandate_version}.",
        f"Horizon de la phase : {plan.horizon.value}.",
        f"Durées maximales : phase {plan.max_phase_trading_days} jours de trading, "
        f"campagne {plan.max_campaign_calendar_days} jours calendaires.",
    ]
    lines += [f"Plafond {cap.measure} ({cap.scope}) : {cap.limit}" for cap in plan.caps]
    lines.append(f"Réserve de fermeture : {plan.closing_reserve_requests} demandes.")
    lines.append("Distances en points depuis le prix de référence : ask à l'achat, bid à la vente.")
    lines += [_rank_line(rank) for rank in plan.ranks]
    lines.append(
        f"Somme des risques estimés au stop des rangs : {sum(r.estimated_stop_risk_usd for r in plan.ranks)} USD, "
        "coûts compris. Un stop n'est pas garanti : la perte réelle peut dépasser cette estimation."
    )
    lines.append(f"Budgets : phase {plan.phase_loss_budget_usd} USD, campagne {plan.campaign_loss_budget_usd} USD.")
    if plan.previous_phase_id is None and plan.version == 1:
        lines.append(f"Fin calculée de la campagne : {campaign_end(plan):%Y-%m-%d %H:%M} UTC.")
        lines.append("En signant la phase 1, vous signez aussi les plafonds et la durée de toute la campagne.")
    else:
        lines.append("La date de fin de la campagne est fixée par le premier plan de la campagne.")
    return lines


@doc_app.command("sign")
def doc_sign(
    doc_type: Annotated[
        str,
        typer.Option(
            "--type",
            help="Mandate, GlobalLossBudget, RearmDocument, CalendarVerification ou RecettePhasePlan.",
        ),
    ],
    source: Annotated[Path, typer.Option("--in", help="Document YAML sans signature.")],
    out: Annotated[Path, typer.Option(help="Enveloppe signée (JSON).")],
    key: Annotated[Path, typer.Option(help="Clé privée chiffrée <key_id>.key.pem.")],
    simulation: SimulationOption = False,
) -> None:
    """Signe un document sur le poste du propriétaire (jamais sur le VPS)."""
    model_type, environment = _model(doc_type), _environment(simulation, doc_type)
    try:
        document = load_yaml_model(source, model_type)
        if isinstance(document, Mandate) and document.mode is TradingMode.REAL:
            raise _fail("mandat réel : le mode réel est verrouillé (ADR 0006 et 0026)")
        check_applicable(document, _clock().now(), environment=environment)
    except (ConfigError, DocumentRefusedError, RealTradingLockedError) as exc:
        raise _fail(str(exc)) from exc
    if isinstance(document, RecettePhasePlan):
        for line in _phase_plan_summary(document):
            typer.echo(line)
    key_id = key.name.removesuffix(".key.pem")
    try:
        private = load_pem_private_key(key.read_bytes(), ask_secret("Phrase de passe : ").encode("utf-8"))
    except (ValueError, TypeError, OSError) as exc:
        raise _fail("clé privée illisible ou phrase de passe incorrecte") from exc
    if not isinstance(private, Ed25519PrivateKey):
        raise _fail("la clé n'est pas une clé Ed25519")
    if out.exists():
        raise _fail(f"{out} existe déjà : aucune réécriture")
    envelope = seal(document, private, key_id, _clock().now())
    out.write_text(envelope.model_dump_json(indent=2) + "\n", encoding="utf-8")
    typer.echo(f"Document signé : {out} (clé {key_id}).")


@doc_app.command("verify")
def doc_verify(
    doc_type: Annotated[str, typer.Option("--type")],
    source: Annotated[Path, typer.Option("--in", help="Enveloppe signée (JSON).")],
    keys: Annotated[Path, typer.Option(help="Répertoire des clés publiques.")] = Path("config/keys"),
    simulation: SimulationOption = False,
) -> None:
    """Vérifie signature, forme canonique, échéance et mode, à l'heure du poste."""
    model_type, environment = _model(doc_type), _environment(simulation, doc_type)
    try:
        verified = verify_document(
            load_envelope(source), model_type, load_public_keys(keys), now=_clock().now(), environment=environment
        )
    except (ConfigError, SignatureError, DocumentRefusedError, RealTradingLockedError, ClockRegressionError) as exc:
        raise _fail(str(exc)) from exc
    typer.echo(f"Valide : {doc_type} signé par {verified.key_id}, empreinte {verified.envelope_sha256[:16]}…")


@doc_app.command("register")
def doc_register(
    doc_type: Annotated[Literal["Mandate", "GlobalLossBudget"], typer.Option("--type")],
    source: Annotated[Path, typer.Option("--in")],
    registry: Annotated[Path, typer.Option(help="Fichier du registre (JSON Lines chaîné).")],
    keys: Annotated[Path, typer.Option()] = Path("config/keys"),
    windows: Annotated[Path, typer.Option()] = Path("config/control/evaluation_windows.yaml"),
) -> None:
    """Enregistre un mandat ou un budget global (anti-rejeu, délai de 24 heures pour une hausse)."""
    try:
        delay = load_evaluation_windows(windows).mandate_increase_delay_hours
        target = (mandate_registry if doc_type == "Mandate" else global_budget_registry)(registry, delay)
        entry = target.register(load_envelope(source), load_public_keys(keys), now=_clock().now())
    except (
        ConfigError,
        SignatureError,
        DocumentRefusedError,
        RegistryRefusedError,
        RealTradingLockedError,
        ClockRegressionError,
        ChainIntegrityError,
    ) as exc:
        raise _fail(str(exc)) from exc
    mode = "immédiate" if entry.immediate else "différée de 24 heures"
    typer.echo(
        f"Enregistré : {entry.doc_id} v{entry.version}, prise d'effet {mode} "
        f"le {entry.effective_at:%Y-%m-%d %H:%M} UTC."
    )


@doc_app.command("register-session")
def doc_register_session(
    source: Annotated[Path, typer.Option("--in", help="Mandat signé avec --simulation (JSON).")],
    keys: Annotated[Path, typer.Option()] = Path("config/keys"),
) -> None:
    """Enregistre le mandat d'une session simulée dans la base DEV-SIM, et dans elle seule."""
    try:
        stream = PgChainedStream(_simulation_engine(), "document_registry", "control.mandates")
        registry = mandate_registry(stream, environment=EnvironmentKind.SIMULATION)
        entry = registry.register(load_envelope(source), load_public_keys(keys), now=_clock().now())
    except (
        ConfigError,
        SignatureError,
        DocumentRefusedError,
        RegistryRefusedError,
        RealTradingLockedError,
        ClockRegressionError,
        ChainIntegrityError,
        SimulationDatabaseRefusedError,
    ) as exc:
        raise _fail(str(exc)) from exc
    typer.echo(
        f"Enregistré sur DEV-SIM : mandat de la session {entry.doc_id} v{entry.version}, valable du "
        f"{entry.document.valid_from:%Y-%m-%d %H:%M} au {entry.document.valid_until:%Y-%m-%d %H:%M} UTC."
    )


# --- coffre-fort ----------------------------------------------------------------------------------------------------

StoreOption = Annotated[Literal["auto", "keyring", "dpapi-file"], typer.Option("--store")]
DirOption = Annotated[Path, typer.Option("--dir", help="Répertoire du repli DPAPI.")]


@vault_app.command("set")
def vault_set(name: str, store: StoreOption = "auto", directory: DirOption = Path("vault")) -> None:
    """Saisie masquée d'un secret (deux fois). La valeur n'est jamais affichée."""
    try:
        check_secret_name(name)
    except ValueError as exc:
        raise _fail(str(exc)) from exc
    value = ask_secret(f"Valeur de « {name} » (masquée) : ")
    if not value:
        raise _fail("valeur vide")
    if ask_secret("Confirmation : ") != value:
        raise _fail("les deux saisies diffèrent")
    try:
        kind, target = open_secret_store(store, directory)
        target.set(name, SecretValue(value))
    except (DpapiUnavailableError, AclError) as exc:
        raise _fail(str(exc)) from exc
    typer.echo(f"Secret « {name} » enregistré ({kind}).")


@vault_app.command("check")
def vault_check(name: str, store: StoreOption = "auto", directory: DirOption = Path("vault")) -> None:
    """Indique seulement si le secret existe."""
    kind, target = open_secret_store(store, directory)
    if not target.exists(name):
        raise _fail(f"secret « {name} » absent ({kind})")
    typer.echo(f"Secret « {name} » présent ({kind}).")


# --- audit et configuration -----------------------------------------------------------------------------------------


@audit_app.command("verify")
def audit_verify(
    path: Path,
    checkpoint: Annotated[
        str | None, typer.Option(help="Point de contrôle noté lors d'une vérification précédente : <seq>:<empreinte>.")
    ] = None,
) -> None:
    """Vérifie la double chaîne du journal d'audit et, si fourni, un point de contrôle externe (sortie 1 si rupture).

    Recopiez le point de contrôle affiché hors du poste : il détecte une restauration ou une réécriture complète."""
    try:
        report = verify_audit(path, Checkpoint.parse(checkpoint) if checkpoint else None)
    except (ChainIntegrityError, ValueError) as exc:
        raise _fail(str(exc)) from exc
    typer.echo(f"Audit intègre : {report.events} événements.")
    if report.head is not None:
        typer.echo(f"Point de contrôle à conserver hors du poste : {report.head}")


@config_app.command("check")
def config_check(root: Annotated[Path, typer.Option()] = Path("config")) -> None:
    """Charge les configurations de démo et de contrôle ; refuse toute valeur sous un plancher."""
    problems: list[str] = []
    try:
        load_evaluation_windows(root / "control/evaluation_windows.yaml")
        read_yaml(root / "compliance.yaml")
        for path in sorted((root / "demo/mandates").glob("*.yaml")):
            mandate = load_yaml_model(path, Mandate)
            if mandate.mode is not TradingMode.DEMO:
                problems.append(f"{path.name} : mandat non démo dans config/demo")
    except ConfigError as exc:
        problems.append(str(exc))
    if (root / "real").exists() and any(p.name != "README.md" for p in (root / "real").iterdir()):
        problems.append("config/real contient une configuration : le réel est verrouillé")
    try:
        typer.echo(f"Clés publiques : {', '.join(sorted(load_public_keys(root / 'keys')))}")
    except ConfigError as exc:
        typer.echo(f"Avertissement : {exc} (aucun document signé ne peut être vérifié)")
    if problems:
        for problem in problems:
            typer.echo(f"Refus : {problem}", err=True)
        raise typer.Exit(1)
    typer.echo("Configuration valide.")


from traderia.cli.db import db_app  # noqa: E402 - sous-commande enregistrée après les autres

app.add_typer(db_app, name="db")

from traderia.cli.lab import lab_app  # noqa: E402 - registre du laboratoire (chantier 2, jalon 2.2)

app.add_typer(lab_app, name="lab")

from traderia.cli.api import api_app  # noqa: E402 - API de lecture de l'interface (chantier 4, jalon 4.2)

app.add_typer(api_app, name="api")

from traderia.cli.kill_switch import kill_switch_app  # noqa: E402 - arrêt d'urgence (jalon 1.8)

app.add_typer(kill_switch_app, name="kill-switch")

from traderia.cli.ops import ops_app  # noqa: E402 - exploitation et chien de garde (chantier 4, jalon 1.9)

app.add_typer(ops_app, name="ops")
