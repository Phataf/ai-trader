"""Le contrôle d'entrée (``EntryGate``) branché dans le banc du chemin de contrôle (jalon 1.7.2, ADR 0027).

Le banc ``tests.control_path_support`` passe chaque entrée par un vrai ``EntryGate`` : fichiers du gardien dans un
dossier du banc, configuration écrite comme le ferait le connecteur, numéro magique du gardien distinct de ceux des
stratégies, livre des issues inconnues. Le gardien y est joué par ``tests.guardian_support.FileGuardian``.

**Limite.** Tant qu'il est « vivant », le gardien simulé publie son état juste avant chaque lecture du contrôle : cela
tient lieu de « le gardien a écrit dans la dernière seconde ». Rien ici ne prouve le comportement du vrai gardien MQL5.

Ce qui est prouvé, sur le banc :

- une entrée est refusée sans fichier d'état du gardien, avec un état périmé, avec une configuration appliquée qui n'est
  pas celle du mandat en vigueur, et sans numéro magique du gardien connu et distinct ;
- une entrée est refusée sous verrou du gardien et sous arrêt d'urgence ;
- une sortie passe toujours : sous verrou du gardien, sous arrêt d'urgence, et gardien silencieux.

Un refus d'entrée a lieu avant toute préparation : rien n'est préparé ni transmis au courtier.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path as Folder

import pytest

from tests.control_path_support import GUARDIAN_MAGIC, MAGIC, Path
from tests.fake_broker_support import LOGIN
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel
from traderia.mt5.guardian_bridge import STATUS_MAX_AGE, GuardianFiles, guardian_config, write_config

pytestmark = pytest.mark.unit

LOCK = KillSwitchLevel.CLOSE_ALL_AND_LOCK


def refused(path: Path) -> str:
    """Tente une entrée jugée et signée ; elle doit être annulée avant toute préparation. Rend le motif."""
    command = path.enter()
    reading = path.journal.moves[command.command_id]
    assert reading.status is CommandStatus.CANCELLED, reading
    assert path.requests == []
    assert path.broker.positions() == ()
    return reading.reason


def test_a_healthy_guardian_lets_the_entry_through() -> None:
    path = Path()
    command = path.enter()
    assert path.journal.status(command.command_id) is CommandStatus.FILLED
    assert len(path.broker.positions()) == 1
    assert path.guardian_files.status_path.is_file()  # l'entrée a bien lu un état du gardien


def test_without_a_guardian_status_file_the_entry_is_refused() -> None:
    path = Path()
    path.guardian_alive = False  # le gardien n'a jamais écrit
    assert not path.guardian_files.status_path.exists()
    assert "état du gardien absent" in refused(path)


def test_with_a_stale_guardian_status_the_entry_is_refused() -> None:
    path = Path()
    path.guardian.publish_status()
    path.guardian_alive = False
    path.quote("2000.00", after=STATUS_MAX_AGE.total_seconds() + 1)
    assert "gardien silencieux" in refused(path)


def test_a_guardian_applying_another_configuration_refuses_the_entry(tmp_path: Folder) -> None:
    """Le mandat a changé : le connecteur attend la configuration du nouveau, le gardien applique encore l'ancienne."""
    path = Path()
    newer = guardian_config(
        path.settings.mandate,
        login=LOGIN,
        envelope_sha256="c" * 64,  # l'enveloppe d'un autre mandat signé
        managed_magics=(MAGIC,),
        now=path.clock.now(),
    )
    path.expected_guardian_config = write_config(GuardianFiles(tmp_path, LOGIN), newer)
    assert path.expected_guardian_config != path.guardian.publish_status().config_sha256
    assert "configuration appliquée différente de celle du mandat en vigueur" in refused(path)


def test_without_a_mandate_configuration_the_entry_is_refused() -> None:
    path = Path()
    path.expected_guardian_config = None
    assert "aucune configuration du gardien liée au mandat en vigueur" in refused(path)


@pytest.mark.parametrize(
    ("magic", "reason"),
    [
        (None, "numéro magique du gardien inconnu"),
        (0, "numéro magique du gardien inconnu"),  # celui des ordres passés à la main
        (MAGIC, "numéro magique du gardien confondu avec celui d'une stratégie"),
    ],
    ids=["absent", "zero", "a-strategy-magic"],
)
def test_without_a_known_and_distinct_guardian_magic_the_entry_is_refused(magic: int | None, reason: str) -> None:
    path = Path()
    path.guardian_magic = magic
    assert reason in refused(path)


def test_the_bench_guardian_magic_is_known_and_distinct() -> None:
    assert GUARDIAN_MAGIC and GUARDIAN_MAGIC != MAGIC
    assert Path().guardian_magic == GUARDIAN_MAGIC


def guardian_lock(path: Path) -> None:
    path.guardian.set_lock("marge")


def kill_switch(path: Path) -> None:
    path.kill_level = LOCK


def guardian_silent(path: Path) -> None:
    path.guardian_alive = False
    path.quote("2000.00", after=STATUS_MAX_AGE.total_seconds() + 1)


@pytest.mark.parametrize(
    ("trouble", "reason"),
    [
        (guardian_lock, "verrou actif côté gardien : CLOSE_ALL_AND_LOCK"),
        (kill_switch, "arrêt d'urgence : CLOSE_ALL_AND_LOCK"),
    ],
    ids=["guardian-lock", "kill-switch"],
)
def test_under_a_lock_or_the_kill_switch_the_entry_is_refused(trouble: Callable[[Path], None], reason: str) -> None:
    path = Path()
    trouble(path)
    assert reason in refused(path)


@pytest.mark.parametrize(
    "trouble", [guardian_lock, kill_switch, guardian_silent], ids=["guardian-lock", "kill-switch", "guardian-silent"]
)
def test_an_exit_always_passes(trouble: Callable[[Path], None]) -> None:
    path = Path()
    path.enter()
    (held,) = path.broker.positions()
    trouble(path)
    assert path.dispatcher().dispatch(path.closing(held)) is CommandStatus.FILLED
    assert path.broker.positions() == ()


def test_the_guardian_status_carries_the_fingerprint_of_the_configuration_it_applies() -> None:
    path = Path()
    status = path.guardian.publish_status()
    assert status.login == LOGIN
    assert status.config_sha256 == path.expected_guardian_config
    assert status.lock_state is KillSwitchLevel.NONE
    path.guardian.set_lock("marge")
    assert path.guardian.publish_status().lock_state is LOCK
