"""Import des fichiers d'une lecture unique de l'historique du terminal (collecteur HISTO-XM) dans le catalogue.

L'origine (``data_origin``) et les étiquettes (compte et source de prix) viennent du **manifeste du collecteur**,
jamais d'un paramètre : le laboratoire ne les choisit pas. Elles suivent la règle de ``xm_snapshot`` (compte et source
``xm-demo…`` pour une lecture du compte de démo, ``sim-…`` pour un collecteur simulé). Ordre des étapes, chacune
bloquante, sur le modèle de ``import_mt5_csv`` :

1. **droits et convention** : licence déclarée par le propriétaire (recherche et conservation) et convention horaire
   passée explicitement (résultat de D12) ;
2. **manifeste** (version 2 seulement) : lu par liste blanche de clés ; ``result`` vaut ``OK`` ; symbole égal au nom
   exact déclaré pour le compte dans ``config/demo/symbols.yaml``, jamais rapproché d'un nom voisin ; barre en formation
   exclue ; écart du serveur mesuré par D12 présent ; heure et fenêtre de cotation contrôlées par leur type seulement ;
   unités ``M15`` et ``M1`` seulement, ``M15`` exigée ; aucun fichier en trop ni en moins ;
3. **intégrité** : empreinte SHA-256 de chaque fichier égale à celle du manifeste ;
4. **base horaire (règle H1 2.0.0, ``h1.py`` et ``h1_activity.py``)** : écart de la base déclarée, à la date de la
   mesure D12, égal à l'écart mesuré ; mesure hors des fenêtres d'exclusion ; pour un jeu ``XM_DEMO``, base déclarée
   parmi « New York + 7 h » et « Europe de l'Est », preuve 1 acquise sur les heures M15 du serveur et contrôle
   d'activité concluant pour la même base, sinon refus nommé. La commande déclare la base, rien ne la choisit. Un jeu
   ``SIMULATED`` n'est pas soumis à la preuve 1 et ses notes le disent ;
4 bis. **contrôles d'import** (C1 à C7, ``histo_xm_checks.py``), jeu ``XM_DEMO`` : appel en séance, dernière barre
   fermée et récente, ouverture des semaines, heure de cotation. Avant toute écriture ; aucun paramètre ne les
   contourne. Un jeu ``SIMULATED`` n'y est pas soumis et ses notes le disent ;
5. **lecture et contrôle qualité** : ``read_mt5_bars_csv`` (horodatages du serveur convertis par la convention
   déclarée), puis ``check_bars`` ; aucune barre n'est retirée, une barre de fermeture est signalée. Seule exception,
   la date de coupure ``before`` : une barre qui finit après elle reste hors du jeu, ses prix ne sont pas lus. Les
   étapes 2 à 4 bis jugent toujours le dossier entier ;
6. **heures brutes** : chaque barre gardée garde l'heure du serveur, texte lu tel quel, à côté de son heure UTC, dans
   le fichier compagnon ``server_times/<symbole>_<unité>.parquet`` de la version, hors de ``data/`` : il est inscrit
   dans ``companion_files`` (ADR 0053), entre dans ``content_sha256`` et est contrôlé par ``catalog.verify``, mais
   jamais dans ``row_count`` ; les notes ne gardent que le chemin, sans empreinte ;
7. **instantané** et 8. **enregistrement**, comme ``import_mt5_csv``.
"""

from __future__ import annotations

import csv
import json
import os
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

import pyarrow as pa
import pyarrow.parquet as pq

from traderia.config import ConfigError
from traderia.config.symbols import EUR_USD, DeclaredSymbols, load_declared_symbols
from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import (
    DataQualityReport,
    DatasetDescriptor,
    DatasetFile,
    DatasetLicence,
    GeneratorSpec,
    dataset_content_digest,
    quality_verdict,
)
from traderia.core.contracts.market import Timeframe
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.storage.market import TIMEFRAMES

from ..catalog import DatasetCatalog, IntegrityError, LabDataError, describe_file, snapshot_files, write_bar_snapshot
from ..mt5_csv import TimeBasis, read_mt5_bars_csv
from ..quality import CHECKER_VERSION, DEFAULT_THRESHOLDS, QualityThresholds, check_bars
from ..xm_snapshot import LABEL_PREFIX, SOURCE_PREFIX, XM_MENTION
from .h1 import DECLARABLE, decide, expected_offset_seconds, measurement_excluded, read_server_times
from .h1_activity import activity, read_ticks
from .histo_xm_checks import BarsFile, check_import
from .importer import check_rights

MANIFEST_NAME: Final = "manifest.json"
MANIFEST_VERSION: Final = "2"
ADAPTER_NAME: Final = "histo-xm-csv"
ADAPTER_VERSION: Final = "1.4.0"  # H1 2.0.0: two declarable server bases and the tick activity control
TIMEFRAMES_ALLOWED: Final = ("M15", "M1")
MANIFEST_KEYS: Final = frozenset(
    {
        "manifest_version",
        "module",
        "module_version",
        "data_origin",
        "symbol",
        "digits",
        "result",
        "account_ref",
        "price_source",
        "forming_bar_excluded",
        "server_utc_offset_seconds",
        "server_offset_measured_at",
        "quote_time_server",
        "quote_window_ms",
        "files",
    }
)
FILE_KEYS: Final = frozenset(
    {"timeframe", "path", "sha256", "requested", "returned", "first_bar", "last_bar", "window_ms"}
)
SIMULATED_SYMBOL: Final = "EURUSD"
"""Nom admis d'un jeu simulé, en plus de celui que ``SIMULATED_MODEL`` déclare."""
SIMULATED_MODEL: Final = "xm-demo-a"  # le collecteur simulé joue le compte A
SYMBOLS_PATH: Final = "config/demo/symbols.yaml"
SERVER_TIMES_DIR: Final = "server_times"
SERVER_TIMES_SCHEMA: Final = pa.schema(
    [pa.field("open_time_utc", pa.timestamp("us", tz="UTC"), nullable=False), pa.field("server_time_raw", pa.string())]
)
SIMULATED_BASIS_NOTE: Final = "Base horaire non prouvée (jeu simulé, jamais une mesure)."
NOTES: Final = {
    DataOrigin.XM_DEMO: "Lecture unique de l'historique du terminal : mesure d'un compte de démo XM, jamais du réel.",
    DataOrigin.SIMULATED: "Fichiers d'un collecteur simulé : jamais une preuve ni une mesure du courtier.",
}


# Aucun refus ne recopie une valeur lue dans le manifeste : elle peut être un prix. Seules les deux formes ci-dessous,
# qui ne peuvent pas en contenir, sont nommées.
_COLLECTOR_FILE: Final = re.compile(r"[A-Z]{6}#?_[A-Z]{1,2}[0-9]{1,2}\.csv")
_DEMO_LABEL: Final = re.compile(r"xm-demo-[a-z]")


def _shown_files(names: Sequence[str]) -> str:
    """Noms à la forme du collecteur ; les autres sont comptés."""
    known = [name for name in names if _COLLECTOR_FILE.fullmatch(name)]
    others = len(names) - len(known)
    return f"{known}" + (f" et {others} au nom non conforme" if others else "")


def _shown_account(account_ref: str) -> str:
    return account_ref if _DEMO_LABEL.fullmatch(account_ref) else "ce compte"


def _keys(mapping: Mapping[str, Any], expected: frozenset[str], where: str) -> None:
    unknown, missing = sorted(set(mapping) - expected), sorted(expected - set(mapping))
    if unknown or missing:
        raise LabDataError(f"{where} : clé inconnue ({len(unknown)}) ou manquante {missing}")


def _origin(value: object) -> DataOrigin:
    origins = {origin.value: origin for origin in LABEL_PREFIX}
    if not isinstance(value, str) or value not in origins:
        raise LabDataError(f"origine refusée : le collecteur déclare {sorted(origins)}")
    return origins[value]


def _labels(origin: DataOrigin, account_ref: object, price_source: object) -> tuple[str, str]:
    label, source = LABEL_PREFIX[origin], SOURCE_PREFIX[origin]
    if not isinstance(account_ref, str) or not account_ref.startswith(label):
        raise LabDataError(f"jeu {origin.value} : compte rangé sous une étiquette {label}…")
    if not isinstance(price_source, str) or not price_source.startswith(source):
        raise LabDataError(f"jeu {origin.value} : source de prix {source}…")
    return account_ref, price_source


def _declared() -> DeclaredSymbols:
    try:
        return load_declared_symbols()
    except ConfigError as error:
        raise LabDataError(f"déclaration des symboles refusée : {error}") from error


def _admitted_symbols(origin: DataOrigin, account_ref: str, declared: DeclaredSymbols) -> tuple[str, ...]:
    """Noms admis, comparés tels quels : pour ``XM_DEMO``, le seul nom déclaré pour le compte du manifeste."""
    if origin is DataOrigin.SIMULATED:
        model = declared.name(SIMULATED_MODEL, EUR_USD)
        return (SIMULATED_SYMBOL,) if model is None else (SIMULATED_SYMBOL, model)
    symbol = declared.name(account_ref, EUR_USD)
    if symbol is None:
        raise LabDataError(f"aucun symbole déclaré pour {_shown_account(account_ref)} ({SYMBOLS_PATH})")
    return (symbol,)


def _read_manifest(directory: Path) -> tuple[dict[str, Any], str]:
    path = directory / MANIFEST_NAME
    if not path.is_file():
        raise LabDataError(f"{MANIFEST_NAME} absent : import refusé")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise LabDataError(f"{MANIFEST_NAME} illisible : {error}") from error
    if not isinstance(manifest, dict):
        raise LabDataError(f"{MANIFEST_NAME} : objet attendu")
    _keys(manifest, MANIFEST_KEYS, MANIFEST_NAME)
    if manifest["manifest_version"] != MANIFEST_VERSION:
        raise LabDataError(f"manifest_version inconnue : lecteur de la version {MANIFEST_VERSION!r}")
    return manifest, describe_file(path, directory).sha256


def _check_quote(manifest: Mapping[str, Any]) -> None:
    """Type des deux clés de cotation seulement : l'heure n'est pas jugée ici."""
    quoted, window = manifest["quote_time_server"], manifest["quote_window_ms"]
    if quoted is not None and _count(quoted) is None:
        raise LabDataError("quote_time_server : entier ou null attendu")
    if not isinstance(window, list) or len(window) != 2 or any(_count(bound) is None for bound in window):
        raise LabDataError("quote_window_ms : deux entiers attendus")


def _check_manifest(
    manifest: Mapping[str, Any], account_ref: str, admitted: Sequence[str]
) -> dict[str, Mapping[str, Any]]:
    """Contrôles du manifeste ; rend les entrées de fichiers par unité de temps."""
    if manifest["result"] != "OK":
        raise LabDataError("result différent de « OK » : seule une lecture « OK » s'importe")
    if manifest["symbol"] not in admitted:
        raise LabDataError(f"symbole refusé pour {_shown_account(account_ref)} : attendu {' ou '.join(admitted)}")
    if manifest["forming_bar_excluded"] is not True:
        raise LabDataError("la barre en formation doit être exclue par le collecteur")
    offset, measured = manifest["server_utc_offset_seconds"], manifest["server_offset_measured_at"]
    if isinstance(offset, bool) or not isinstance(offset, int) or not isinstance(measured, str) or not measured:
        raise LabDataError("écart du serveur mesuré par D12 (valeur et date) exigé")
    _check_quote(manifest)
    digits = manifest["digits"]
    if isinstance(digits, bool) or not isinstance(digits, int) or not 0 <= digits <= 10:
        raise LabDataError("digits invalide")
    files = manifest["files"]
    if not isinstance(files, list) or not files:
        raise LabDataError("files : liste non vide attendue")
    entries: dict[str, Mapping[str, Any]] = {}
    for entry in files:
        if not isinstance(entry, dict):
            raise LabDataError("files : objets attendus")
        _keys(entry, FILE_KEYS, "entrée de files")
        timeframe = entry["timeframe"]
        if timeframe not in TIMEFRAMES_ALLOWED or timeframe in entries:
            raise LabDataError("unité refusée : unités admises M15 et M1, une fois chacune")
        if entry["path"] != f"{manifest['symbol']}_{timeframe}.csv":
            raise LabDataError(f"fichier de l'unité {timeframe} : nom attendu {manifest['symbol']}_{timeframe}.csv")
        entries[timeframe] = entry
    return entries


def _count(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _data_lines(path: Path) -> int:
    """Lignes de données comptées comme ``read_mt5_bars_csv`` les lit (en-tête exclu, avant tout retrait)."""
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return sum(1 for _ in csv.DictReader(handle))


def _check_counts(directory: Path, entry: Mapping[str, Any]) -> None:
    """``returned`` égale les lignes de données du fichier et ``requested`` lui est au moins égal : un fichier tronqué
    ou complété après la lecture est refusé."""
    returned, requested = _count(entry["returned"]), _count(entry["requested"])
    if returned is None or returned < 0:
        raise LabDataError(f"{entry['path']} : returned, entier positif ou nul attendu")
    if requested is None or requested < returned:
        raise LabDataError(f"{entry['path']} : requested, entier au moins égal à returned attendu")
    lines = _data_lines(directory / str(entry["path"]))
    if lines != returned:
        raise LabDataError(f"{entry['path']} : {lines} lignes de données, différent de returned {returned}")


def _check_files(directory: Path, entries: Mapping[str, Mapping[str, Any]]) -> None:
    present = {path.name for path in directory.iterdir() if path.is_file()}
    expected = {MANIFEST_NAME, *(str(entry["path"]) for entry in entries.values())}
    extra, missing = sorted(present - expected), sorted(expected - present)
    if extra or missing:
        raise LabDataError(
            f"fichiers en trop {_shown_files(extra)} ou manquants {_shown_files(missing)} par rapport au manifeste"
        )
    for entry in entries.values():
        actual = describe_file(directory / str(entry["path"]), directory).sha256
        if actual != entry["sha256"]:
            raise IntegrityError(f"{entry['path']} : empreinte {actual} différente de celle du manifeste")
        _check_counts(directory, entry)


def _generator(origin: DataOrigin, manifest: Mapping[str, Any], manifest_sha256: str) -> GeneratorSpec | None:
    """Un jeu SIMULATED nomme ce qui l'a produit (contrat ``DatasetDescriptor``) : ici le collecteur lancé avec un faux
    paquet. Il n'a pas de graine (0) ; le manifeste, par son empreinte, le décrit."""
    if origin is not DataOrigin.SIMULATED:
        return None
    return GeneratorSpec(
        generator=str(manifest["module"]),
        generator_version=str(manifest["module_version"]),
        seed=0,
        parameters={
            "collector": "simulated package",
            "seed": "aucune, le manifeste décrit le jeu",
            "manifest_sha256": manifest_sha256,
        },
    )


def _measured_at(text: object) -> datetime:
    try:
        moment = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError as error:
        raise LabDataError("écart du serveur mesuré par D12 : date illisible") from error
    if moment.tzinfo is None:
        raise LabDataError("écart du serveur mesuré par D12 : date sans fuseau")
    return moment


def _check_time_basis(origin: DataOrigin, manifest: Mapping[str, Any], time_basis: TimeBasis, m15_path: Path) -> str:
    """Règle H1 2.0.0 (fiche HISTO-XM v2.1, § 5) : rend les phrases des notes, ou refuse l'import."""
    measured_text = str(manifest["server_offset_measured_at"])
    measured, offset = _measured_at(measured_text), int(manifest["server_utc_offset_seconds"])
    declared = DECLARABLE.get(time_basis)
    if origin is DataOrigin.XM_DEMO and declared is None:
        raise LabDataError("jeu XM_DEMO : la règle H1 ne prouve que les bases New York + 7 h et Europe de l'Est")
    if measurement_excluded(measured):
        raise LabDataError(
            f"mesure D12 du {measured_text} dans une fenêtre d'exclusion autour d'un changement d'heure (K1)"
        )
    expected = expected_offset_seconds(time_basis, measured)
    if expected != offset:
        raise LabDataError(
            f"convention horaire déclarée contredite par D12 : {expected} s attendus le {measured_text}, "
            f"{offset} s mesurés"
        )
    if origin is DataOrigin.SIMULATED or declared is None:
        return SIMULATED_BASIS_NOTE
    verdict = decide(read_server_times(m15_path), declared)
    if verdict.refusal_reason is not None:
        raise LabDataError(verdict.refusal_reason)
    observed = activity(read_ticks(m15_path))
    lines = " ; ".join(observed.lines())
    if observed.matched != declared:
        raise LabDataError(
            f"base horaire non prouvée (H1) : contrôle d'activité non concluant pour la base déclarée ; {lines}"
        )
    sentence = verdict.declared_result.sentence(offset_seconds=offset, measured_at=measured_text)
    return f"{sentence} {lines}."


def _raw_times(path: Path) -> list[str]:
    """Colonne ``datetime`` telle qu'écrite, pour la comparer au manifeste."""
    with path.open(newline="", encoding="utf-8-sig") as handle:
        return [(row.get("datetime") or "").strip() for row in csv.DictReader(handle)]


def _import_checks(
    directory: Path,
    manifest: Mapping[str, Any],
    entries: Mapping[str, Mapping[str, Any]],
    *,
    origin: DataOrigin,
    account_ref: str,
    price_source: str,
    time_basis: TimeBasis,
    timeframe: Timeframe,
) -> str:
    """Contrôles C1 à C7 (``histo_xm_checks``) sur le fichier M15 et sur celui de l'unité importée : rend la phrase des
    notes, ou refuse l'import. Un jeu simulé n'a ni appel ni séance à juger : sa note le dit."""
    if origin is DataOrigin.SIMULATED:
        return "Contrôles d'import C1 à C7 non appliqués : jeu simulé."
    files = [
        BarsFile(
            unit,
            entries[unit]["first_bar"],
            entries[unit]["last_bar"],
            entries[unit]["window_ms"],
            _raw_times(directory / str(entries[unit]["path"])),
        )
        for unit in dict.fromkeys(("M15", timeframe))
    ]
    notes = check_import(
        account_ref=account_ref,
        price_source=price_source,
        time_basis=time_basis,
        files=files,
        quote_time_server=manifest["quote_time_server"],
        quote_window_ms=manifest["quote_window_ms"],
    )
    return " ".join(notes)


def _raw_server_times(path: Path, time_basis: TimeBasis) -> dict[datetime, str]:
    """Heure brute de chaque instant UTC, texte de la colonne ``datetime`` lu tel quel ; première occurrence gardée,
    comme ``_deduplicate``."""
    with path.open(newline="", encoding="utf-8-sig") as handle:
        texts = [(row.get("datetime") or "").strip() for row in csv.DictReader(handle)]
    raw: dict[datetime, str] = {}
    for text, naive in zip(texts, read_server_times(path), strict=True):
        moment = time_basis.to_utc(naive) if naive is not None else None
        if moment is not None:
            raw.setdefault(moment, text)
    return raw


def _write_server_times(target: Path, kept: list[Bar], raw: Mapping[datetime, str]) -> tuple[DatasetFile, str]:
    """Écrit le fichier compagnon ; rend sa description (chemin relatif à la version, empreinte, lignes, taille) et la
    phrase des notes, qui nomme le chemin sans l'empreinte : celle-ci vit dans ``companion_files`` (ADR 0053)."""
    missing = [bar.open_time_utc for bar in kept if bar.open_time_utc not in raw]
    if missing:
        raise LabDataError(f"heure brute du serveur introuvable pour {missing[0].isoformat()}")
    rows = [{"open_time_utc": bar.open_time_utc, "server_time_raw": raw[bar.open_time_utc]} for bar in kept]
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name("." + target.name + ".tmp")
    pq.write_table(pa.Table.from_pylist(rows, schema=SERVER_TIMES_SCHEMA), temporary, compression="zstd")
    os.replace(temporary, target)
    described = describe_file(target, target.parent.parent)
    return described, f"Heures brutes du serveur dans le fichier compagnon {described.path}, couvert par l'empreinte."


def _notes_limit() -> int:
    """Longueur maximale des notes, lue dans le contrat ``DatasetDescriptor`` (jamais écrite en dur)."""
    for constraint in DatasetDescriptor.model_fields["notes"].metadata:
        limit = getattr(constraint, "max_length", None)
        if isinstance(limit, int):
            return limit
    raise LabDataError("longueur maximale des notes introuvable dans le contrat")


def _bounded_notes(notes: str) -> str:
    limit = _notes_limit()
    if len(notes) > limit:
        raise LabDataError(f"notes du descripteur trop longues : {len(notes)} caractères, {limit} au plus")
    return notes


def _deduplicate(bars: list[Bar]) -> list[Bar]:
    kept: dict[datetime, Bar] = {}
    for bar in bars:
        kept.setdefault(bar.open_time_utc, bar)
    return [kept[moment] for moment in sorted(kept)]


def _check_cut(before: datetime | None) -> None:
    """Date de coupure : avec un fuseau, et à la minute en UTC, seule précision que les notes écrivent."""
    if before is None:
        return
    if before.utcoffset() is None:
        raise LabDataError("date de coupure sans fuseau : refusée")
    moment = before.astimezone(UTC)
    if moment.second or moment.microsecond:
        raise LabDataError("date de coupure avec des secondes : refusée, elle se donne à la minute")


def import_histo_xm(
    catalog: DatasetCatalog,
    directory: Path,
    *,
    dataset_id: str,
    version: str,
    title: str,
    timeframe: Timeframe,
    time_basis: TimeBasis | None,
    licence: DatasetLicence,
    clock: Clock,
    expected_period: tuple[datetime, datetime] | None = None,
    thresholds: QualityThresholds = DEFAULT_THRESHOLDS,
    before: datetime | None = None,
) -> tuple[DatasetDescriptor, DataQualityReport]:
    check_rights(licence)
    if time_basis is None:
        raise LabDataError("convention horaire déclarée exigée (résultat de D12) : aucune conversion supposée")
    _check_cut(before)
    manifest, manifest_sha256 = _read_manifest(directory)
    origin = _origin(manifest["data_origin"])
    account_ref, price_source = _labels(origin, manifest["account_ref"], manifest["price_source"])
    declared = _declared()
    entries = _check_manifest(manifest, account_ref, _admitted_symbols(origin, account_ref, declared))
    if "M15" not in entries:
        raise LabDataError("preuve H1 définie sur M15 : manifeste sans fichier M15")
    if timeframe not in entries:
        raise LabDataError(f"unité {timeframe} absente du manifeste")
    _check_files(directory, entries)
    for unit in dict.fromkeys(("M15", timeframe)):  # une date hors de portée se refuse avant toute conversion
        read_server_times(directory / str(entries[unit]["path"]))
    basis_note = _check_time_basis(origin, manifest, time_basis, directory / str(entries["M15"]["path"]))
    checks_note = _import_checks(
        directory,
        manifest,
        entries,
        origin=origin,
        account_ref=account_ref,
        price_source=price_source,
        time_basis=time_basis,
        timeframe=timeframe,
    )
    symbol = str(manifest["symbol"])
    source_ref = f"{manifest['module']} {manifest['module_version']}, manifeste sha256 {manifest_sha256}"
    removed = (
        "Aucune barre retirée"
        if before is None
        else f"Barres finissant après le {before.astimezone(UTC):%Y-%m-%d %H:%M} UTC gardées hors du jeu ; "
        "aucune autre retirée"
    )
    notes = (
        f"{NOTES[origin]} D12 : écart du serveur {manifest['server_utc_offset_seconds']} s, le "
        f"{manifest['server_offset_measured_at']} (mesure ponctuelle). Symbole déclaré par compte : {SYMBOLS_PATH}, "
        f"sha256 {declared.sha256}. Barre en formation exclue par le collecteur. "
        f"{removed} ; fermetures signalées au contrôle qualité. "
        f"{basis_note} {checks_note}"
    )
    if origin is DataOrigin.SIMULATED and any(XM_MENTION.search(text) for text in (title, notes, source_ref)):
        raise LabDataError("jeu SIMULATED présenté comme venant de XM : refusé")
    catalog.prepare(dataset_id, version)
    acquired_at = clock.now()

    data_path = directory / str(entries[timeframe]["path"])
    parsed = read_mt5_bars_csv(
        data_path,
        symbol=symbol,
        timeframe=timeframe,
        account_ref=account_ref,
        time_basis=time_basis,
        data_origin=origin,
        before=before,
    )
    if before is not None:
        notes = f"{notes} Barres tenues à l'écart : {parsed.held_back}."
    findings = check_bars(
        parsed.bars,
        symbol=symbol,
        timeframe=timeframe,
        issues=parsed.issues,
        rows_read=parsed.rows_read,
        has_spread=parsed.has_spread,
        has_volume=parsed.has_volume,
        expected_period=expected_period,
        thresholds=thresholds,
    )
    kept = _deduplicate(parsed.bars)
    if not kept:
        raise LabDataError("aucune barre valide : rien à enregistrer")
    raw_files = tuple(
        sorted(
            (describe_file(directory / name, directory) for name in (MANIFEST_NAME, data_path.name)),
            key=lambda f: f.path,
        )
    )
    try:
        companion, raw_note = _write_server_times(
            catalog.version_dir(dataset_id, version) / SERVER_TIMES_DIR / f"{symbol}_{timeframe}.parquet",
            kept,
            _raw_server_times(data_path, time_basis),
        )
        full_notes = _bounded_notes(f"{notes} {raw_note}")
        data_root = catalog.data_dir(dataset_id, version)
        files = snapshot_files(data_root, write_bar_snapshot(data_root, kept, ingested_at=acquired_at))
        descriptor = DatasetDescriptor(
            dataset_id=dataset_id,
            version=version,
            title=title,
            data_origin=origin,
            kind="BARS",
            symbols=(symbol,),
            timeframe=timeframe,
            period_start=kept[0].open_time_utc,
            period_end=kept[-1].open_time_utc + TIMEFRAMES[timeframe],
            acquired_at=acquired_at,
            adapter=ADAPTER_NAME,
            adapter_version=ADAPTER_VERSION,
            source_ref=source_ref,
            account_ref=account_ref,
            price_source=price_source,
            time_basis=time_basis.describe(),
            licence=licence,
            generator=_generator(origin, manifest, manifest_sha256),
            files=files,
            source_files=raw_files,
            companion_files=(companion,),
            row_count=sum(f.rows for f in files),
            content_sha256=dataset_content_digest(files, (companion,)),
            notes=full_notes,
        )
        report = DataQualityReport(
            report_id=uuid7(),
            dataset_id=dataset_id,
            dataset_version=version,
            content_sha256=descriptor.content_sha256,
            data_origin=origin,
            checked_at=acquired_at,
            checker_version=CHECKER_VERSION,
            rows_checked=parsed.rows_read,
            thresholds=thresholds.as_dict(),
            findings=tuple(findings),
            verdict=quality_verdict(findings),
        )
        catalog.register(descriptor, report)
    except BaseException:
        catalog.discard_unregistered(dataset_id, version)  # aucune version à moitié écrite
        raise
    return descriptor, report
