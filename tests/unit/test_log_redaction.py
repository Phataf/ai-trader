"""Filtre de masquage des journaux (jalon 1.1, étape 2, AC1-03 volet journaux) : tests d'abord."""

from __future__ import annotations

import io
import json
import secrets
import string

import pytest

from traderia.core.ports import SecretValue
from traderia.observability.logging import SecretScrubber, configure_logging, get_logger, redact_value

ALNUM = string.ascii_letters + string.digits


def fake(prefix: str = "", n: int = 36) -> str:
    return prefix + "".join(secrets.choice(ALNUM) for _ in range(n))


@pytest.fixture
def capture() -> tuple[io.StringIO, SecretScrubber]:
    stream = io.StringIO()
    scrubber = SecretScrubber()
    configure_logging(stream=stream, level="DEBUG", service="test", scrubber=scrubber)
    return stream, scrubber


def lines(stream: io.StringIO) -> list[dict[str, object]]:
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


def test_output_is_json_with_service_level_and_utc_timestamp(capture: tuple[io.StringIO, SecretScrubber]) -> None:
    stream, _ = capture
    get_logger("unit").info("started", account_ref="xm-demo-a", key_id="order-hmac-2026-12")
    (rec,) = lines(stream)
    assert rec["event"] == "started" and rec["service"] == "test" and rec["level"] == "info"
    assert str(rec["timestamp"]).endswith("Z")
    assert rec["account_ref"] == "xm-demo-a" and rec["key_id"] == "order-hmac-2026-12"  # non sensibles conservés


def test_sensitive_keys_are_masked_at_any_depth(capture: tuple[io.StringIO, SecretScrubber]) -> None:
    stream, _ = capture
    pw, tok, api = fake(), fake(), fake()
    get_logger("unit").info(
        "login",
        password=pw,
        nested={"api_key": api, "list": [{"Authorization": f"Bearer {tok}"}]},
        tokens=3,  # compteur d'un seau de requêtes : pas un secret
    )
    out = stream.getvalue()
    assert pw not in out and tok not in out and api not in out
    (rec,) = lines(stream)
    assert rec["password"] == "****" and rec["tokens"] == 3


def test_secret_values_and_known_formats_are_masked_in_free_text(capture: tuple[io.StringIO, SecretScrubber]) -> None:
    stream, _ = capture
    gh, aws = fake("ghp_"), "AKIA" + "".join(secrets.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567") for _ in range(16))
    sv = fake()
    get_logger("unit").warning(f"config with {gh} and {aws}", detail=SecretValue(sv), note=f"Bearer {fake()}")
    out = stream.getvalue()
    assert gh not in out and aws not in out and sv not in out and "Bearer " + "x" not in out
    assert "[REDACTED" in out


def test_registered_secrets_never_appear_even_in_unrelated_fields(capture: tuple[io.StringIO, SecretScrubber]) -> None:
    stream, scrubber = capture
    value = "correct-horse-" + fake(n=12)
    scrubber.register(SecretValue(value))
    get_logger("unit").error("broker said", reply=f"invalid password {value} for login", items=[value])
    assert value not in stream.getvalue()


def test_exception_text_is_scrubbed(capture: tuple[io.StringIO, SecretScrubber]) -> None:
    stream, scrubber = capture
    value = fake()
    scrubber.register(value)
    try:
        raise RuntimeError(f"connection failed with {value}")
    except RuntimeError:
        get_logger("unit").exception("failure")
    out = stream.getvalue()
    assert value not in out and "RuntimeError" in out


def test_full_mt5_requests_and_subscription_content_are_never_logged(
    capture: tuple[io.StringIO, SecretScrubber],
) -> None:
    stream, _ = capture
    request = {"action": 1, "symbol": "XAUUSD", "volume": 0.01, "sl": 2000.0, "comment": "tia:abc", "magic": 7}
    article = "Contenu payant " + fake(n=200)
    get_logger("unit").info("send", mt5_request=request, subscription_content=article)
    (rec,) = lines(stream)
    assert rec["mt5_request"] == {"redacted": "mt5_request", "fields": sorted(request)}
    assert article not in stream.getvalue()
    content = rec["subscription_content"]
    assert isinstance(content, dict) and content["length"] == len(article) and len(str(content["sha256"])) == 64


def test_bytes_and_private_keys_are_masked() -> None:
    pem = "-----BEGIN PRIVATE KEY-----\nMC4CAQAwBQYDK2VwBCIEI" + fake(n=20) + "\n-----END PRIVATE KEY-----"
    assert "MC4CAQ" not in str(redact_value("note", pem))
    assert redact_value("blob", b"\x00\x01secret") == "<bytes:8>"


def test_short_values_cannot_be_registered_to_avoid_masking_everything() -> None:
    with pytest.raises(ValueError, match="trop court"):
        SecretScrubber().register("abc")
