"""Ce que le poste dit hors du terminal, pour le mode observation du compte A (texte n° 2) : lecture seule.

Une lecture en échec lève toujours : elle n'est jamais prise pour « aucun port ouvert » ni « aucun terminal ».
"""

from __future__ import annotations

import errno
import socket
import sys
from pathlib import Path, PureWindowsPath

import pytest

from traderia.mt5 import host
from traderia.mt5.host import (
    INTERNAL_SERVER_PORTS,
    HostUnreadableError,
    LocalMachine,
    port_listening,
    process_images,
)

pytestmark = pytest.mark.unit

A = "C:\\TraderIA\\terminals\\xm-demo-a\\terminal64.exe"


def _fails() -> tuple[str, ...]:
    raise HostUnreadableError("illisible")


def _unreadable(port: int) -> bool:
    raise HostUnreadableError(f"port {port} illisible")


# --- ports des serveurs internes de MetaTrader ----------------------------------------------------------------------


def test_the_probed_ports_are_those_of_the_text() -> None:
    assert INTERNAL_SERVER_PORTS == (22345, 22346)


def test_each_internal_port_is_probed_and_only_the_listening_ones_are_reported() -> None:
    probed: list[int] = []

    def probe(port: int) -> bool:
        probed.append(port)
        return port == 22346

    assert LocalMachine(probe=probe, images=lambda: ()).open_ports() == (22346,)
    assert probed == [22345, 22346]
    assert LocalMachine(probe=lambda _: False, images=lambda: ()).open_ports() == ()


def test_an_unreadable_port_is_never_a_closed_one() -> None:
    with pytest.raises(HostUnreadableError):
        LocalMachine(probe=_unreadable, images=lambda: ()).open_ports()


def test_a_listening_local_port_is_seen() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        assert port_listening(server.getsockname()[1]) is True


def test_a_closed_local_port_is_seen_closed() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    assert port_listening(port) is False


@pytest.mark.parametrize("code", [errno.ETIMEDOUT, errno.EHOSTUNREACH, errno.EACCES, 10035, 10060])
def test_any_other_answer_than_listening_or_refused_is_unreadable(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    monkeypatch.setattr(socket.socket, "connect_ex", lambda self, address: code)
    with pytest.raises(HostUnreadableError, match="22345"):
        port_listening(22345)


@pytest.mark.parametrize("code", [errno.EAGAIN, errno.EWOULDBLOCK, errno.ETIMEDOUT, 10035, 10060])
def test_a_timeout_is_a_refusal_never_a_closed_port(monkeypatch: pytest.MonkeyPatch, code: int) -> None:
    """Délai dépassé : le port est illisible, donc l'observation refuse ; il n'est jamais déclaré fermé."""
    monkeypatch.setattr(socket.socket, "connect_ex", lambda self, address: code)
    machine = LocalMachine(images=lambda: (A,))
    with pytest.raises(HostUnreadableError):
        machine.open_ports()


def test_a_raised_timeout_is_a_refusal_never_a_closed_port(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(self: socket.socket, address: object) -> int:
        raise TimeoutError

    monkeypatch.setattr(socket.socket, "connect_ex", slow)
    with pytest.raises(HostUnreadableError):
        LocalMachine(images=lambda: (A,)).open_ports()


def test_a_failing_socket_is_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(self: socket.socket, address: object) -> int:
        raise OSError("refusé par le système")

    monkeypatch.setattr(socket.socket, "connect_ex", broken)
    with pytest.raises(HostUnreadableError) as unreadable:
        port_listening(22346)
    assert unreadable.value.__cause__ is None and "système" not in str(unreadable.value)


def test_only_the_loopback_address_is_probed(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[object] = []

    def connect_ex(self: socket.socket, address: object) -> int:
        seen.append((address, self.gettimeout()))
        return 0

    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    assert port_listening(22345, timeout_seconds=1.5)
    assert seen == [(("127.0.0.1", 22345), 1.5)]


# --- terminaux en marche ----------------------------------------------------------------------------------------------


def test_only_metatrader_terminals_are_reported_with_their_full_path() -> None:
    images = (
        A,
        "C:\\Program Files\\MetaTrader 5\\TERMINAL64.EXE",
        "C:\\Windows\\explorer.exe",
        "C:\\x\\terminal64.exe.bak",
        "C:\\x\\terminal.exe",
        "C:\\terminal64.exe\\other.exe",
        "C:\\x\\metaeditor64.exe",
        "C:\\x\\myterminal64.exe",
    )
    machine = LocalMachine(probe=lambda _: False, images=lambda: images)
    assert machine.running_terminals() == (A, "C:\\Program Files\\MetaTrader 5\\TERMINAL64.EXE")


def test_no_terminal_running_is_an_empty_list() -> None:
    assert LocalMachine(probe=lambda _: False, images=lambda: ("C:\\Windows\\explorer.exe",)).running_terminals() == ()


def test_unreadable_processes_are_never_an_empty_list() -> None:
    with pytest.raises(HostUnreadableError):
        LocalMachine(probe=lambda _: False, images=_fails).running_terminals()


def test_processes_are_read_on_windows_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(HostUnreadableError, match="Windows"):
        process_images()


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="énumération des processus par l'API Windows")
def test_the_running_processes_include_this_interpreter() -> None:
    images = process_images()
    assert images and all(PureWindowsPath(image).is_absolute() for image in images)
    assert any(PureWindowsPath(image).name.lower().startswith("python") for image in images)


# --- lecture seule ----------------------------------------------------------------------------------------------------


def test_the_host_is_only_read() -> None:
    """Aucune commande externe, aucun processus terminé ni ouvert pour autre chose qu'une requête limitée."""
    source = Path(host.__file__).read_text("utf-8")
    for forbidden in (
        "subprocess",
        "os.system",
        "TerminateProcess",
        "PROCESS_ALL_ACCESS",
        "PROCESS_VM",
        "WriteProcess",
    ):
        assert forbidden not in source
    assert "MetaTrader5" not in source and "traderia.vault" not in source
