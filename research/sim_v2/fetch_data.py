"""Vérifie les empreintes SHA-256 d'une copie locale des données de prix du cadrage. Ne télécharge plus rien.

Usage : python fetch_data.py --data-dir data

Les fichiers venaient d'un dépôt public (export d'un terminal MT5 connecté à un serveur FTMO). Ce sont des données
historiques externes : elles ne proviennent pas de XM.

**Source abandonnée** (décision du propriétaire du 2026-12-07) : les droits sur ces données ne sont pas établis et les
conditions de FTMO (clauses 5.2, 9.1, 9.3, 9.4.3, 9.4.5) excluent leur copie. Le téléchargement est retiré ; l'adresse
reste dans ``params.yaml`` pour la traçabilité seulement. Voir ``docs/lab/donnees.md`` §5.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
ABANDONED = (
    "source FTMO abandonnée (décision du propriétaire du 2026-12-07) : aucun téléchargement ; "
    "voir docs/lab/donnees.md §5"
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=str(HERE / "data"))
    args = ap.parse_args()
    params = yaml.safe_load((HERE / "params.yaml").read_text(encoding="utf-8"))
    expected = dict(
        reversed(line.split()) for line in (HERE / "CHECKSUMS.sha256").read_text().splitlines() if line.strip()
    )
    out = Path(args.data_dir)
    missing = [name for name in params["data"]["files"] if not (out / name).exists()]
    if missing:
        print(f"{ABANDONED}. Fichiers absents : {', '.join(missing)}", file=sys.stderr)
        sys.exit(2)
    ok = True
    for name in params["data"]["files"]:
        digest = hashlib.sha256((out / name).read_bytes()).hexdigest()
        status = "ok" if digest == expected.get(name) else "EMPREINTE DIFFÉRENTE"
        ok &= status == "ok"
        print(f"{name}: {status}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
