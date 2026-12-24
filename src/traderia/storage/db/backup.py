"""Sauvegarde, restauration et vérification d'intégrité de la base PostgreSQL (jalon 1.2 ; ADR 0033).

- Sauvegarde : ``pg_dump`` au format personnalisé, empreinte SHA-256 et manifeste (révision du schéma, têtes de toutes
  les chaînes) écrits à côté ; aucune sauvegarde existante n'est jamais supprimée ni écrasée (conservation de
  l'historique : le propriétaire décide de la rétention).
- Restauration : l'empreinte est vérifiée **avant** tout ; la restauration se fait dans une base **neuve** (jamais
  par-dessus la base en service), en une seule transaction : un arrêt en cours de route ne laisse aucune donnée
  partielle. La bascule vers la base restaurée est un geste du propriétaire, après vérification.
- Réglages attachés à la base (délais d'un rôle, lecture seule par défaut) : lus dans la copie et posés sous le nouveau
  nom, avant les données. ``pg_restore`` ne les pose qu'en recréant l'ancien nom.
- Vérification : empreinte de chaque contrat, chaînes (registres, budget global, audit, points de contrôle), registre
  comptable de chaque (compte, mandat), puis comparaison aux points de contrôle **signés et extérieurs** : c'est ce
  dernier contrôle, et lui seul, qui détecte la restauration d'une sauvegarde antérieure — par exemple une remise à
  zéro du budget de perte consommé.

Les outils ``pg_dump`` et ``pg_restore`` sont ceux du conteneur (poste du propriétaire) ou ceux du système (CI) ; le
mot de passe ne passe jamais par la ligne de commande.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from itertools import takewhile
from pathlib import Path
from typing import IO, Any, Final, Protocol

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from traderia.storage.chained_log import ChainIntegrityError, Checkpoint, Record
from traderia.storage.checkpoints import (
    CheckpointError,
    CheckpointSink,
    FreshnessPolicy,
    assess_freshness,
    sign_checkpoint,
    verify_against_sinks,
    verify_checkpoint_signature,
)
from traderia.storage.db import migrate
from traderia.storage.db.records import ContractStore, RecordIntegrityError
from traderia.storage.db.streams import CHAIN_TABLES, PgChainedStream, migration_proofs

_CHUNK: Final = 1 << 20
_NAME_PATTERN_HINT: Final = "lettres minuscules, chiffres et _"
_DESCRIBE: Final = ("--create", "--schema-only", "--file=-")
"""La structure en texte, sans aucune base ; ``--create`` y met les réglages attachés à la base."""
_PROPERTIES: Final = re.compile(r"-- Name: .*; Type: DATABASE PROPERTIES; Schema: .*")
_PROPERTIES_END: Final = re.compile(r"--.*|\\unrestrict \w+|\\connect .+")
"""``pg_restore`` se reconnecte juste après les réglages ; sinon, l'objet suivant commence par ``--``."""
_SQL_NAME: Final = r'(?:[a-z_][a-z0-9_.$]*|"(?:[^"]|"")+")'
_SQL_TEXT: Final = r"'(?:[^']|'')*'"
_SETTING: Final = re.compile(
    rf"ALTER (ROLE {_SQL_NAME} IN )?DATABASE {_SQL_NAME} SET ({_SQL_NAME} TO {_SQL_TEXT}(?:, {_SQL_TEXT})*);"
)


class BackupError(RuntimeError):
    pass


class PgTools(Protocol):
    def dump(self, database: str, target: Path) -> None: ...

    def restore(self, database: str, source: Path) -> None: ...

    def describe(self, source: Path) -> str: ...


def _run(command: Sequence[str], *, env: Mapping[str, str] | None = None, **kw: Any) -> None:
    result = subprocess.run(list(command), capture_output=False, check=False, env=env, **kw)  # noqa: S603 - outils fixes
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace")[-400:] if isinstance(result.stderr, bytes) else ""
        raise BackupError(f"{Path(command[0]).name} {command[1] if len(command) > 1 else ''} a échoué : {detail}")


def _text(out: IO[bytes]) -> str:
    out.seek(0)
    return out.read().decode("utf-8").replace("\r\n", "\n")


@dataclass(frozen=True)
class DockerTools:
    """Outils du conteneur, par la prise locale du conteneur : aucun mot de passe à transmettre."""

    container: str
    user: str
    docker: str = field(default_factory=lambda: shutil.which("docker") or "docker")

    def dump(self, database: str, target: Path) -> None:
        with target.open("wb") as out:
            _run(
                [self.docker, "exec", self.container, "pg_dump", "-U", self.user, "-d", database, "-Fc", "-w"],
                stdout=out,
                stderr=subprocess.PIPE,
            )

    def restore(self, database: str, source: Path) -> None:
        with source.open("rb") as stream:
            _run(
                [
                    *(self.docker, "exec", "-i", self.container, "pg_restore", "-U", self.user, "-d", database),
                    *("--exit-on-error", "--single-transaction", "-w"),
                ],
                stdin=stream,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
            )

    def describe(self, source: Path) -> str:
        with source.open("rb") as stream, tempfile.TemporaryFile() as out:
            _run(
                [self.docker, "exec", "-i", self.container, "pg_restore", *_DESCRIBE],
                stdin=stream,
                stdout=out,
                stderr=subprocess.PIPE,
            )
            return _text(out)


@dataclass(frozen=True)
class LocalTools:
    """Outils du système (CI) ; le mot de passe éventuel passe par l'environnement du seul processus enfant."""

    host: str
    port: int
    user: str
    password: str | None = field(default=None, repr=False)
    bindir: Path | None = None

    def _tool(self, name: str) -> str:
        found = shutil.which(name, path=str(self.bindir) if self.bindir else None)
        if found is None:
            raise BackupError(f"outil introuvable : {name}")
        return found

    def _env(self) -> dict[str, str]:
        env = dict(os.environ)
        if self.password is not None:
            env["PGPASSWORD"] = self.password
        return env

    def _conn(self, database: str) -> list[str]:
        return ["-h", self.host, "-p", str(self.port), "-U", self.user, "-d", database, "-w"]

    def dump(self, database: str, target: Path) -> None:
        _run(
            [self._tool("pg_dump"), *self._conn(database), "-Fc", "-f", str(target)],
            env=self._env(),
            stderr=subprocess.PIPE,
        )

    def restore(self, database: str, source: Path) -> None:
        _run(
            [self._tool("pg_restore"), *self._conn(database), "--exit-on-error", "--single-transaction", str(source)],
            env=self._env(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

    def describe(self, source: Path) -> str:
        with tempfile.TemporaryFile() as out:
            _run([self._tool("pg_restore"), *_DESCRIBE, str(source)], stdout=out, stderr=subprocess.PIPE)
            return _text(out)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def chain_heads(engine: Engine) -> dict[str, dict[str, Any]]:
    """Tête de chaque flux chaîné et de chaque registre comptable : ``{identifiant: {seq, hash}}``."""
    heads: dict[str, dict[str, Any]] = {}
    with engine.connect() as connection:
        for table in sorted(CHAIN_TABLES):
            rows = connection.execute(
                text(f"SELECT DISTINCT ON (stream) stream, seq, hash FROM tia.{table} ORDER BY stream, seq DESC")  # noqa: S608 - liste fermée
            ).all()
            for row in rows:
                heads[f"pg:{table}:{row.stream}"] = {"seq": int(row.seq), "hash": str(row.hash)}
        rows = connection.execute(
            text(
                "SELECT DISTINCT ON (account_ref, mandate_id) account_ref, mandate_id, seq, hash "
                "FROM tia.ledger_entries ORDER BY account_ref, mandate_id, seq DESC"
            )
        ).all()
        for row in rows:
            heads[f"ledger:{row.account_ref}:{row.mandate_id}"] = {"seq": int(row.seq), "hash": str(row.hash)}
    return heads


@dataclass(frozen=True)
class Backup:
    dump: Path
    manifest: Path
    sha256: str
    heads: Mapping[str, Mapping[str, Any]]


def backup(engine: Engine, tools: PgTools, database: str, directory: Path, *, taken_at: datetime) -> Backup:
    """Sauvegarde complète. Les têtes du manifeste sont relevées **avant** la copie ; une écriture concurrente peut
    donc rendre la copie plus récente que le manifeste, jamais plus ancienne."""
    directory.mkdir(parents=True, exist_ok=True)
    stamp = taken_at.strftime("%Y%m%dT%H%M%SZ")
    dump = directory / f"{database}-{stamp}.dump"
    manifest = directory / f"{database}-{stamp}.manifest.json"
    if dump.exists() or manifest.exists():
        raise BackupError(f"sauvegarde déjà présente, jamais écrasée : {dump.name}")
    heads = chain_heads(engine)
    revision = migrate.current_revision(engine)
    partial = dump.with_name(dump.name + ".partial")
    try:
        tools.dump(database, partial)
        os.replace(partial, dump)
    finally:
        if partial.exists():
            partial.unlink()  # copie interrompue : jamais présentée comme une sauvegarde
    digest = sha256_file(dump)
    body = {
        "format": "traderia.pg-backup.v1",
        "database": database,
        "taken_at": taken_at.isoformat(),
        "schema_revision": revision,
        "dump": dump.name,
        "sha256": digest,
        "size_bytes": dump.stat().st_size,
        "heads": heads,
    }
    manifest.write_text(json.dumps(body, indent=2, sort_keys=True), encoding="utf-8")
    return Backup(dump, manifest, digest, heads)


def read_manifest(manifest: Path) -> dict[str, Any]:
    body = json.loads(manifest.read_text(encoding="utf-8"))
    if body.get("format") != "traderia.pg-backup.v1":
        raise BackupError("manifeste de sauvegarde inconnu")
    return dict(body)


def _settings(script: str, into: str) -> tuple[str, ...]:
    """Réglages de la copie, réécrits pour ``into``. Une ligne inconnue arrête tout : protection perdue sinon."""
    lines = iter(script.split("\n"))
    if not any(_PROPERTIES.fullmatch(line) for line in lines):
        return ()
    next(lines, None)  # fin de l'en-tête
    statements = []
    for line in takewhile(lambda line: not _PROPERTIES_END.fullmatch(line), lines):
        if not line:
            continue
        found = _SETTING.fullmatch(line)
        if found is None:
            raise BackupError(
                f"réglage de la base non compris, rien n'est restauré : {line.partition(' TO ')[0][:120]}"
            )
        statements.append(f'ALTER {found[1] or ""}DATABASE "{into}" SET {found[2]}')
    return tuple(statements)


def restore(tools: PgTools, manifest: Path, *, admin: Engine, into: str) -> None:
    """Restaure dans une base **neuve** ``into`` après vérification de l'empreinte. Refuse une base existante.

    Les réglages attachés à la base d'origine sont posés avant les données : si l'un est refusé, la base reste vide.
    """
    if not into.replace("_", "").isalnum() or not into.islower():
        raise BackupError(f"nom de base refusé ({_NAME_PATTERN_HINT}) : {into!r}")
    body = read_manifest(manifest)
    dump = manifest.with_name(str(body["dump"]))
    if sha256_file(dump) != body["sha256"]:
        raise BackupError("empreinte de la sauvegarde invalide : fichier altéré ou incomplet, rien n'est restauré")
    settings = _settings(tools.describe(dump), into)
    with admin.connect() as connection:
        exists = connection.execute(text("SELECT 1 FROM pg_database WHERE datname = :d"), {"d": into}).first()
        if exists is not None:
            raise BackupError(f"la base {into} existe déjà : restauration toujours dans une base neuve")
        connection.execute(text(f'CREATE DATABASE "{into}"'))
        for statement in settings:
            try:
                connection.exec_driver_sql(statement, execution_options={"no_parameters": True})
            except DBAPIError as exc:
                refused = statement.partition(" TO ")[0]
                raise BackupError(f"réglage refusé par le serveur, la base {into} reste vide : {refused}") from exc
    tools.restore(into, dump)


@dataclass(frozen=True)
class IntegrityReport:
    contracts_checked: int
    streams_checked: int
    ledgers_checked: int
    checkpoints_verified: int
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.problems

    @property
    def allows_new_risk(self) -> bool:
        """Toute anomalie (budgets, mandats, registres, fraîcheur) bloque les nouvelles prises de risque ; seules les
        réductions de risque et les fermetures restent permises (règle du Risk Engine, jalon 1.6)."""
        return self.ok


def _check_payloads(engine: Engine, problems: list[str]) -> int:
    checked = 0
    with engine.connect() as connection:
        tables = connection.execute(
            text(
                "SELECT table_name FROM information_schema.columns WHERE table_schema = 'tia' "
                "AND column_name = 'payload_sha256' ORDER BY table_name"
            )
        ).scalars()
        for table in list(tables):
            row = connection.execute(
                text(
                    "SELECT count(*) AS n, count(*) FILTER (WHERE encode(sha256(convert_to(payload, 'UTF8')), 'hex') "  # noqa: S608 - catalogue
                    f"<> payload_sha256) AS bad FROM tia.{table}"
                )
            ).one()
            checked += int(row.n)
            if int(row.bad):
                problems.append(f"{table} : {row.bad} contrat(s) différent(s) de leur empreinte")
    return checked


def _against_sinks(
    records: Sequence[Record],
    name: str,
    sinks: Sequence[CheckpointSink],
    public_keys: Mapping[str, Ed25519PublicKey],
    problems: list[str],
) -> int:
    if not sinks:
        return 0
    try:
        return len(verify_against_sinks(records, stream=name, sinks=sinks, public_keys=public_keys))
    except CheckpointError as exc:
        problems.append(f"{name} : point de contrôle extérieur : {exc}")
        return 0


def _check_heads(engine: Engine, expected: Mapping[str, Mapping[str, Any]], problems: list[str]) -> None:
    actual = chain_heads(engine)
    for name, head in expected.items():
        found = actual.get(name)
        if found is None or int(found["seq"]) < int(head["seq"]):
            problems.append(f"{name} : plus court que le manifeste")
        elif int(found["seq"]) == int(head["seq"]) and found["hash"] != head["hash"]:
            problems.append(f"{name} : tête différente du manifeste")


def _check_migrations(
    engine: Engine,
    sinks: Sequence[CheckpointSink],
    keys: Mapping[str, Ed25519PublicKey],
    problems: list[str],
) -> int:
    """Preuves de migration (ADR 0033) : chaque preuve PostgreSQL est contenue dans son flux et égale à son point de
    contrôle signé ; un point de contrôle de migration sans preuve en base signale une base d'avant la migration."""
    with engine.connect() as connection:
        proofs = {p.checkpoint_stream: p for p in migration_proofs(connection)}
    verified = 0
    for proof in proofs.values():
        stream = PgChainedStream(engine, proof.target_table, proof.stream)
        if proof.head is not None:
            try:
                stream.read(proof.head)
            except ChainIntegrityError:
                problems.append(f"{proof.checkpoint_stream} : le flux ne contient plus les enregistrements migrés")
    for sink in sinks:
        for name in sink.streams():
            if not name.startswith("migration:"):
                continue
            signed = sink.latest(name)
            if signed is None:
                continue
            try:
                verify_checkpoint_signature(signed, keys)
            except CheckpointError as exc:
                problems.append(f"{name} : {exc}")
                continue
            found = proofs.get(name)
            if found is None:
                problems.append(f"{name} : migration attestée par {sink.name} mais absente de PostgreSQL")
            elif signed.checkpoint != found.tombstone:
                problems.append(f"{name} : preuve de migration différente de celle attestée par {sink.name}")
            else:
                verified += 1
    return verified


def verify_database(
    engine: Engine,
    *,
    sinks: Sequence[CheckpointSink] = (),
    public_keys: Mapping[str, Ed25519PublicKey] | None = None,
    expected_heads: Mapping[str, Mapping[str, Any]] | None = None,
    now: datetime | None = None,
    freshness: FreshnessPolicy | None = None,
) -> IntegrityReport:
    """Vérification complète, en lecture seule. Échec fermé : tout problème est rapporté, aucun n'est corrigé ; un
    rapport non vide interdit toute nouvelle prise de risque (``IntegrityReport.allows_new_risk``). ``freshness``
    (avec ``now``, horloge contrôlée) exige des dépôts indépendants récents : une signature valide ne prouve pas la
    fraîcheur."""
    problems: list[str] = []
    keys = public_keys or {}
    contracts = _check_payloads(engine, problems)
    with engine.connect() as connection:
        chain_streams = [
            (table, str(stream))
            for table in sorted(CHAIN_TABLES)
            for (stream,) in connection.execute(text(f"SELECT DISTINCT stream FROM tia.{table}")).all()  # noqa: S608 - liste fermée
        ]
        ledger_keys = connection.execute(text("SELECT DISTINCT account_ref, mandate_id FROM tia.ledger_entries")).all()
    verified = 0
    seen: set[str] = set()
    for table, stream in chain_streams:
        pg_stream = PgChainedStream(engine, table, stream)
        seen.add(pg_stream.checkpoint_id)
        try:
            records = pg_stream.read()
        except ChainIntegrityError as exc:  # rapporté, jamais ignoré
            problems.append(f"{pg_stream.checkpoint_id} : {exc}")
            continue
        verified += _against_sinks(records, pg_stream.checkpoint_id, sinks, keys, problems)
    store = ContractStore(engine)
    for account_ref, mandate_id in ledger_keys:
        name = f"ledger:{account_ref}:{mandate_id}"
        seen.add(name)
        try:
            entries = store.ledger(account_ref, mandate_id)
        except RecordIntegrityError as exc:
            problems.append(str(exc))
            continue
        records = [Record(seq=e.seq, prev=e.prev_hash, body={}, hash=str(e.hash)) for e in entries]
        verified += _against_sinks(records, name, sinks, keys, problems)
    # Flux connus d'un dépôt mais absents de la base : base restaurée d'avant leur création.
    for name in sorted({n for sink in sinks for n in sink.streams()} - seen):
        if not name.startswith("migration:"):
            verified += _against_sinks([], name, sinks, keys, problems)
    verified += _check_migrations(engine, sinks, keys, problems)
    if expected_heads is not None:
        _check_heads(engine, expected_heads, problems)
    if freshness is not None:
        if now is None:
            raise ValueError("la règle de fraîcheur exige l'instant de l'horloge contrôlée")
        problems.extend(assess_freshness(sinks, now=now, policy=freshness, public_keys=keys))
    return IntegrityReport(contracts, len(chain_streams), len(ledger_keys), verified, tuple(problems))


def publish_checkpoints(
    engine: Engine, sinks: Sequence[CheckpointSink], *, key: Ed25519PrivateKey, key_id: str, taken_at: datetime
) -> int:
    """Signe la tête de chaque chaîne (flux et registres comptables) et la dépose dans chaque dépôt extérieur. Un dépôt
    refuse un point de contrôle en recul : c'est le signal d'une base restaurée à un état antérieur."""
    heads = {name: Checkpoint(int(h["seq"]), str(h["hash"])) for name, h in chain_heads(engine).items()}
    with engine.connect() as connection:
        heads.update({p.checkpoint_stream: p.tombstone for p in migration_proofs(connection)})
    published = 0
    for name, head in sorted(heads.items()):
        signed = sign_checkpoint(head, stream=name, taken_at=taken_at, key=key, key_id=key_id)
        for sink in sinks:
            sink.publish(signed)
            published += 1
    return published
