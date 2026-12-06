"""Télécharge les données de prix utilisées par les simulations et vérifie leurs empreintes SHA-256.

Usage : python fetch_data.py --data-dir data

Les fichiers viennent d'un dépôt public (export d'un terminal MT5 connecté à un serveur FTMO).
Ce sont des données historiques externes : elles ne proviennent pas de XM.
Si une empreinte diffère, les données publiées ont changé et les résultats ne sont plus comparables.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=str(HERE / "data"))
    args = ap.parse_args()
    params = yaml.safe_load((HERE / "params.yaml").read_text(encoding="utf-8"))
    base = params["data"]["raw_base_url"]
    expected = dict(
        reversed(line.split()) for line in (HERE / "CHECKSUMS.sha256").read_text().splitlines() if line.strip()
    )
    out = Path(args.data_dir)
    out.mkdir(parents=True, exist_ok=True)
    ok = True
    for name in params["data"]["files"]:
        dest = out / name
        if not dest.exists():
            print(f"téléchargement de {name}...", flush=True)
            urllib.request.urlretrieve(base + name, dest)  # noqa: S310 (URL fixe en configuration)
        digest = hashlib.sha256(dest.read_bytes()).hexdigest()
        status = "ok" if digest == expected.get(name) else "EMPREINTE DIFFÉRENTE"
        ok &= status == "ok"
        print(f"{name}: {status}")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
