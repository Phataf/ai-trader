"""Réglage local des notifications : il porte les adresses de courriel du propriétaire, et le dépôt est public.

Seul l'exemple, sans adresse, est versionné. ``--no-index`` : la règle est jugée même pour un fichier déjà suivi.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = "config/demo/notify.example.yaml"


def ignored(relative: str) -> bool:
    git = shutil.which("git")
    if git is None or not (ROOT / ".git").exists():
        pytest.skip("git indisponible")
    done = subprocess.run(  # noqa: S603 - git du système, chemin constant
        [git, "check-ignore", "-q", "--no-index", relative], cwd=ROOT, check=False
    )
    assert done.returncode in {0, 1}, relative  # 128 : git n'a pas répondu, ce n'est pas « non ignoré »
    return done.returncode == 0


@pytest.mark.parametrize("name", ["notify.yaml", "notify.yml", "notify.local.yaml", "notify-copie.yaml"])
def test_a_filled_notification_setting_never_enters_the_repository(name: str) -> None:
    assert ignored(f"config/demo/{name}")


def test_the_example_stays_in_the_repository_without_any_address() -> None:
    assert not ignored(EXAMPLE)
    text = (ROOT / EXAMPLE).read_text(encoding="utf-8")
    email = yaml.safe_load(text)["notify"]["email"]
    assert (email["smtp_host"], email["from_address"], email["to_address"]) == ("", "", "")
    assert "@" not in text


def test_the_rule_is_written_even_where_git_is_absent() -> None:
    rules = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert rules.index("config/demo/notify*.y*ml") < rules.index(f"!{EXAMPLE}")
