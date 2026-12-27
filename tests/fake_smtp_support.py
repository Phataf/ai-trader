"""Faux serveur de courriel sur la boucle locale (bibliothèque standard : Python n'en fournit plus depuis 3.12).

Il chiffre avec un certificat fabriqué pour l'essai, note tout ce qu'il reçoit et peut refuser, se taire ou couper à
chaque étape. ``redirect`` envoie vers lui la connexion demandée au serveur du réglage : aucun nom n'est résolu, et le
code de production garde ses deux ports fermés.
"""

from __future__ import annotations

import base64
import socket
import ssl
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Final

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HOST: Final = "mail.example.invalid"
CLOSE: Final = "close"
SILENT: Final = "silent"
OK: Final[Mapping[str, str]] = {
    "CONNECT": "220 pret",
    "STARTTLS": "220 allez",
    "AUTH": "235 ok",
    "MAIL": "250 ok",
    "RCPT": "250 ok",
    "DATA": "354 allez",
    "END": "250 accepte",
}


@dataclass(frozen=True)
class Authority:
    """Une autorité et un certificat de serveur, fabriqués pour un seul essai."""

    folder: Path
    name: str = HOST
    expired: bool = False

    def contexts(self) -> tuple[ssl.SSLContext, ssl.SSLContext]:
        """Le contexte du serveur, et celui d'un client qui fait confiance à cette seule autorité."""
        now = datetime.now().astimezone()
        root_key, leaf_key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
        root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Essai")])
        root_id = x509.SubjectKeyIdentifier.from_public_key(root_key.public_key())
        usage = {
            "digital_signature": False,
            "content_commitment": False,
            "key_encipherment": False,
            "data_encipherment": False,
            "key_agreement": False,
            "encipher_only": False,
            "decipher_only": False,
        }
        root = (
            x509.CertificateBuilder()
            .subject_name(root_name)
            .issuer_name(root_name)
            .public_key(root_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=30))
            .not_valid_after(now + timedelta(days=1))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(key_cert_sign=True, crl_sign=True, **usage), critical=True)
            .add_extension(root_id, critical=False)
            .sign(root_key, hashes.SHA256())
        )
        leaf = (
            x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, self.name)]))
            .issuer_name(root_name)
            .public_key(leaf_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(days=20))
            .not_valid_after(now + timedelta(days=-10 if self.expired else 1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(self.name)]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(root_id), critical=False)
            .sign(root_key, hashes.SHA256())
        )
        chain, trusted = self.folder / "serveur.crt", self.folder / "autorite.crt"
        pem = serialization.Encoding.PEM
        private = leaf_key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )  # clé d'un essai, dans son dossier temporaire
        chain.write_bytes(private + leaf.public_bytes(pem))
        trusted.write_bytes(root.public_bytes(pem))
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server.load_cert_chain(chain)
        return server, ssl.create_default_context(cafile=str(trusted))


@dataclass
class FakeSmtp:
    tls: ssl.SSLContext
    implicit: bool = False
    offers_tls: bool = True
    replies: Mapping[str, str] = field(default_factory=dict)
    delay: float = 0.0

    def __post_init__(self) -> None:
        self.in_clear: list[str] = []
        self.encrypted: list[str] = []
        self.logins: list[tuple[str, str]] = []
        self.messages: list[bytes] = []
        self.connections = 0
        self._stopping = threading.Event()
        self._listener = socket.create_server(("127.0.0.1", 0))
        self._listener.settimeout(0.05)
        self.port = int(self._listener.getsockname()[1])
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def __enter__(self) -> FakeSmtp:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stopping.set()
        self._thread.join(5)
        self._listener.close()
        assert not self._thread.is_alive(), "le faux serveur ne s'arrête pas"

    def _serve(self) -> None:
        while not self._stopping.is_set():
            try:
                sock, _ = self._listener.accept()
            except TimeoutError:
                continue
            self.connections += 1
            sock.settimeout(3)
            try:
                self._session(self.tls.wrap_socket(sock, server_side=True) if self.implicit else sock)
            except OSError:  # le client a refusé le certificat ou coupé : c'est l'objet de l'essai
                sock.close()

    def _answer(self, sock: socket.socket, step: str) -> bool:
        reply = self.replies.get(step, OK.get(step, "250 ok"))
        if reply == SILENT:
            self._stopping.wait(3)
            return False
        if reply == CLOSE:
            return False
        time.sleep(self.delay)
        sock.sendall(f"{reply}\r\n".encode())
        return True

    def _session(self, sock: socket.socket) -> None:
        with sock:
            if self._answer(sock, "CONNECT"):
                upgraded = self._dialogue(sock)
                if upgraded is not None:
                    with upgraded:
                        self._dialogue(upgraded)

    def _dialogue(self, sock: socket.socket) -> ssl.SSLSocket | None:
        """Un échange ligne à ligne ; rend la liaison chiffrée quand le client la demande."""
        encrypted = isinstance(sock, ssl.SSLSocket)
        seen = self.encrypted if encrypted else self.in_clear
        lines = sock.makefile("rb")
        while line := lines.readline():
            command = line.decode("latin-1").rstrip("\r\n")
            seen.append(command)
            verb = command.split(" ")[0].split(":")[0].upper()
            if verb == "EHLO":
                offer = "STARTTLS" if self.offers_tls and not encrypted else "AUTH PLAIN"
                time.sleep(self.delay)
                sock.sendall(f"250-bonjour\r\n250-{offer}\r\n250 SIZE\r\n".encode())
                continue
            if verb == "AUTH":
                _, user, password = base64.b64decode(command.split(" ")[2]).decode().split("\0")
                self.logins.append((user, password))
            going_on = self._answer(sock, verb)
            if going_on and verb == "STARTTLS":
                return self.tls.wrap_socket(sock, server_side=True)
            if going_on and verb == "DATA" and "DATA" not in self.replies:
                self.messages.append(_body(lines))
                going_on = self._answer(sock, "END")
            if not going_on:
                break
        return None


def _body(lines: BinaryIO) -> bytes:
    """Le texte reçu, sans le point ajouté par le protocole devant une ligne qui commence par un point."""
    body = b""
    while (part := lines.readline()) not in {b".\r\n", b""}:
        body += part.removeprefix(b".")
    return body


def redirect(monkeypatch: pytest.MonkeyPatch, server: FakeSmtp) -> list[tuple[str, int]]:
    """La connexion demandée arrive au faux serveur ; rend les adresses demandées."""
    asked: list[tuple[str, int]] = []
    original = socket.create_connection

    def connect(address: tuple[str, int], *args: Any, **kwargs: Any) -> socket.socket:
        asked.append(address)
        return original(("127.0.0.1", server.port), *args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", connect)
    return asked
