"""Séances simulées en consultation : ``GET /api/v1/simulations`` lit un répertoire fixé par la configuration.

Cinq conditions : répertoire fixé par ``config/ui/simulations.yaml`` (aucun chemin dans la requête) ; seuls des
``*.json`` à plat, de taille bornée ; chaque fichier revalidé (en-tête « session simulée » et provenance ``SIMULATED``,
sinon refusé, sans aucun chiffre) ; répertoire absent ou vide : aucune séance ; ``research/`` n'est jamais une séance.
Au-delà du nombre maximal de fichiers : « N fichiers non lus », jamais une troncature silencieuse.
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.unit.test_api_read import NOW, FakeRepository
from traderia.api.accounts import DeclaredAccounts
from traderia.api.app import API_PREFIX, create_app
from traderia.api.schemas import Availability, SimulationRefusal
from traderia.api.simulations import (
    DEFAULT_SIMULATIONS_PATH,
    SimulationsPolicy,
    SimulationsRead,
    SimulationsReader,
    load_simulations_policy,
)
from traderia.api.views import Assembler
from traderia.config.loading import ConfigError
from traderia.core.contracts import DataOrigin, Side
from traderia.core.ports import FixedClock
from traderia.lab.simulated_session import HEADER, ClosedTrade, SessionRecord, to_json

pytestmark = pytest.mark.unit

PRICES = ("entry", "stop", "target", "exit", "volume_lots")


def _trade(minutes: int, exit_price: str, reason: str) -> ClosedTrade:
    return ClosedTrade(
        strategy_id="trend-breakout",
        side=Side.BUY,
        opened_at=NOW + timedelta(minutes=minutes),
        closed_at=NOW + timedelta(minutes=minutes + 30),
        entry=Decimal("1.1000"),
        stop=Decimal("1.0980"),
        target=Decimal("1.1040"),
        exit=Decimal(exit_price),
        exit_reason=reason,  # type: ignore[arg-type]
        volume_lots=Decimal("0.01"),
    )


def _record(seed: int = 7) -> SessionRecord:
    return SessionRecord(
        data_origin=DataOrigin.SIMULATED,
        seed=seed,
        symbol="EURUSD",
        timeframe="M5",
        bar_count=288,
        strategies=(("trend-breakout", "1.0.0"),),
        intents=4,
        signed=3,
        sent=2,
        refusals=(("max-positions", 1),),
        trades=(_trade(0, "1.1040", "TARGET"), _trade(60, "1.0980", "STOP")),
        open_positions=0,
    )


def _policy(root: Path, *, max_files: int = 50, max_file_bytes: int = 262_144) -> SimulationsPolicy:
    return SimulationsPolicy(sessions_dir=root, max_file_bytes=max_file_bytes, max_files=max_files)


def _read(root: Path, **limits: int) -> SimulationsRead:
    return SimulationsReader(_policy(root, **limits)).read()


def _write(root: Path, name: str, text: str | bytes) -> None:
    root.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8") if isinstance(text, str) else text
    (root / name).write_bytes(data)


def _edited(**changes: object) -> str:
    payload = json.loads(to_json(_record()))
    payload.update(changes)
    return json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


# --- configuration ------------------------------------------------------------------------------------------------


def test_the_shipped_configuration_names_a_directory_outside_the_repository_content() -> None:
    policy = load_simulations_policy(DEFAULT_SIMULATIONS_PATH)
    assert policy is not None
    assert policy.sessions_dir == Path("var/simulated-sessions")
    assert (policy.max_file_bytes, policy.max_files) == (262_144, 50)


def test_no_configuration_means_no_directory_and_no_session(tmp_path: Path) -> None:
    assert load_simulations_policy(tmp_path / "absent.yaml") is None


@pytest.mark.parametrize(
    "body",
    [
        "sessions_dir: var/s\nmax_file_bytes: 262144\n",  # champ manquant
        "sessions_dir: var/s\nmax_file_bytes: 262144\nmax_files: 50\npath: x\n",  # champ inconnu
        "sessions_dir: /etc\nmax_file_bytes: 262144\nmax_files: 50\n",  # chemin absolu
        "sessions_dir: C:/x\nmax_file_bytes: 262144\nmax_files: 50\n",  # lecteur
        "sessions_dir: var/../..\nmax_file_bytes: 262144\nmax_files: 50\n",  # remontée
        "sessions_dir: research/sim_v3\nmax_file_bytes: 262144\nmax_files: 50\n",  # simulations du cadrage
        "sessions_dir: var/s\nmax_file_bytes: 0\nmax_files: 50\n",
        "sessions_dir: var/s\nmax_file_bytes: 262144\nmax_files: 0\n",
        "sessions_dir: var/s\nmax_file_bytes: 99999999\nmax_files: 50\n",
        "sessions_dir: var/s\nmax_file_bytes: true\nmax_files: 50\n",
    ],
)
def test_a_wrong_configuration_stops_the_api(tmp_path: Path, body: str) -> None:
    path = tmp_path / "simulations.yaml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_simulations_policy(path)


# --- répertoire ---------------------------------------------------------------------------------------------------


def test_an_absent_directory_means_no_session(tmp_path: Path) -> None:
    read = _read(tmp_path / "absent")
    assert read.availability is Availability.NOT_DEPLOYED
    assert (read.sessions, read.refused, read.unread_files) == ((), (), 0)


def test_an_empty_directory_means_no_session(tmp_path: Path) -> None:
    (tmp_path / "s").mkdir()
    read = _read(tmp_path / "s")
    assert read.availability is Availability.AVAILABLE
    assert (read.sessions, read.refused, read.unread_files, read.ignored_entries) == ((), (), 0, 0)


def test_a_file_in_place_of_the_directory_is_unavailable(tmp_path: Path) -> None:
    (tmp_path / "s").write_text("x", encoding="utf-8")
    read = _read(tmp_path / "s")
    assert read.availability is Availability.UNAVAILABLE
    assert read.sessions == ()


# --- une séance valide --------------------------------------------------------------------------------------------


def test_a_valid_session_is_shown_in_r_only_and_marked_simulated(tmp_path: Path) -> None:
    _write(tmp_path, "s-001.json", to_json(_record()))
    read = _read(tmp_path)
    assert read.availability is Availability.AVAILABLE
    assert read.refused == ()
    (session,) = read.sessions
    assert session.file == "s-001.json"
    assert session.header == HEADER
    assert session.data_origin == "SIMULATED"
    assert (session.seed, session.symbol, session.timeframe, session.bar_count) == (7, "EURUSD", "M5", 288)
    assert [t.r_multiple for t in session.trades] == ["2.00", "-1.00"]
    assert (session.trade_count, session.total_r, session.max_drawdown_r) == (2, "1.00", "1.00")
    assert [(r.rule, r.count) for r in session.refusals] == [("max-positions", 1)]
    dumped = session.model_dump(mode="json")
    assert not set(PRICES) & {key for trade in dumped["trades"] for key in trade}
    assert not set(PRICES) & set(dumped)


def test_sessions_are_listed_by_file_name(tmp_path: Path) -> None:
    _write(tmp_path, "b.json", to_json(_record(2)))
    _write(tmp_path, "a.json", to_json(_record(1)))
    assert [s.file for s in _read(tmp_path).sessions] == ["a.json", "b.json"]


# --- refus : nom et code seulement, aucun chiffre ------------------------------------------------------------------


def _refused(tmp_path: Path, name: str, text: str | bytes, **limits: int) -> tuple[str | None, SimulationRefusal]:
    _write(tmp_path, name, text)
    read = _read(tmp_path, **limits)
    assert read.sessions == ()
    (refused,) = read.refused
    assert set(refused.model_dump()) == {"file", "reason"}
    return refused.file, refused.reason


def test_a_header_that_differs_by_one_character_is_refused(tmp_path: Path) -> None:
    altered = HEADER[:-1] + ("X" if HEADER[-1] != "X" else "Y")
    assert _refused(tmp_path, "h.json", _edited(header=altered)) == ("h.json", SimulationRefusal.NOT_SIMULATED_HEADER)


def test_a_missing_header_is_refused(tmp_path: Path) -> None:
    payload = json.loads(to_json(_record()))
    del payload["header"]
    text = json.dumps(payload)
    assert _refused(tmp_path, "h.json", text)[1] is SimulationRefusal.NOT_SIMULATED_HEADER


@pytest.mark.parametrize("origin", ["EXTERNAL_HISTORICAL", "XM_REAL", None])
def test_any_origin_but_simulated_is_refused(tmp_path: Path, origin: str | None) -> None:
    assert _refused(tmp_path, "o.json", _edited(data_origin=origin))[1] is SimulationRefusal.NOT_SIMULATED_ORIGIN


def test_a_file_above_the_size_limit_is_refused_unread(tmp_path: Path) -> None:
    text = to_json(_record())
    reason = _refused(tmp_path, "big.json", text, max_file_bytes=len(text.encode("utf-8")) - 1)[1]
    assert reason is SimulationRefusal.TOO_LARGE


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (b"\xff\xfe{}", SimulationRefusal.NOT_UTF8),
        ("{not json", SimulationRefusal.NOT_JSON),
        ("[1, 2]", SimulationRefusal.INVALID),
    ],
)
def test_unreadable_content_is_refused(tmp_path: Path, text: str | bytes, reason: SimulationRefusal) -> None:
    assert _refused(tmp_path, "c.json", text)[1] is reason


def test_an_unknown_field_is_refused(tmp_path: Path) -> None:
    assert _refused(tmp_path, "u.json", _edited(balance="100"))[1] is SimulationRefusal.INVALID


def test_an_incoherent_session_is_refused(tmp_path: Path) -> None:
    assert _refused(tmp_path, "i.json", _edited(signed=9))[1] is SimulationRefusal.INVALID


def test_a_tampered_figure_is_refused_as_inconsistent(tmp_path: Path) -> None:
    payload = json.loads(to_json(_record()))
    payload["trades"][0]["r_multiple"] = "5.00"
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    assert _refused(tmp_path, "t.json", text)[1] is SimulationRefusal.INCONSISTENT


def test_a_reformatted_file_is_refused_as_inconsistent(tmp_path: Path) -> None:
    text = json.dumps(json.loads(to_json(_record())))  # mêmes valeurs, autre écriture
    assert _refused(tmp_path, "f.json", text)[1] is SimulationRefusal.INCONSISTENT


def test_an_unsafe_file_name_is_refused_without_being_shown(tmp_path: Path) -> None:
    assert _refused(tmp_path, "séance 1.json", to_json(_record())) == (None, SimulationRefusal.BAD_NAME)


def test_a_directory_named_like_a_session_is_refused(tmp_path: Path) -> None:
    (tmp_path / "d.json").mkdir()
    read = _read(tmp_path)
    assert [(f.file, f.reason) for f in read.refused] == [("d.json", SimulationRefusal.NOT_REGULAR)]


def test_other_entries_are_counted_never_read(tmp_path: Path) -> None:
    _write(tmp_path, "notes.md", "# rien")
    _write(tmp_path, ".hidden.json", to_json(_record()))
    _write(tmp_path / "sub", "s.json", to_json(_record()))
    read = _read(tmp_path)
    assert (read.sessions, read.refused, read.ignored_entries) == ((), (), 3)


def test_files_beyond_the_limit_are_counted_as_unread(tmp_path: Path) -> None:
    for seed in range(5):
        _write(tmp_path, f"s-{seed}.json", to_json(_record(seed)))
    read = _read(tmp_path, max_files=3)
    assert [s.file for s in read.sessions] == ["s-0.json", "s-1.json", "s-2.json"]
    assert read.unread_files == 2


def test_a_refused_file_never_hides_the_valid_ones(tmp_path: Path) -> None:
    _write(tmp_path, "a.json", to_json(_record()))
    _write(tmp_path, "b.json", _edited(data_origin="EXTERNAL_HISTORICAL"))
    read = _read(tmp_path)
    assert [s.file for s in read.sessions] == ["a.json"]
    assert [(f.file, f.reason) for f in read.refused] == [("b.json", SimulationRefusal.NOT_SIMULATED_ORIGIN)]


# --- assemblage et route ------------------------------------------------------------------------------------------


def _assembler(reader: SimulationsReader | None) -> Assembler:
    return Assembler(
        FakeRepository(), FixedClock(NOW), lambda: DeclaredAccounts(Availability.NOT_DEPLOYED), simulations=reader
    )


def test_no_configured_directory_says_so(tmp_path: Path) -> None:
    response = _assembler(None).simulations()
    assert response.availability is Availability.NOT_DEPLOYED
    assert response.sessions == ()
    assert response.source.name == "aucun répertoire configuré"
    assert response.source.data_origin is DataOrigin.SIMULATED


def test_the_source_names_the_configured_directory_never_an_absolute_path(tmp_path: Path) -> None:
    _write(tmp_path, "a.json", to_json(_record()))
    reader = SimulationsReader(_policy(tmp_path), shown_as="var/simulated-sessions")
    response = _assembler(reader).simulations()
    assert response.source.name == "var/simulated-sessions"
    assert str(tmp_path) not in response.model_dump_json()
    assert response.max_files == 50
    assert [s.file for s in response.sessions] == ["a.json"]


def test_the_route_is_a_read_with_the_envelope_and_refuses_writes(tmp_path: Path) -> None:
    client = TestClient(create_app(_assembler(None)), base_url="http://127.0.0.1:8765")
    response = client.get(f"{API_PREFIX}/simulations")
    assert response.status_code == 200
    assert response.json()["meta"]["read_only"] is True
    assert response.headers["Cache-Control"] == "no-store"
    assert client.post(f"{API_PREFIX}/simulations").status_code == 405


def test_the_route_takes_no_path_from_the_request(tmp_path: Path) -> None:
    client = TestClient(create_app(_assembler(None)), base_url="http://127.0.0.1:8765")
    for query in ("?dir=/etc", "?path=..%2F..", "?sessions_dir=research"):
        assert client.get(f"{API_PREFIX}/simulations{query}").json()["source"]["name"] == "aucun répertoire configuré"
    assert client.get(f"{API_PREFIX}/simulations/x.json").status_code == 404
