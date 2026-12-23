"""Journaux structurés JSON avec filtre de masquage (jalon 1.1, ADR 0018).

Le filtre s'applique à tout événement, à toute profondeur, après la mise en forme des exceptions :

- clés sensibles (mot de passe, jeton, clé d'API, clé privée, cookie, autorisation, phrase secrète…) : valeur
  remplacée par ``****`` ;
- ``SecretValue`` : toujours ``****`` ; octets : longueur seule ;
- formats reconnus dans le texte libre (jetons GitHub, clés AWS, ``Bearer …``, blocs de clé privée, clés d'API
  préfixées) : remplacés par ``[REDACTED:<type>]`` ;
- secrets enregistrés (``SecretScrubber.register``, par exemple à la lecture du coffre-fort) : effacés partout où ils
  apparaissent, y compris dans un message d'erreur du courtier ;
- requête MT5 complète (``mt5_request``) : seule la liste des champs est conservée ; contenu d'abonnement ou de source
  (``subscription_content``, ``source_content``, ``raw_content``) : empreinte et longueur seulement.

Le filtre ne dépend d'aucun service externe ni d'aucun modèle d'IA.
"""

from __future__ import annotations

import hashlib
import logging
import re
import sys
import threading
from collections.abc import Iterable, Mapping, MutableMapping
from typing import Any, Final, TextIO

import structlog

from traderia.core.ports import SecretValue

MASK: Final = "****"
MIN_REGISTERED_SECRET: Final = 6

_SENSITIVE_SEGMENTS: Final = frozenset(
    {
        "password",
        "passwd",
        "pwd",
        "passphrase",
        "secret",
        "token",
        "apikey",
        "authorization",
        "auth",
        "cookie",
        "credential",
        "credentials",
        "otp",
        "mfa",
        "pin",
        "privatekey",
        "signature",
    }
)
_SENSITIVE_COMPOUNDS: Final = ("api_key", "private_key", "secret_key", "access_key", "hmac_key", "session_id")
_HASHED_CONTENT_KEYS: Final = frozenset({"subscription_content", "source_content", "raw_content"})
_MT5_REQUEST_KEYS: Final = frozenset({"mt5_request"})

_PATTERNS: Final = (
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)", re.S)),
    ("github-token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_[A-Za-z0-9_]{20,}\b")),
    ("aws-key", re.compile(r"\b(?:AKIA|ASIA|ABIA|ACCA)[A-Z2-7]{16}\b")),
    ("bearer", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}")),
    ("api-key", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}\b")),
    ("slack-token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    if any(c in lowered for c in _SENSITIVE_COMPOUNDS):
        return True
    segments = re.split(r"[_\-.\s]+", lowered)
    return any(seg in _SENSITIVE_SEGMENTS for seg in segments) or lowered.replace("_", "") in _SENSITIVE_SEGMENTS


class SecretScrubber:
    """Liste des valeurs secrètes connues du processus, effacées de tout texte journalisé."""

    def __init__(self) -> None:
        self._values: tuple[str, ...] = ()  # du plus long au plus court ; remplacé, jamais modifié
        self._lock = threading.RLock()

    def register(self, value: SecretValue | str | bytes) -> None:
        raw = value.reveal() if isinstance(value, SecretValue) else value
        text = raw.decode("utf-8", "ignore") if isinstance(raw, bytes) else raw
        if len(text) < MIN_REGISTERED_SECRET:
            raise ValueError("secret trop court pour être filtré sans masquer des textes ordinaires")
        with self._lock:
            self._values = tuple(sorted({*self._values, text}, key=len, reverse=True))

    def scrub(self, text: str) -> str:
        for v in self._values:  # sans verrou : une écriture peut survenir au milieu d'une autre
            if v in text:
                text = text.replace(v, "[REDACTED:registered]")
        return text


def scrub_text(text: str, scrubber: SecretScrubber | None = None) -> str:
    """Masque dans un texte libre les motifs de secrets connus et les secrets enregistrés (traces, rapports)."""
    for kind, pattern in _PATTERNS:
        text = pattern.sub(f"[REDACTED:{kind}]", text)
    return scrubber.scrub(text) if scrubber is not None else text


_scrub_text = scrub_text


def redact_value(key: str, value: Any, scrubber: SecretScrubber | None = None) -> Any:  # noqa: PLR0911
    """Valeur journalisable pour ``key`` (récursif)."""
    if isinstance(value, SecretValue):
        return MASK
    if _is_sensitive_key(key) and value is not None and not isinstance(value, bool | int):
        return MASK
    if key in _MT5_REQUEST_KEYS and isinstance(value, Mapping):
        return {"redacted": "mt5_request", "fields": sorted(str(k) for k in value)}
    if key in _HASHED_CONTENT_KEYS and isinstance(value, str | bytes):
        data = value.encode("utf-8") if isinstance(value, str) else value
        return {"redacted": key, "sha256": hashlib.sha256(data).hexdigest(), "length": len(value)}
    if isinstance(value, bytes | bytearray):
        return f"<bytes:{len(value)}>"
    if isinstance(value, str):
        return _scrub_text(value, scrubber)
    if isinstance(value, Mapping):
        return {str(k): redact_value(str(k), v, scrubber) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [redact_value(key, v, scrubber) for v in value]
    return value


class _RedactProcessor:
    def __init__(self, scrubber: SecretScrubber | None) -> None:
        self._scrubber = scrubber

    def __call__(self, _logger: object, _name: str, event: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
        return {k: redact_value(k, v, self._scrubber) for k, v in event.items()}


def configure_logging(
    *,
    stream: TextIO | None = None,
    level: str = "INFO",
    service: str,
    scrubber: SecretScrubber | None = None,
    extra_processors: Iterable[structlog.types.Processor] = (),
) -> SecretScrubber:
    """Configure structlog en JSON pour un service. Renvoie le filtre de secrets à alimenter par le coffre-fort."""
    scrubber = scrubber if scrubber is not None else SecretScrubber()
    structlog.reset_defaults()
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            *extra_processors,
            structlog.processors.format_exc_info,
            _RedactProcessor(scrubber),
            structlog.processors.JSONRenderer(sort_keys=True),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelNamesMapping()[level.upper()]),
        logger_factory=structlog.PrintLoggerFactory(file=stream if stream is not None else sys.stderr),
        cache_logger_on_first_use=False,
    )
    structlog.contextvars.clear_contextvars()
    structlog.contextvars.bind_contextvars(service=service)
    return scrubber


def get_logger(name: str) -> structlog.stdlib.BoundLogger:
    logger: structlog.stdlib.BoundLogger = structlog.get_logger(name)
    return logger
