"""Courriel de secours, sur un faux serveur local : aucun envoi réel, aucun nom résolu, mot de passe tiré au hasard."""

from __future__ import annotations

import ast
import base64
import email
import io
import secrets
import smtplib
import socket
import ssl
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email import policy
from itertools import pairwise
from pathlib import Path

import pytest
from pydantic import SecretStr

from tests.fake_smtp_support import CLOSE, HOST, SILENT, Authority, FakeSmtp, redirect
from traderia.core.ports import FixedClock, InMemorySecretStore
from traderia.notify.delivery import DeliveryOutcome, DeliveryStatus, FailureReason
from traderia.notify.grouping import Notice
from traderia.notify.incidents import AlertJournal, Dispatcher
from traderia.notify.mail import (
    PASSWORD_SECRET,
    REFUSED_PASSWORD_SECONDS,
    MailChannel,
    MailSettings,
    secure_context,
)
from traderia.notify.telegram import NotifierConfigurationError
from traderia.observability.logging import SecretScrubber, configure_logging

pytestmark = pytest.mark.unit

START = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
SENDER, RECIPIENT = "poste@example.invalid", "proprietaire@example.invalid"
TEXT = "Arrêt d'urgence demandé à 09:00 UTC.\n.Une ligne qui commence par un point."
SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"
SENT = DeliveryOutcome(DeliveryStatus.SENT, 1, None)


def fake_password() -> str:
    return secrets.token_urlsafe(16)


def channel(
    trusted: ssl.SSLContext | None,
    *,
    port: int = 587,
    password: SecretStr | None = None,  # jamais montré par un essai rouge, même avec ses arguments
    monotonic: Callable[[], float] = time.monotonic,
    scrubber: SecretScrubber | None = None,
    exchange: float = 2.0,
    total: float = 5.0,
) -> MailChannel:
    return MailChannel(
        MailSettings(HOST, port, SENDER, RECIPIENT),
        InMemorySecretStore({PASSWORD_SECRET: password.get_secret_value() if password else fake_password()}),
        clock=FixedClock(START),
        monotonic=monotonic,
        context=trusted,
        scrubber=scrubber,
        exchange_seconds=exchange,
        total_seconds=total,
    )


def send(one: MailChannel, text: str = TEXT, *, key: str = "m-1") -> DeliveryOutcome:
    return one.send(text, at=time.monotonic(), key=key)


# --- C1 : le texte arrive, chiffré ------------------------------------------------------------------------------------


@pytest.mark.parametrize("port", [587, 465])
def test_the_text_arrives_unchanged_and_encrypted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, port: int) -> None:
    tls, trusted = Authority(tmp_path).contexts()
    password = fake_password()
    with FakeSmtp(tls, implicit=port == 465) as server:
        asked = redirect(monkeypatch, server)
        one = channel(trusted, port=port, password=SecretStr(password))
        outcome = send(one)
    assert outcome == SENT and asked == [(HOST, port)]
    logged = server.logins == [(SENDER, password)]  # un booléen : un essai rouge ne montre pas le mot de passe
    assert logged
    message = email.message_from_bytes(server.messages[0], policy=policy.default)
    assert message.get_content().replace("\r\n", "\n").rstrip("\n") == TEXT
    assert (message["Subject"], message["From"], message["To"]) == ("Trader IA : alerte", SENDER, RECIPIENT)
    assert message.get_content_type() == "text/plain"
    said = {line.split(" ")[0].upper() for line in server.in_clear}  # le premier mot seul, jamais la ligne
    assert said == ({"EHLO", "STARTTLS"} if port == 587 else set())


# --- C2, C3 : jamais sans chiffrement vérifié -------------------------------------------------------------------------


def test_a_server_without_encryption_receives_neither_password_nor_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tls, trusted = Authority(tmp_path).contexts()
    with FakeSmtp(tls, offers_tls=False) as server:
        redirect(monkeypatch, server)
        assert send(channel(trusted)).status is DeliveryStatus.FAILED
    assert server.connections == 1
    assert (len(server.logins), len(server.messages), len(server.encrypted)) == (0, 0, 0)
    assert {line.split(" ")[0].upper() for line in server.in_clear} == {"EHLO"}


@pytest.mark.parametrize("port", [587, 465])
@pytest.mark.parametrize("fault", ["unknown", "expired", "other-name"])
def test_a_certificate_that_does_not_hold_stops_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, port: int, fault: str
) -> None:
    name = "autre.example.invalid" if fault == "other-name" else HOST
    tls, trusted = Authority(tmp_path, name=name, expired=fault == "expired").contexts()
    with FakeSmtp(tls, implicit=port == 465) as server:
        redirect(monkeypatch, server)
        outcome = send(channel(None if fault == "unknown" else trusted, port=port))
    assert outcome == DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.TRANSPORT)
    assert (server.connections, len(server.logins), len(server.messages)) == (1, 0, 0)


def test_the_default_context_checks_the_certificate_and_the_name() -> None:
    context = secure_context()
    assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname
    assert context.minimum_version >= ssl.TLSVersion.TLSv1_2


# --- C4, C5, C6, C7 : les pannes --------------------------------------------------------------------------------------


@pytest.mark.parametrize(("reply", "wait"), [("535 non", REFUSED_PASSWORD_SECONDS), ("454 plus tard", None)])
def test_only_a_refused_password_waits_one_hour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str, wait: int | None
) -> None:
    tls, trusted = Authority(tmp_path).contexts()
    with FakeSmtp(tls, replies={"AUTH": reply}) as server:
        redirect(monkeypatch, server)
        assert send(channel(trusted)) == DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.REJECTED, wait)
    assert len(server.logins) == 1 and server.messages == []


@pytest.mark.parametrize("step", ["CONNECT", "STARTTLS", "AUTH", "MAIL", "RCPT", "DATA", "END"])
@pytest.mark.parametrize("reply", ["451 plus tard", "550 non", CLOSE])
def test_a_failure_at_any_step_is_described_and_never_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str, reply: str
) -> None:
    tls, trusted = Authority(tmp_path).contexts()
    with FakeSmtp(tls, replies={step: reply}) as server:
        redirect(monkeypatch, server)
        outcome = send(channel(trusted))
    assert outcome.status is DeliveryStatus.FAILED and outcome.delivered_chats == 0
    assert outcome.reason is (FailureReason.TRANSPORT if reply == CLOSE else FailureReason.REJECTED)


@pytest.mark.parametrize("reply", ["235 ok", "535 non"])
def test_the_connection_is_closed_once_whatever_the_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    """Une liaison laissée ouverte à chaque échec ferait refuser les suivantes par la boîte d'envoi."""
    tls, trusted = Authority(tmp_path).contexts()
    closed: list[bool] = []
    original = smtplib.SMTP.close

    def close(self: smtplib.SMTP) -> None:
        closed.append(self.sock is not None)
        original(self)

    monkeypatch.setattr(smtplib.SMTP, "close", close)
    with FakeSmtp(tls, replies={"AUTH": reply}) as server:
        redirect(monkeypatch, server)
        send(channel(trusted))
    assert closed == [True]


@pytest.mark.parametrize("step", ["CONNECT", "AUTH", "END"])
def test_a_silent_server_is_a_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    tls, trusted = Authority(tmp_path).contexts()
    with FakeSmtp(tls, replies={step: SILENT}) as server:
        redirect(monkeypatch, server)
        outcome = send(channel(trusted, exchange=0.3))
    assert outcome == DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.TIMEOUT)


def test_no_connection_at_all_is_described(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreachable(*_: object, **__: object) -> socket.socket:
        raise socket.gaierror("nom introuvable")

    monkeypatch.setattr(socket, "create_connection", unreachable)
    assert send(channel(None)) == DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.TRANSPORT)


def test_an_unknown_outcome_is_sent_again_under_the_same_identifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tls, trusted = Authority(tmp_path).contexts()
    with FakeSmtp(tls, replies={"END": CLOSE}) as server:
        redirect(monkeypatch, server)
        one = channel(trusted)
        assert send(one).status is DeliveryStatus.FAILED
        server.replies = {}
        assert send(one) == SENT
        assert send(one, "Autre texte") == SENT
    first, again, other = (email.message_from_bytes(m)["Message-ID"] for m in server.messages)
    assert first == again != other


def test_two_alerts_with_the_same_text_have_their_own_identifier(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tls, trusted = Authority(tmp_path).contexts()
    with FakeSmtp(tls) as server:
        redirect(monkeypatch, server)
        one = channel(trusted)
        assert [send(one), send(one, key="m-2")] == [SENT, SENT]
    first, second = (email.message_from_bytes(m)["Message-ID"] for m in server.messages)
    assert first != second  # sinon une messagerie pourrait n'en montrer qu'une


def test_a_slow_server_never_holds_the_sender_beyond_the_total(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tls, trusted = Authority(tmp_path).contexts()
    with FakeSmtp(tls, delay=0.25) as server:
        redirect(monkeypatch, server)
        started = time.monotonic()
        outcome = send(channel(trusted, exchange=0.5, total=0.6))
        spent = time.monotonic() - started
    assert outcome == DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.TIMEOUT)
    assert spent < 3 and server.messages == []


# --- C8, C9 : ce qui ne sort pas --------------------------------------------------------------------------------------


@pytest.mark.parametrize("reply", ["250 ok", "535 refus de poste@example.invalid"])
def test_nothing_private_reaches_the_journal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reply: str) -> None:
    tls, trusted = Authority(tmp_path).contexts()
    password, stream = fake_password(), io.StringIO()
    scrubber = SecretScrubber()
    configure_logging(service="essai", stream=stream, scrubber=scrubber)
    with FakeSmtp(tls, replies={"AUTH": reply.replace("250", "235")}) as server:
        redirect(monkeypatch, server)
        one = channel(trusted, password=SecretStr(password), scrubber=scrubber)
        send(one)
    written = stream.getvalue() + repr(one) + str(one) + repr(MailSettings(HOST, 587, SENDER, RECIPIENT))
    told = "notify.mail" in written
    assert told
    coded = base64.b64encode(f"\0{SENDER}\0{password}".encode()).decode()
    private = (password, coded, SENDER, RECIPIENT, HOST, "Arrêt d'urgence", "refus de")
    shown = [rank for rank, value in enumerate(private) if value in written]
    assert shown == []  # le rang, jamais la valeur
    masked = scrubber.scrub(f"{password} {coded}")
    hidden = password not in masked and coded not in masked
    assert hidden


def test_the_name_of_this_computer_is_never_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tls, trusted = Authority(tmp_path).contexts()
    monkeypatch.setattr(socket, "getfqdn", lambda *_: "nom-du-poste")
    monkeypatch.setattr(socket, "gethostname", lambda: "nom-du-poste")
    with FakeSmtp(tls) as server:
        redirect(monkeypatch, server)
        assert send(channel(trusted)) == SENT
    received = "\n".join((*server.in_clear, *server.encrypted)).encode() + server.messages[0]
    assert b"nom-du-poste" not in received
    assert [line for line in server.encrypted if line.upper().startswith("EHLO")] == ["ehlo [127.0.0.1]"]


# --- C10 : réglage refusé au démarrage --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("host", "port", "sender", "recipient"),
    [
        (HOST, 25, SENDER, RECIPIENT),
        (HOST, 2525, SENDER, RECIPIENT),
        ("", 587, SENDER, RECIPIENT),
        ("mail.example.invalid\r\nX", 587, SENDER, RECIPIENT),
        (HOST, 587, "", RECIPIENT),
        (HOST, 587, f"{SENDER}\r\nBcc: autre@example.invalid", RECIPIENT),
        (HOST, 587, SENDER, f"{RECIPIENT},autre@example.invalid"),
        (HOST, 587, SENDER, f"{RECIPIENT}\n"),
    ],
    ids=["port-25", "port-other", "no-host", "host-crlf", "no-sender", "sender-crlf", "two-recipients", "recipient-lf"],
)
def test_a_wrong_setting_is_refused_without_being_repeated(host: str, port: int, sender: str, recipient: str) -> None:
    with pytest.raises(NotifierConfigurationError) as refused:
        MailSettings(host, port, sender, recipient)
    assert "example.invalid" not in str(refused.value)


@pytest.mark.parametrize("stored", [None, "", "court", "avec\nretour-a-la-ligne", "accentué-assez-long"])
def test_a_missing_or_wrong_password_is_refused_without_being_repeated(stored: str | None) -> None:
    store = InMemorySecretStore({} if stored is None else {PASSWORD_SECRET: stored})
    settings = MailSettings(HOST, 587, SENDER, RECIPIENT)
    with pytest.raises(NotifierConfigurationError, match=PASSWORD_SECRET) as refused:
        MailChannel(settings, store, clock=FixedClock(START), monotonic=time.monotonic)
    repeated = bool(stored) and str(stored) in str(refused.value)
    assert not repeated


# --- C11, C12 : dans l'envoi des alertes ------------------------------------------------------------------------------


class DeadTelegram:
    def __init__(self) -> None:
        self.calls = 0

    def send(self, text: str, *, at: float, key: str) -> DeliveryOutcome:
        self.calls += 1
        return DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.TRANSPORT)


class ByHand:
    """Une horloge qui n'avance qu'à la main, seule lue par l'envoi. Le délai de chaque échange, lui, reste réel."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_the_mail_takes_over_and_one_mail_gathers_what_waits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tls, trusted = Authority(tmp_path).contexts()
    journal, telegram, ticks = AlertJournal(tmp_path / "alertes.jsonl"), DeadTelegram(), ByHand()
    with FakeSmtp(tls) as server:
        redirect(monkeypatch, server)
        dispatcher = Dispatcher(
            journal,
            telegram=telegram,
            email=channel(trusted, monotonic=ticks),
            clock=FixedClock(START),
            monotonic=ticks,
        )
        for number in range(20):
            journal.open(Notice(kind=f"essai:{number}", text=f"Incident {number:02d}.", urgent=False))
        mailed: list[float] = []
        for _ in range(400):  # un tour par seconde
            ticks.now += 1
            dispatcher.run_once()
            mailed += [ticks.now] * (len(server.messages) - len(mailed))
    assert mailed[0] <= 121
    assert all(later - sooner >= 120 for sooner, later in pairwise(mailed))
    received = b"".join(server.messages).decode()
    assert [n for n in range(20) if f"Incident {n:02d}." not in received] == []
    assert telegram.calls > 1  # Telegram continue ses essais
    assert len(journal.waiting()) == 20  # le courriel ne clôt rien


# --- C13 : éteint -----------------------------------------------------------------------------------------------------


def test_no_program_builds_this_channel() -> None:
    users = []
    for path in SRC.rglob("*.py"):
        if path.name == "mail.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import | ast.ImportFrom) else []
            module = node.module or "" if isinstance(node, ast.ImportFrom) else ""
            if "smtplib" in {module, *names} or module.endswith("mail") or "MailChannel" in names or "mail" in names:
                users.append(path.name)
    assert users == []
