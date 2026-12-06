"""Exporte le schéma JSON de chaque contrat dans schemas/ (à relancer après toute modification de contrat)."""

from __future__ import annotations

import json
from pathlib import Path

from traderia.core.contracts import DRAFT_V0, FROZEN_V1

OUT = Path(__file__).resolve().parents[1] / "schemas"


def main() -> None:
    OUT.mkdir(exist_ok=True)
    for model in FROZEN_V1 + DRAFT_V0:
        schema = model.model_json_schema(mode="validation")
        (OUT / f"{model.__name__}.schema.json").write_text(
            json.dumps(schema, indent=2, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8"
        )
    print(f"{len(FROZEN_V1) + len(DRAFT_V0)} schémas écrits dans {OUT}")


if __name__ == "__main__":
    main()
