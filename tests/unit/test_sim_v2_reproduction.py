"""Non-régression du cadrage (plan 2.4, incrément 6) : ``research/sim_v2`` redonne **à l'octet près** ses deux
fichiers indépendants des données FTMO, ``theory_grid.csv`` (Monte-Carlo paramétrique, graine de ``params.yaml``) et
``sample_sizes.csv`` (tailles d'échantillon). Aucun téléchargement, aucune donnée FTMO lue : les autres fichiers du
cadrage en dépendent et ne sont pas reproduits ici (décision du propriétaire, 2026-12-07).

Les fichiers sont produits comme ``run_all.py`` les produit (mêmes fonctions, mêmes paramètres), avec des fins de
ligne ``\n`` : celles des fichiers versionnés.
"""

from __future__ import annotations

import hashlib
import importlib
from pathlib import Path
from typing import Any

import pytest
import yaml

SIM_V2 = Path(__file__).resolve().parents[2] / "research" / "sim_v2"
PINNED = {
    "theory_grid.csv": "520ba507dbfc25352ad6d9a9de1f924cb64a64f9503077f3215b115f2bacad44",
    "sample_sizes.csv": "b3de9c6f3cf176de4c598ca658dd28453a77a416209863e07e121cc259fa33e8",
}


@pytest.fixture
def simlib(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.syspath_prepend(str(SIM_V2))
    return (
        importlib.import_module("simlib.theory"),
        importlib.import_module("simlib.stats"),
        importlib.import_module("pandas"),
    )


def params() -> Any:
    return yaml.safe_load((SIM_V2 / "params.yaml").read_text(encoding="utf-8"))


def test_the_versioned_references_are_the_pinned_ones() -> None:
    for name, digest in PINNED.items():
        assert hashlib.sha256((SIM_V2 / "results" / name).read_bytes()).hexdigest() == digest


def test_theory_grid_is_reproduced_byte_for_byte(simlib: Any) -> None:
    theory, _, _ = simlib
    produced = theory.theory_grid(params()).to_csv(index=False, lineterminator="\n").encode()
    assert produced == (SIM_V2 / "results" / "theory_grid.csv").read_bytes()


def test_sample_sizes_are_reproduced_byte_for_byte(simlib: Any) -> None:
    _, stats, pandas = simlib
    st = params()["stats"]
    rows = []
    for alpha, label in ((st["alpha_gate"], "porte statistique"), (st["alpha_comparison"], "comparaison d'approches")):
        for sigma in st["dispersions_R"]:
            for delta in st["effect_sizes_R"]:
                n = stats.sample_size(sigma, delta, alpha, st["power"])
                rows.append(
                    {
                        "usage": label,
                        "alpha_one_sided": alpha,
                        "power": st["power"],
                        "sigma_R": sigma,
                        "delta_R": delta,
                        "n_trades": max(st["min_trades_floor"], n),
                        "n_trades_formula": n,
                    }
                )
    produced = pandas.DataFrame(rows).to_csv(index=False, lineterminator="\n").encode()
    assert produced == (SIM_V2 / "results" / "sample_sizes.csv").read_bytes()
