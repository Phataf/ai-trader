"""Import HISTO-XM sous la règle H1 2.0.0 : la commande déclare la base et n'en choisit aucune ; un jeu ``XM_DEMO``
n'entre que dans la base prouvée par ses ouvertures et par son activité. Manifestes et barres fictifs."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.h1_fictitious import fictitious_bars
from tests.unit.test_cli_lab_import_histo_xm import arguments, licence_file
from tests.unit.test_lab_histo_xm_import import XM_DEMO_LABELS, import_sample, write_histo
from traderia.cli.app import app
from traderia.lab.data import DatasetCatalog, LabDataError, TimeBasis
from traderia.lab.data.external.histo_xm import ADAPTER_VERSION

EUROPE_BASIS = TimeBasis("SERVER_EASTERN_EUROPE")
runner = CliRunner()


def lines(server: str, *, shape: str = "plain") -> list[str]:
    """Du lundi 26/02/2024 au lundi 11/11/2024 à 10:00, heure du serveur : la dernière barre est en séance."""
    lines: list[str] = []
    bars = fictitious_bars(server, date(2024, 2, 25), date(2024, 11, 10), shape=shape)
    end = datetime(2024, 11, 11, 10)  # noqa: DTZ001 - heure du serveur, sans fuseau
    for index, (when, ticks) in enumerate(bar for bar in bars if bar[0] < end):
        o = 1.03 + 0.0001 * (index % 7)
        c = o + 0.00005
        lines.append(f"{when:%Y-%m-%d %H:%M:%S},{o:.5f},{c + 0.00003:.5f},{o - 0.00003:.5f},{c:.5f},{ticks},12,0")
    return lines


def histo(directory: Path, server: str, **changes: Any) -> Path:
    return write_histo(directory, lines(server, **changes), **XM_DEMO_LABELS)


def test_a_european_reading_is_imported_under_the_european_basis(tmp_path: Path) -> None:
    descriptor, _ = import_sample(
        DatasetCatalog(tmp_path / "catalog"),
        histo(tmp_path / "histo", "eastern_europe"),
        title="Barres M15 fictives",
        time_basis=EUROPE_BASIS,
    )
    assert ADAPTER_VERSION == "1.4.0" == descriptor.adapter_version
    assert descriptor.time_basis == EUROPE_BASIS.describe()
    assert descriptor.period_start == datetime(2024, 2, 25, 22, tzinfo=UTC)
    assert "Deuxième hypothèse, choisie après un refus." in descriptor.notes
    assert "Déduit des barres" in descriptor.notes
    assert "résultat : concorde avec Europe de l'Est" in descriptor.notes


@pytest.mark.parametrize(
    ("server", "basis"),
    [("eastern_europe", TimeBasis("SERVER_NY_OFFSET", 7)), ("new_york_plus_7", EUROPE_BASIS)],
)
def test_the_other_declared_basis_is_refused(tmp_path: Path, server: str, basis: TimeBasis) -> None:
    directory = histo(tmp_path / "histo", server)
    with pytest.raises(LabDataError, match=r"base horaire non prouvée \(H1\).*fautes par base"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory, title="Barres M15", time_basis=basis)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_a_flat_activity_refuses_even_when_every_opening_is_right(tmp_path: Path) -> None:
    directory = histo(tmp_path / "histo", "eastern_europe", shape="flat")
    with pytest.raises(LabDataError, match="contrôle d'activité non concluant pour la base déclarée"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory, title="Barres M15", time_basis=EUROPE_BASIS)


def test_c6_expects_the_openings_of_the_declared_basis(tmp_path: Path) -> None:
    descriptor, _ = import_sample(
        DatasetCatalog(tmp_path / "catalog"),
        histo(tmp_path / "histo", "eastern_europe"),
        title="Barres M15 fictives",
        time_basis=EUROPE_BASIS,
    )
    assert "0 semaine(s) sur" in descriptor.notes


def command(tmp_path: Path, *extra: str, offset: bool = False) -> list[str]:
    given = arguments(tmp_path)
    if not offset:
        position = given.index("--server-ny-offset")
        given = given[:position] + given[position + 2 :]
    return [*given, *extra]


def test_the_command_declares_the_european_basis(tmp_path: Path) -> None:
    licence_file(tmp_path)
    histo(tmp_path / "histo", "eastern_europe")
    result = runner.invoke(app, command(tmp_path, "--server-eastern-europe", "--dry-run"))
    assert result.exit_code == 0, result.output
    assert "concorde avec Europe de l'Est" in result.output


def test_the_command_takes_exactly_one_basis(tmp_path: Path) -> None:
    licence_file(tmp_path)
    write_histo(tmp_path / "histo", lines("eastern_europe")[:40])
    for given in (command(tmp_path), command(tmp_path, "--server-eastern-europe", offset=True)):
        assert runner.invoke(app, given).exit_code == 2
    assert not (tmp_path / "catalog").exists()


def test_a_european_call_window_is_read_in_the_declared_basis() -> None:
    at = datetime(2024, 3, 18, 10)  # noqa: DTZ001 - heure du serveur, sans fuseau
    moment = EUROPE_BASIS.to_utc(at)
    assert moment == datetime(2024, 3, 18, 8, tzinfo=UTC)
    assert TimeBasis("SERVER_NY_OFFSET", 7).to_utc(at) == moment - timedelta(hours=1)
