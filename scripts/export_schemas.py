"""Exporte le schéma JSON de chaque contrat dans schemas/ (à relancer après toute modification de contrat), et celui
de chaque réponse de l'API de lecture dans schemas/api/ (jalon 4.2 : schémas générés, jamais écrits à la main ; ils ne
sont pas des contrats du noyau et ne sont pas figés, leur évolution apparaît dans le diff)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from traderia.api.schemas import RESPONSE_MODELS
from traderia.core.contracts import DRAFT_V0, FROZEN_V1

OUT = Path(__file__).resolve().parents[1] / "schemas"
API_OUT = OUT / "api"


def render(schema: dict[str, Any]) -> str:
    return json.dumps(schema, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def api_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Schéma d'une réponse telle que l'API la sérialise (ce que l'interface reçoit)."""
    return model.model_json_schema(mode="serialization")


def write(directory: Path, schemas: dict[str, dict[str, Any]]) -> None:
    """Écrit les schémas et retire les périmés, **dans ``schemas/`` ou ``schemas/api/`` seulement** : jamais ailleurs,
    jamais dans un sous-dossier, jamais au travers d'un lien."""
    target = directory.resolve()
    if target not in {OUT.resolve(), API_OUT.resolve()}:
        raise ValueError(f"export refusé hors de schemas/ et schemas/api/ : {directory}")
    for name in schemas:
        if Path(name).name != name or not name.endswith(".schema.json"):
            raise ValueError(f"nom de schéma refusé : {name!r}")
    target.mkdir(parents=True, exist_ok=True)
    for stale in target.glob("*.schema.json"):  # non récursif : schemas/api/ n'est pas touché depuis schemas/
        if stale.name in schemas or stale.is_symlink() or stale.resolve().parent != target:
            continue
        stale.unlink()  # modèle supprimé ou renommé : son schéma ne doit pas survivre
    for name, schema in schemas.items():
        # fins de ligne LF sous Windows aussi (.gitattributes)
        (target / name).write_text(render(schema), encoding="utf-8", newline="\n")


def main() -> None:
    contracts = {f"{m.__name__}.schema.json": m.model_json_schema(mode="validation") for m in FROZEN_V1 + DRAFT_V0}
    write(OUT, contracts)
    responses = {f"{m.__name__}.schema.json": api_schema(m) for m in RESPONSE_MODELS}
    write(API_OUT, responses)
    print(f"{len(contracts)} contract schemas written to {OUT}, {len(responses)} API schemas to {API_OUT}")


if __name__ == "__main__":
    main()
