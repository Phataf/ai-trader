"""Alerte d'un compte hors couverture (option (a) du propriétaire, accord provisoire). Tests d'abord.

Un compte qui n'est pas en mode couverture (compensation, bourse, ou mode illisible) voit toute sa session refusée :
aucun ordre, ni entrée ni sortie. Le propriétaire en est alerté par une notification critique, un message par compte et
par épisode (début, rappel toutes les 30 minutes, fin), qui passe par la déduplication et la limite de débit existantes.

La livraison est éprouvée avec un notificateur SIMULÉ qui reproduit la règle du notificateur Telegram : la clé n'est
enregistrée que sur un envoi réussi, si bien qu'un double suppose un envoi réussi antérieur et compte comme livré.
Aucun envoi réel, ni coffre ni client HTTP. Le refus de la session ne dépend jamais de la livraison.
"""

from __future__ import annotations

import ast
import dataclasses
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
import structlog

from traderia.core.contracts.enums import MarginMode, ServiceState
from traderia.core.ports import FixedClock
from traderia.notify import off_coverage
from traderia.notify.delivery import (
    H_NOTIFY_MAX_AGE_SECONDS,
    H_NOTIFY_MAX_ATTEMPTS,
    DeliveryOutcome,
    DeliveryStatus,
    FailureReason,
)
from traderia.notify.messages import (
    OFF_COVERAGE_TEXT,
    TELEGRAM_TEXT_LIMIT,
    Notification,
    NotificationKind,
    OffCoverageEpisode,
    off_coverage_ended,
    off_coverage_repeated,
    off_coverage_started,
    render,
)
from traderia.notify.off_coverage import OffCoverageRelay
from traderia.notify.throttle import Deduplicator, RateLimiter

pytestmark = pytest.mark.unit

T0 = datetime(2026, 12, 19, 22, 0, tzinfo=UTC)
T1 = T0 + timedelta(minutes=30)
T_END = T0 + timedelta(hours=1, minutes=35)
REF = "xm-demo-a"
OTHER = "xm-demo-b"

FIXED_TEXT = (
    "session refusée, aucun ordre, ni entrée ni sortie ; seul le stop serveur limite la perte, sans la garantir ; "
    "le gardien n'est ni chargé ni qualifié : il ne protège rien"
)
FORBIDDEN_WORDS = ("solde", "équité", "equity", "balance", "login", "numéro", "marge libre")
ACCOUNT_NUMBER_LIKE = re.compile(r"\d{5,}")


def started(
    ref: str = REF,
    mode: MarginMode | None = MarginMode.RETAIL_NETTING,
    at: datetime = T0,
    *,
    open_positions: int | None = 2,
    exits_due: int | None = 1,
) -> Notification:
    return off_coverage_started(ref, mode, at, open_positions=open_positions, exits_due=exits_due)


def repeated(
    ref: str = REF,
    mode: MarginMode | None = MarginMode.RETAIL_NETTING,
    at: datetime = T1,
    *,
    since: datetime = T0,
    open_positions: int | None = 2,
    exits_due: int | None = 1,
) -> Notification:
    return off_coverage_repeated(
        ref, mode, at, episode_started_at=since, open_positions=open_positions, exits_due=exits_due
    )


def ended(
    ref: str = REF,
    at: datetime = T_END,
    *,
    since: datetime = T0,
    open_positions: int | None = 0,
    exits_due: int | None = 0,
) -> Notification:
    return off_coverage_ended(ref, at, episode_started_at=since, open_positions=open_positions, exits_due=exits_due)


class SimulatedChannel:
    """Notificateur simulé qui reproduit la règle du notificateur Telegram (``telegram.py``, ``send``) : clé déjà vue
    → ``DUPLICATE`` ; débit dépassé → ``RATE_LIMITED`` ; sinon envoi, réussi ou en échec selon ``fails`` ; la clé n'est
    enregistrée que sur ``SENT``. Rien ne sort de la mémoire."""

    def __init__(
        self,
        clock: FixedClock,
        *,
        fails: Callable[[Notification], bool] = lambda _n: False,
        limiter: RateLimiter | None = None,
    ) -> None:
        self.fails = fails
        self._dedup = Deduplicator(clock)
        self._limiter = limiter if limiter is not None else RateLimiter(clock)
        self.calls: list[tuple[Notification, DeliveryStatus]] = []

    def send(self, notification: Notification) -> DeliveryOutcome:
        key = notification.dedup_key
        if self._dedup.seen(key):
            outcome = DeliveryOutcome(DeliveryStatus.DUPLICATE, 0, None)
        elif not self._limiter.admit():
            outcome = DeliveryOutcome(DeliveryStatus.RATE_LIMITED, 0, None)
        elif self.fails(notification):
            outcome = DeliveryOutcome(DeliveryStatus.FAILED, 0, FailureReason.TRANSPORT)
        else:
            outcome = DeliveryOutcome(DeliveryStatus.SENT, 1, None)
            self._dedup.record(key)
        self.calls.append((notification, outcome.status))
        return outcome

    @property
    def delivered(self) -> list[Notification]:
        return [n for n, status in self.calls if status is DeliveryStatus.SENT]


def relay(
    *,
    fails: Callable[[Notification], bool] = lambda _n: False,
    limiter: Callable[[FixedClock], RateLimiter] | None = None,
) -> tuple[OffCoverageRelay, SimulatedChannel, FixedClock]:
    clock = FixedClock(T0)
    channel = SimulatedChannel(clock, fails=fails, limiter=None if limiter is None else limiter(clock))
    return OffCoverageRelay(channel, clock), channel, clock


def always(_n: Notification) -> bool:
    return True


# --- Message --------------------------------------------------------------------------------------------------------


def test_off_coverage_is_a_kind_with_three_episodes() -> None:
    assert NotificationKind.OFF_COVERAGE.value == "OFF_COVERAGE"
    assert {e.value for e in OffCoverageEpisode} == {"STARTED", "REPEATED", "ENDED"}


def test_fixed_text_is_the_agreed_sentence() -> None:
    assert OFF_COVERAGE_TEXT == FIXED_TEXT


def test_started_is_a_critical_alert_naming_the_account_mode_time_text_and_counts() -> None:
    text = render(started())
    assert text.startswith("ALERTE – Trader IA – ")
    assert REF in text and "hors couverture" in text and "compensation" in text
    assert "2026-12-19 22:00 UTC" in text
    assert FIXED_TEXT in text
    assert "Positions ouvertes : 2" in text and "sorties dues : 1" in text


@pytest.mark.parametrize(
    ("mode", "label"),
    [
        (MarginMode.RETAIL_NETTING, "compensation"),
        (MarginMode.EXCHANGE, "bourse"),
        (MarginMode.UNKNOWN, "illisible"),
        (None, "illisible"),
    ],
)
def test_mode_labels_unknown_and_unreadable_are_both_illisible(mode: MarginMode | None, label: str) -> None:
    text = render(started(mode=mode))
    assert f"(mode : {label})" in text
    assert "inconnu" not in text  # « inconnu » est réservé aux nombres absents


def test_unknown_counts_read_inconnu_never_zero() -> None:
    text = render(started(open_positions=None, exits_due=None))
    assert "Positions ouvertes : inconnu" in text and "sorties dues : inconnu" in text
    assert ": 0" not in text


def test_repeated_is_a_reminder_with_the_episode_start() -> None:
    text = render(repeated())
    assert text.startswith("ALERTE – Trader IA – Rappel : ")
    assert "toujours hors couverture" in text and REF in text
    assert "depuis 2026-12-19 22:00 UTC" in text and "2026-12-19 22:30 UTC" in text
    assert FIXED_TEXT in text


def test_ended_carries_start_and_duration_without_alert_word_or_claim_of_resumption() -> None:
    text = render(ended())
    assert not text.startswith("ALERTE")
    assert text.startswith("Trader IA – ")
    assert REF in text and "fin de l'épisode hors couverture" in text and "mode relu : couverture" in text
    assert "2026-12-19 23:35 UTC" in text
    assert "début 2026-12-19 22:00 UTC" in text and "durée 1 h 35 min" in text
    assert "Positions ouvertes : 0" in text and "sorties dues : 0" in text
    lowered = text.lower()
    assert all(word not in lowered for word in ("reprise", "reprend", "rétabli", "admise", "session"))


def test_ended_duration_counts_days() -> None:
    text = render(ended(at=T0 + timedelta(days=2, hours=3, minutes=5)))
    assert "durée 2 j 3 h 05 min" in text


@pytest.mark.parametrize("ref", ["XM-demo", "a", "xm demo", "-xm", "x" * 41, "xm_demo"])
def test_account_ref_follows_the_internal_reference_pattern(ref: str) -> None:
    with pytest.raises(ValueError, match="référence"):
        started(ref=ref)


@pytest.mark.parametrize("ref", ["xm-12345", "123456789", "demo-0000012345-a"])
def test_account_ref_with_five_or_more_digits_is_refused(ref: str) -> None:
    with pytest.raises(ValueError, match="chiffres"):
        started(ref=ref)


def test_account_ref_with_four_digits_is_accepted() -> None:
    assert "xm-demo-2026" in render(started(ref="xm-demo-2026"))


def test_hedging_mode_is_not_off_coverage() -> None:
    with pytest.raises(ValueError, match="couverture"):
        started(mode=MarginMode.RETAIL_HEDGING)
    with pytest.raises(ValueError, match="couverture"):
        repeated(mode=MarginMode.RETAIL_HEDGING)


def test_ended_reads_hedging_mode() -> None:
    assert ended().margin_mode is MarginMode.RETAIL_HEDGING
    with pytest.raises(ValueError, match="couverture"):
        Notification(
            kind=NotificationKind.OFF_COVERAGE,
            occurred_at=T_END,
            account_ref=REF,
            episode=OffCoverageEpisode.ENDED,
            episode_started_at=T0,
            margin_mode=MarginMode.RETAIL_NETTING,
        )


@pytest.mark.parametrize("bad", [-1, True])
def test_counts_are_non_negative_integers(bad: int) -> None:
    with pytest.raises(ValueError, match="nombre"):
        started(open_positions=bad)
    with pytest.raises(ValueError, match="nombre"):
        started(exits_due=bad)


def test_episode_start_rules() -> None:
    with pytest.raises(ValueError, match="début"):
        Notification(
            kind=NotificationKind.OFF_COVERAGE,
            occurred_at=T1,
            account_ref=REF,
            episode=OffCoverageEpisode.STARTED,
            episode_started_at=T0,
            margin_mode=None,
        )
    with pytest.raises(ValueError, match="début"):
        repeated(since=T1 + timedelta(minutes=1))
    with pytest.raises(ValueError, match="début"):
        ended(since=T_END + timedelta(seconds=1))
    with pytest.raises(ValueError, match="UTC"):
        repeated(since=datetime(2026, 12, 19, 23, 0, tzinfo=timezone(timedelta(hours=1))))


def test_off_coverage_fields_are_refused_on_other_kinds() -> None:
    with pytest.raises(ValueError):
        Notification(kind=NotificationKind.STATE, occurred_at=T0, service="api", state=ServiceState.OK, account_ref=REF)
    with pytest.raises(ValueError):
        Notification(
            kind=NotificationKind.STATE,
            occurred_at=T0,
            service="api",
            state=ServiceState.OK,
            episode=OffCoverageEpisode.STARTED,
        )


def test_other_kind_fields_are_refused_on_off_coverage() -> None:
    with pytest.raises(ValueError):
        Notification(
            kind=NotificationKind.OFF_COVERAGE,
            occurred_at=T0,
            account_ref=REF,
            episode=OffCoverageEpisode.STARTED,
            episode_started_at=T0,
            margin_mode=None,
            service="api",
        )


def test_dedup_key_is_per_account_episode_and_instant() -> None:
    assert started().dedup_key == f"off_coverage:{REF}:STARTED:{T0.isoformat()}"
    assert started().dedup_key == started().dedup_key
    assert repeated(at=T1).dedup_key != repeated(at=T1 + timedelta(minutes=30)).dedup_key
    assert started(ref=OTHER).dedup_key != started().dedup_key
    assert ended().dedup_key == f"off_coverage:{REF}:ENDED:{T_END.isoformat()}"


def test_no_field_can_carry_an_account_number_server_balance_or_equity() -> None:
    names = {f.name for f in dataclasses.fields(Notification)}
    assert names == {
        "kind",
        "occurred_at",
        "service",
        "state",
        "level",
        "origin",
        "clock_unqualified",
        "origin_unread",
        "at_start",
        "account_ref",
        "episode",
        "episode_started_at",
        "margin_mode",
        "open_positions",
        "exits_due",
    }
    assert not any(word in name for name in names for word in ("login", "number", "server", "balance", "equity"))


@pytest.mark.parametrize("notification", [started(), repeated(mode=None), ended()])
def test_rendered_text_has_no_number_like_an_account_and_no_amount_word(notification: Notification) -> None:
    text = render(notification)
    assert not ACCOUNT_NUMBER_LIKE.search(text)
    assert all(word not in text.lower() for word in FORBIDDEN_WORDS)
    assert len(text) <= TELEGRAM_TEXT_LIMIT


# --- Relais : livraison, accusé, nouvel essai -----------------------------------------------------------------------


def test_delivered_alert_leaves_nothing_pending() -> None:
    r, channel, _clock = relay()
    outcome = r.publish(started())
    assert outcome is not None and outcome.status is DeliveryStatus.SENT
    assert r.pending(REF) == ()
    assert channel.delivered == [started()]


def test_same_alert_published_twice_is_a_duplicate_counted_as_delivered() -> None:
    r, channel, _clock = relay()
    r.publish(started())
    outcome = r.publish(started())
    assert outcome is not None and outcome.status is DeliveryStatus.DUPLICATE
    assert r.pending(REF) == ()
    assert len(channel.delivered) == 1


def test_failure_is_recorded_and_retried_and_never_swallowed_as_duplicate() -> None:
    down = {"on": True}
    r, channel, clock = relay(fails=lambda _n: down["on"])
    with structlog.testing.capture_logs() as logs:
        outcome = r.publish(started())
    assert outcome is not None and outcome.status is DeliveryStatus.FAILED
    assert r.pending(REF) == (started(),)
    failure = [e for e in logs if e["event"] == "off_coverage.delivery_failed"]
    assert failure and failure[0]["log_level"] == "error" and failure[0]["critical"] is True
    down["on"] = False
    clock.advance(60)
    r.retry()
    assert [status for _n, status in channel.calls] == [DeliveryStatus.FAILED, DeliveryStatus.SENT]
    assert r.pending(REF) == ()


def test_critical_alert_is_never_abandoned_while_the_episode_is_active() -> None:
    r, channel, clock = relay(fails=always)
    r.publish(started())
    for _ in range(H_NOTIFY_MAX_ATTEMPTS + 3):
        clock.advance(H_NOTIFY_MAX_AGE_SECONDS / 2)
        assert r.retry() == ()
    assert r.pending(REF) == (started(),)
    assert r.abandoned_total == 0
    assert len(channel.calls) == H_NOTIFY_MAX_ATTEMPTS + 4


def test_rate_limited_critical_alert_is_retried_and_never_abandoned() -> None:
    r, channel, clock = relay(limiter=lambda c: RateLimiter(c, max_messages=1, per_seconds=86_400))
    r.publish(started(ref=OTHER))  # occupe la seule admission du jour
    outcome = r.publish(started())
    assert outcome is not None and outcome.status is DeliveryStatus.RATE_LIMITED
    for _ in range(H_NOTIFY_MAX_ATTEMPTS + 3):
        clock.advance(H_NOTIFY_MAX_AGE_SECONDS)
        assert r.retry() == ()
    assert r.pending(REF) == (started(),)
    clock.advance(86_400)
    r.retry()
    assert r.pending(REF) == ()
    assert channel.calls[-1] == (started(), DeliveryStatus.SENT)


def test_end_never_replaces_an_undelivered_start_and_the_start_goes_first() -> None:
    down = {"on": True}
    r, channel, clock = relay(fails=lambda _n: down["on"])
    r.publish(started())
    clock.advance(60)
    assert r.publish(ended()) is None  # en attente derrière le début non livré
    assert r.pending(REF) == (started(), ended())
    down["on"] = False
    clock.advance(60)
    r.retry()
    assert channel.delivered == [started(), ended()]
    assert r.pending(REF) == ()


def test_reminder_replaces_an_undelivered_start_of_the_same_episode_and_is_logged() -> None:
    r, _channel, clock = relay(fails=always)
    r.publish(started())
    clock.advance(1800)
    with structlog.testing.capture_logs() as logs:
        r.publish(repeated())
    assert r.pending(REF) == (repeated(),)
    superseded = [e for e in logs if e["event"] == "off_coverage.delivery_superseded"]
    assert superseded and superseded[0]["episode"] == "STARTED" and superseded[0]["account_ref"] == REF


def test_new_episode_never_replaces_the_previous_episode_end() -> None:
    # L'heure des messages n'est pas liée à l'horloge du relais : seul l'ordre de la file est vérifié ici.
    down = {"on": True}
    r, channel, clock = relay(fails=lambda _n: down["on"])
    r.publish(ended())
    clock.advance(600)  # sous la borne d'âge : la fin attend, elle n'est pas abandonnée
    later = clock.now()
    r.publish(started(at=later))
    assert r.pending(REF) == (ended(), started(at=later))
    down["on"] = False
    r.retry()
    assert channel.delivered == [ended(), started(at=later)]


def test_after_the_end_an_undelivered_alert_is_bounded_then_the_end_goes() -> None:
    def fails(n: Notification) -> bool:
        return n.episode is not OffCoverageEpisode.ENDED

    r, channel, clock = relay(fails=fails)
    r.publish(started())
    r.publish(ended())
    with structlog.testing.capture_logs() as logs:
        for _ in range(H_NOTIFY_MAX_ATTEMPTS):
            clock.advance(60)
            r.retry()
    assert r.abandoned_total == 1
    assert r.pending(REF) == ()
    assert channel.delivered == [ended()]
    assert any(e["event"] == "off_coverage.delivery_abandoned" and e["log_level"] == "error" for e in logs)


def test_undelivered_end_is_abandoned_after_the_attempt_bound() -> None:
    r, _channel, clock = relay(fails=always)
    r.publish(ended())
    abandoned: tuple[str, ...] = ()
    for _ in range(H_NOTIFY_MAX_ATTEMPTS):
        clock.advance(60)
        abandoned += r.retry()
    assert abandoned == (ended().dedup_key,)
    assert r.pending(REF) == ()


def test_undelivered_end_is_abandoned_after_the_age_bound_on_the_injected_clock() -> None:
    r, _channel, clock = relay(fails=always)
    r.publish(ended())
    clock.advance(H_NOTIFY_MAX_AGE_SECONDS)
    assert r.retry() == (ended().dedup_key,)
    assert r.abandoned_total == 1


def test_accounts_are_independent() -> None:
    r, channel, _clock = relay(fails=lambda n: n.account_ref == REF)
    r.publish(started())
    outcome = r.publish(started(ref=OTHER))
    assert outcome is not None and outcome.status is DeliveryStatus.SENT
    assert r.pending(REF) == (started(),) and r.pending(OTHER) == ()
    assert channel.delivered == [started(ref=OTHER)]


def test_relay_accepts_only_off_coverage_notifications() -> None:
    r, _channel, _clock = relay()
    with pytest.raises(ValueError, match="hors couverture"):
        r.publish(Notification(kind=NotificationKind.STATE, occurred_at=T0, service="api", state=ServiceState.OK))


# --- Le refus de session ne dépend pas de la livraison --------------------------------------------------------------


def test_a_failing_channel_never_raises_into_the_caller() -> None:
    r, _channel, clock = relay(fails=always)
    decisions: list[str] = []
    for at in (T0, T1):
        decision = "REFUSED"  # décidée avant toute notification, par le contrôle
        notification = started() if at == T0 else repeated()
        outcome = r.publish(notification)
        decisions.append(decision)
        assert outcome is not None and outcome.status is DeliveryStatus.FAILED
        clock.advance(1800)
    assert decisions == ["REFUSED", "REFUSED"]


def test_relay_module_imports_neither_control_nor_vault_nor_http() -> None:
    tree = ast.parse(Path(off_coverage.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            imported.add(node.module)
    assert not any(
        name.startswith(("traderia.control", "traderia.vault", "traderia.mt5", "httpx")) for name in imported
    )


def test_logs_carry_no_message_text_and_no_number_like_an_account() -> None:
    r, _channel, clock = relay(fails=always)
    with structlog.testing.capture_logs() as logs:
        r.publish(started())
        clock.advance(60)
        r.retry()
        r.publish(ended())
    assert logs
    for entry in logs:
        flat = " ".join(str(v) for v in entry.values())
        assert FIXED_TEXT not in flat and "hors couverture" not in flat
        assert not ACCOUNT_NUMBER_LIKE.search(flat)
